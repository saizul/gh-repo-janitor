"""Read-only scanners. Each one turns API data into :class:`Finding` objects."""

from __future__ import annotations

import fnmatch
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from .client import APIError, GitHubClient
from .config import DEFAULT_LABELS, Config
from .models import Action, Category, Finding, Repo

log = logging.getLogger(__name__)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def age_days(value: str | None, now: datetime) -> float | None:
    parsed = parse_time(value)
    if parsed is None:
        return None
    return (now - parsed) / timedelta(days=1)


def _label_names(item: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for label in item.get("labels") or []:
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str):
            names.add(name.lower())
    return names


def human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover


class RepoScanner:
    """Runs every enabled scanner for one repository, caching shared API calls."""

    def __init__(self, client: GitHubClient, repo: Repo, config: Config, now: datetime) -> None:
        self.client = client
        self.repo = repo
        self.config = config
        self.now = now
        self.base = f"/repos/{repo.owner}/{repo.name}"
        self._pulls: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------- helpers

    def _finding(self, category: Category, target: str, reason: str, **kw: Any) -> Finding:
        return Finding(
            category=category, repo=self.repo.full_name, target=target, reason=reason, **kw
        )

    def pulls(self, state: str, limit: int | None = None) -> list[dict[str, Any]]:
        if state not in self._pulls:
            params = {"state": state, "sort": "updated", "direction": "desc"}
            self._pulls[state] = list(
                self.client.paginate(f"{self.base}/pulls", params, limit=limit)
            )
        return self._pulls[state]

    def _same_repo_head(self, pr: dict[str, Any]) -> bool:
        head_repo = (pr.get("head") or {}).get("repo") or {}
        return bool(head_repo.get("full_name", "").lower() == self.repo.full_name.lower())

    # ------------------------------------------------------------ branches

    def scan_branches(self) -> list[Finding]:
        rules = self.config.branches
        branches = list(
            self.client.paginate(f"{self.base}/branches", limit=rules.max_branches or None)
        )
        default = self.repo.default_branch
        default_sha = next((b["commit"]["sha"] for b in branches if b.get("name") == default), None)

        open_heads: set[str] = set()
        if rules.skip_open_pr_heads:
            open_heads = {
                pr["head"]["ref"] for pr in self.pulls("open") if self._same_repo_head(pr)
            }
        merged_pr_heads: dict[str, tuple[str, int]] = {}
        for pr in self.pulls("closed", limit=300):
            if pr.get("merged_at") and self._same_repo_head(pr):
                merged_pr_heads.setdefault(pr["head"]["ref"], (pr["head"]["sha"], pr["number"]))

        findings: list[Finding] = []
        for branch in branches:
            name = str(branch.get("name", ""))
            sha = str((branch.get("commit") or {}).get("sha", ""))
            if (
                name == default
                or branch.get("protected")
                or any(fnmatch.fnmatchcase(name, pat) for pat in rules.protect)
                or name in open_heads
            ):
                continue

            merged_via: str | None = None
            pr_info = merged_pr_heads.get(name)
            if pr_info and pr_info[0] == sha:
                merged_via = f"PR #{pr_info[1]} was merged"
            elif default_sha:
                compare = self.client.get(
                    f"{self.base}/compare/{default_sha}...{sha}", params={"per_page": 1}
                )
                if compare.get("status") in ("identical", "behind"):
                    merged_via = f"fully contained in {default}"

            url = f"https://github.com/{self.repo.full_name}/tree/{quote(name, safe='/')}"
            if merged_via:
                findings.append(
                    self._finding(
                        Category.MERGED_BRANCH,
                        name,
                        f"Merged: {merged_via}",
                        action=Action.DELETE_BRANCH if rules.delete_merged else Action.REPORT,
                        url=url,
                        ref={"sha": sha},
                    )
                )
                continue

            commit = self.client.get(f"{self.base}/commits/{sha}")
            date = ((commit.get("commit") or {}).get("committer") or {}).get("date")
            days = age_days(date, self.now)
            if days is not None and days >= rules.stale_days:
                findings.append(
                    self._finding(
                        Category.STALE_BRANCH,
                        name,
                        f"Unmerged, last commit {int(days)} days ago",
                        action=Action.DELETE_BRANCH if rules.delete_stale else Action.REPORT,
                        url=url,
                        ref={"sha": sha, "last_commit": date},
                    )
                )
        return findings

    # ------------------------------------------------------- PRs and issues

    def scan_pull_requests(self) -> list[Finding]:
        rules = self.config.pull_requests
        exempt = {label.lower() for label in rules.exempt_labels}
        findings: list[Finding] = []
        for pr in self.pulls("open"):
            if rules.exempt_drafts and pr.get("draft"):
                continue
            if _label_names(pr) & exempt:
                continue
            days = age_days(pr.get("updated_at"), self.now)
            if days is None or days < rules.stale_days:
                continue
            findings.append(
                self._finding(
                    Category.STALE_PR,
                    f"#{pr['number']} {pr.get('title', '')}".strip(),
                    f"No activity for {int(days)} days",
                    action=Action.CLOSE_PR if rules.close else Action.REPORT,
                    url=pr.get("html_url"),
                    ref={"number": pr["number"], "days": rules.stale_days},
                )
            )
        return findings

    def scan_issues(self) -> list[Finding]:
        rules = self.config.issues
        exempt = {label.lower() for label in rules.exempt_labels}
        findings: list[Finding] = []
        params = {"state": "open", "sort": "updated", "direction": "asc"}
        for issue in self.client.paginate(f"{self.base}/issues", params):
            if "pull_request" in issue:
                continue
            if _label_names(issue) & exempt:
                continue
            days = age_days(issue.get("updated_at"), self.now)
            if days is None or days < rules.stale_days:
                continue
            findings.append(
                self._finding(
                    Category.STALE_ISSUE,
                    f"#{issue['number']} {issue.get('title', '')}".strip(),
                    f"No activity for {int(days)} days",
                    action=Action.CLOSE_ISSUE if rules.close else Action.REPORT,
                    url=issue.get("html_url"),
                    ref={"number": issue["number"], "days": rules.stale_days},
                )
            )
        return findings

    # -------------------------------------------------------------- actions

    def scan_workflow_runs(self) -> list[Finding]:
        rules = self.config.workflow_runs
        runs = self.client.paginate(
            f"{self.base}/actions/runs",
            {"exclude_pull_requests": "true"},
            items_key="workflow_runs",
            limit=rules.max_runs or None,
        )
        ordered = sorted(runs, key=lambda r: str(r.get("created_at", "")), reverse=True)
        seen: dict[Any, int] = {}
        findings: list[Finding] = []
        for run in ordered:
            workflow = run.get("workflow_id", run.get("name"))
            seen[workflow] = seen.get(workflow, 0) + 1
            if seen[workflow] <= rules.keep_latest:
                continue
            if run.get("status") != "completed":
                continue
            days = age_days(run.get("created_at"), self.now)
            if days is None or days < rules.older_than_days:
                continue
            label = run.get("name") or "workflow"
            findings.append(
                self._finding(
                    Category.WORKFLOW_RUN,
                    f"{label} #{run.get('run_number', run['id'])}",
                    f"{run.get('conclusion') or 'completed'}, {int(days)} days old",
                    action=Action.DELETE_RUN if rules.delete else Action.REPORT,
                    url=run.get("html_url"),
                    ref={"id": run["id"]},
                )
            )
        return findings

    def scan_artifacts(self) -> list[Finding]:
        rules = self.config.artifacts
        min_bytes = int(rules.min_size_mb * 1024 * 1024)
        findings: list[Finding] = []
        for art in self.client.paginate(f"{self.base}/actions/artifacts", items_key="artifacts"):
            if art.get("expired") and not rules.include_expired:
                continue
            size = int(art.get("size_in_bytes") or 0)
            if size < min_bytes:
                continue
            days = age_days(art.get("created_at"), self.now)
            if days is None or days < rules.older_than_days:
                continue
            findings.append(
                self._finding(
                    Category.ARTIFACT,
                    str(art.get("name", art["id"])),
                    f"{human_size(size)}, {int(days)} days old",
                    action=Action.DELETE_ARTIFACT if rules.delete else Action.REPORT,
                    size_bytes=size,
                    ref={"id": art["id"]},
                )
            )
        return findings

    # --------------------------------------------------------------- labels

    def scan_labels(self) -> list[Finding]:
        rules = self.config.labels
        labels = list(self.client.paginate(f"{self.base}/labels"))
        if not labels:
            return []
        used: set[str] = set()
        for item in self.client.paginate(f"{self.base}/issues", {"state": "all"}):
            used |= _label_names(item)
        keep = {k.lower() for k in rules.keep}
        if rules.keep_default_labels:
            keep |= set(DEFAULT_LABELS)
        keep |= {k.lower() for k in self.config.pull_requests.exempt_labels}
        keep |= {k.lower() for k in self.config.issues.exempt_labels}
        findings: list[Finding] = []
        for label in labels:
            name = str(label.get("name", ""))
            if name.lower() in used or name.lower() in keep:
                continue
            findings.append(
                self._finding(
                    Category.UNUSED_LABEL,
                    name,
                    "Not used by any issue or pull request",
                    action=Action.DELETE_LABEL if rules.delete else Action.REPORT,
                    ref={"name": name},
                )
            )
        return findings

    # ------------------------------------------------------ repo-level rules

    def scan_hygiene(self) -> list[Finding]:
        rules = self.config.hygiene
        if rules.skip_private and self.repo.private:
            return []
        missing: list[str] = []
        if rules.require_description and not self.repo.description:
            missing.append("description")
        if rules.require_license and not self.repo.has_license:
            missing.append("license")
        if rules.require_topics and not self.repo.topics:
            missing.append("topics")
        if not missing:
            return []
        return [
            self._finding(
                Category.HYGIENE,
                self.repo.name,
                "Missing " + ", ".join(missing),
                url=f"https://github.com/{self.repo.full_name}",
                ref={"missing": missing},
            )
        ]

    def scan_archive(self) -> list[Finding]:
        rules = self.config.archive
        if self.repo.archived:
            return []
        days = age_days(self.repo.pushed_at, self.now)
        if days is None or days < rules.inactive_days:
            return []
        if rules.require_no_open_issues and self.repo.open_issues_count > 0:
            return []
        return [
            self._finding(
                Category.ARCHIVE_CANDIDATE,
                self.repo.name,
                f"No pushes for {int(days)} days",
                action=Action.ARCHIVE_REPO if rules.archive else Action.REPORT,
                url=f"https://github.com/{self.repo.full_name}",
            )
        ]

    # -------------------------------------------------------------- driver

    def checks(self) -> list[tuple[str, bool, Callable[[], list[Finding]]]]:
        c = self.config
        return [
            ("branches", c.branches.enabled, self.scan_branches),
            ("pull_requests", c.pull_requests.enabled, self.scan_pull_requests),
            ("issues", c.issues.enabled, self.scan_issues),
            ("workflow_runs", c.workflow_runs.enabled, self.scan_workflow_runs),
            ("artifacts", c.artifacts.enabled, self.scan_artifacts),
            ("labels", c.labels.enabled, self.scan_labels),
            ("hygiene", c.hygiene.enabled, self.scan_hygiene),
            ("archive", c.archive.enabled, self.scan_archive),
        ]

    def run(self, only: Iterable[str] | None = None) -> tuple[list[Finding], list[str]]:
        wanted = set(only) if only else None
        findings: list[Finding] = []
        errors: list[str] = []
        archived_repo = self.repo.archived
        for name, enabled, fn in self.checks():
            if not enabled or (wanted is not None and name not in wanted):
                continue
            # Archived repos are read-only; only repo-level checks make sense.
            if archived_repo and name not in ("hygiene", "archive"):
                continue
            try:
                findings.extend(fn())
            except APIError as exc:
                if name in ("workflow_runs", "artifacts") and exc.status == 404:
                    continue  # Actions disabled or not available
                if name == "branches" and exc.status == 409:
                    continue  # empty repository
                errors.append(f"{self.repo.full_name} [{name}]: {exc}")
                log.warning("%s [%s]: %s", self.repo.full_name, name, exc)
        return findings, errors


def now_utc() -> datetime:
    return datetime.now(UTC)
