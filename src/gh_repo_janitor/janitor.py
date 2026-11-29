"""Repository discovery, scan orchestration and the apply step."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any
from urllib.parse import quote

from .client import APIError, GitHubClient, GitHubError
from .config import Config
from .models import Action, ActionResult, Finding, Repo, ScanResult
from .scanners import RepoScanner, now_utc

log = logging.getLogger(__name__)


def discover_repos(client: GitHubClient, config: Config) -> list[Repo]:
    """Resolve the list of repositories to scan, applying config filters."""
    owner = config.owner
    raw: list[dict[str, Any]] = []
    if config.repos:
        for entry in config.repos:
            full = entry if "/" in entry else f"{owner}/{entry}"
            if full.startswith("None/"):
                raise GitHubError(f"Repo {entry!r} needs an owner: pass --owner or use owner/name.")
            raw.append(client.get(f"/repos/{full}"))
    else:
        if not owner:
            raise GitHubError("No owner given. Pass --owner or set `owner:` in the config.")
        account = client.get(f"/users/{owner}")
        if account.get("type") == "Organization":
            raw.extend(client.paginate(f"/orgs/{owner}/repos", {"type": "all"}))
        else:
            me: str | None = None
            try:
                me = str(client.get("/user").get("login", ""))
            except APIError:
                me = None  # e.g. a GitHub App installation token
            if me and me.lower() == owner.lower():
                raw.extend(client.paginate("/user/repos", {"affiliation": "owner"}))
            else:
                raw.extend(client.paginate(f"/users/{owner}/repos", {"type": "owner"}))

    repos: list[Repo] = []
    for data in raw:
        repo = Repo.from_api(data)
        if repo.disabled:
            continue
        if repo.fork and not config.include_forks and not config.repos:
            continue
        if repo.archived and not config.include_archived and not config.repos:
            continue
        if config.is_excluded(repo.name, repo.full_name):
            continue
        repos.append(repo)
    repos.sort(key=lambda r: r.full_name.lower())
    if config.max_repos:
        repos = repos[: config.max_repos]
    return repos


def scan(
    client: GitHubClient,
    config: Config,
    *,
    only: Iterable[str] | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> ScanResult:
    """Scan every repository. Never modifies anything."""
    moment = now or now_utc()
    result = ScanResult(owner=config.owner or "")
    only_list = list(only) if only else None
    for repo in discover_repos(client, config):
        if progress:
            progress(repo.full_name)
        findings, errors = RepoScanner(client, repo, config, moment).run(only_list)
        result.repos_scanned.append(repo.full_name)
        result.findings.extend(findings)
        result.errors.extend(errors)
    if not result.owner and result.repos_scanned:
        result.owner = result.repos_scanned[0].split("/")[0]
    return result


def _comment(config: Config, finding: Finding) -> str:
    template = (
        config.pull_requests.comment if finding.action is Action.CLOSE_PR else config.issues.comment
    )
    return template.format(days=finding.ref.get("days", ""))


def apply_finding(client: GitHubClient, config: Config, finding: Finding) -> ActionResult:
    base = f"/repos/{finding.repo}"
    action = finding.action
    try:
        if action is Action.DELETE_BRANCH:
            ref = f"heads/{quote(finding.target, safe='/')}"
            current = client.get(f"{base}/git/ref/{ref}")
            current_sha = (current.get("object") or {}).get("sha")
            expected = finding.ref.get("sha")
            if expected and current_sha != expected:
                return ActionResult(finding, False, "skipped: branch moved since scan")
            client.delete(f"{base}/git/refs/{ref}")
            return ActionResult(finding, True, "branch deleted")
        if action in (Action.CLOSE_PR, Action.CLOSE_ISSUE):
            number = finding.ref["number"]
            body = _comment(config, finding)
            if body.strip():
                client.post(f"{base}/issues/{number}/comments", {"body": body})
            if action is Action.CLOSE_PR:
                client.patch(f"{base}/pulls/{number}", {"state": "closed"})
                return ActionResult(finding, True, "pull request closed")
            client.patch(
                f"{base}/issues/{number}", {"state": "closed", "state_reason": "not_planned"}
            )
            return ActionResult(finding, True, "issue closed as not planned")
        if action is Action.DELETE_RUN:
            client.delete(f"{base}/actions/runs/{finding.ref['id']}")
            return ActionResult(finding, True, "workflow run deleted")
        if action is Action.DELETE_ARTIFACT:
            client.delete(f"{base}/actions/artifacts/{finding.ref['id']}")
            return ActionResult(finding, True, "artifact deleted")
        if action is Action.DELETE_LABEL:
            client.delete(f"{base}/labels/{quote(finding.ref['name'], safe='')}")
            return ActionResult(finding, True, "label deleted")
        if action is Action.ARCHIVE_REPO:
            client.patch(base, {"archived": True})
            return ActionResult(finding, True, "repository archived")
    except GitHubError as exc:
        return ActionResult(finding, False, str(exc))
    return ActionResult(finding, False, "nothing to do")


def apply_findings(
    client: GitHubClient,
    config: Config,
    findings: Iterable[Finding],
    progress: Callable[[ActionResult], None] | None = None,
) -> list[ActionResult]:
    results: list[ActionResult] = []
    for finding in findings:
        if not finding.actionable:
            continue
        outcome = apply_finding(client, config, finding)
        results.append(outcome)
        if progress:
            progress(outcome)
    return results
