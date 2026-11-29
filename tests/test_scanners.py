from __future__ import annotations

from typing import Any

import httpx
import pytest

from gh_repo_janitor.client import GitHubClient
from gh_repo_janitor.config import Config, config_from_dict
from gh_repo_janitor.models import Action, Category, Repo
from gh_repo_janitor.scanners import RepoScanner, age_days, human_size, parse_time

from .conftest import NOW, FakeGitHub, ago, pr_json, repo_json

BASE = "/repos/acme/app"


def scanner(client: GitHubClient, config: Config | None = None, **repo: Any) -> RepoScanner:
    return RepoScanner(client, Repo.from_api(repo_json("app", **repo)), config or Config(), NOW)


def branch(name: str, sha: str, protected: bool = False) -> dict[str, Any]:
    return {"name": name, "protected": protected, "commit": {"sha": sha}}


def setup_branches(
    fake: FakeGitHub,
    branches: list[dict[str, Any]],
    open_prs: list[Any] | None = None,
    closed_prs: list[Any] | None = None,
) -> None:
    fake.add_pages(f"{BASE}/branches", [branches])
    fake.add_handler(
        "GET",
        f"{BASE}/pulls",
        lambda r: httpx.Response(
            200, json=(open_prs or []) if r.url.params["state"] == "open" else (closed_prs or [])
        ),
    )


# ---------------------------------------------------------------- helpers


def test_parse_time_handles_z_and_naive() -> None:
    assert parse_time("2026-01-01T00:00:00Z") is not None
    naive = parse_time("2026-01-01T00:00:00")
    assert naive is not None and naive.tzinfo is not None
    assert parse_time("garbage") is None
    assert parse_time(None) is None


def test_age_days() -> None:
    assert age_days(ago(10), NOW) == pytest.approx(10)
    assert age_days(None, NOW) is None


def test_human_size() -> None:
    assert human_size(512) == "512 B"
    assert human_size(2048) == "2.0 KB"
    assert human_size(5 * 1024**3) == "5.0 GB"


# --------------------------------------------------------------- branches


def test_merged_branch_detected_via_compare(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("feature", "f1")])
    fake.add("GET", f"{BASE}/compare/m1...f1", {"status": "behind", "ahead_by": 0})
    [f] = scanner(client).scan_branches()
    assert f.category is Category.MERGED_BRANCH
    assert f.action is Action.DELETE_BRANCH
    assert f.ref == {"sha": "f1"}
    assert "contained in main" in f.reason


def test_identical_branch_counts_as_merged(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("copy", "m1")])
    fake.add("GET", f"{BASE}/compare/m1...m1", {"status": "identical"})
    [f] = scanner(client).scan_branches()
    assert f.category is Category.MERGED_BRANCH


def test_squash_merged_branch_detected_via_pr(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(
        fake,
        [branch("main", "m1"), branch("squashy", "s1")],
        closed_prs=[pr_json(7, "squashy", merged=True, sha="s1")],
    )
    [f] = scanner(client).scan_branches()
    assert f.reason == "Merged: PR #7 was merged"
    assert not any("/compare/" in p for p in fake.paths())


def test_merged_pr_with_new_commits_is_not_merged(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(
        fake,
        [branch("main", "m1"), branch("reused", "new")],
        closed_prs=[pr_json(7, "reused", merged=True, sha="old")],
    )
    fake.add("GET", f"{BASE}/compare/m1...new", {"status": "diverged"})
    fake.add("GET", f"{BASE}/commits/new", {"commit": {"committer": {"date": ago(2)}}})
    assert scanner(client).scan_branches() == []


def test_pr_from_fork_does_not_mark_branch_merged(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(
        fake,
        [branch("main", "m1"), branch("patch-1", "p1")],
        closed_prs=[pr_json(3, "patch-1", merged=True, sha="p1", owner_repo="someone/app")],
    )
    fake.add("GET", f"{BASE}/compare/m1...p1", {"status": "ahead"})
    fake.add("GET", f"{BASE}/commits/p1", {"commit": {"committer": {"date": ago(1)}}})
    assert scanner(client).scan_branches() == []


def test_stale_unmerged_branch_reported_only(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("old", "o1")])
    fake.add("GET", f"{BASE}/compare/m1...o1", {"status": "diverged"})
    fake.add("GET", f"{BASE}/commits/o1", {"commit": {"committer": {"date": ago(400)}}})
    [f] = scanner(client).scan_branches()
    assert f.category is Category.STALE_BRANCH
    assert f.action is Action.REPORT
    assert "400 days" in f.reason


def test_stale_branch_deletable_when_configured(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("old", "o1")])
    fake.add("GET", f"{BASE}/compare/m1...o1", {"status": "ahead"})
    fake.add("GET", f"{BASE}/commits/o1", {"commit": {"committer": {"date": ago(400)}}})
    cfg = config_from_dict({"branches": {"delete_stale": True}})
    [f] = scanner(client, cfg).scan_branches()
    assert f.action is Action.DELETE_BRANCH


def test_recent_unmerged_branch_ignored(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("wip", "w1")])
    fake.add("GET", f"{BASE}/compare/m1...w1", {"status": "ahead"})
    fake.add("GET", f"{BASE}/commits/w1", {"commit": {"committer": {"date": ago(3)}}})
    assert scanner(client).scan_branches() == []


def test_default_protected_and_pattern_branches_skipped(
    client: GitHubClient, fake: FakeGitHub
) -> None:
    setup_branches(
        fake,
        [
            branch("main", "m1"),
            branch("locked", "l1", protected=True),
            branch("release/1.0", "r1"),
            branch("develop", "d1"),
        ],
    )
    assert scanner(client).scan_branches() == []
    assert not any("/compare/" in p for p in fake.paths())


def test_open_pr_head_branch_skipped(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(
        fake,
        [branch("main", "m1"), branch("in-review", "i1")],
        open_prs=[pr_json(9, "in-review", sha="i1")],
    )
    assert scanner(client).scan_branches() == []


def test_merged_branch_report_only_when_disabled(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("main", "m1"), branch("done", "d1")])
    fake.add("GET", f"{BASE}/compare/m1...d1", {"status": "behind"})
    cfg = config_from_dict({"branches": {"delete_merged": False}})
    [f] = scanner(client, cfg).scan_branches()
    assert f.action is Action.REPORT


def test_custom_default_branch(client: GitHubClient, fake: FakeGitHub) -> None:
    setup_branches(fake, [branch("trunk", "t1"), branch("main", "x1")])
    fake.add("GET", f"{BASE}/compare/t1...x1", {"status": "behind"})
    cfg = config_from_dict({"branches": {"protect": []}})
    [f] = scanner(client, cfg, default_branch="trunk").scan_branches()
    assert f.target == "main"


# ----------------------------------------------------------- PRs / issues


def test_stale_pr_found(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(f"{BASE}/pulls", [[pr_json(1, "a", updated_days=100), pr_json(2, "b")]])
    [f] = scanner(client).scan_pull_requests()
    assert f.target == "#1 PR 1"
    assert f.action is Action.REPORT
    assert f.ref == {"number": 1, "days": 90}


def test_stale_pr_close_and_exemptions(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(
        f"{BASE}/pulls",
        [
            [
                pr_json(1, "a", updated_days=100),
                pr_json(2, "b", updated_days=100, draft=True),
                pr_json(3, "c", updated_days=100, labels=[{"name": "Pinned"}]),
            ]
        ],
    )
    cfg = config_from_dict({"pull_requests": {"close": True, "exempt_drafts": True}})
    found = scanner(client, cfg).scan_pull_requests()
    assert [f.ref["number"] for f in found] == [1]
    assert found[0].action is Action.CLOSE_PR


def test_stale_issues_skip_prs_and_exempt(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(
        f"{BASE}/issues",
        [
            [
                {"number": 1, "title": "old", "updated_at": ago(365), "labels": []},
                {"number": 2, "title": "pr", "updated_at": ago(365), "pull_request": {}},
                {"number": 3, "title": "sec", "updated_at": ago(365), "labels": ["security"]},
                {"number": 4, "title": "new", "updated_at": ago(5), "labels": []},
            ]
        ],
    )
    [f] = scanner(client).scan_issues()
    assert f.target == "#1 old"
    assert f.category is Category.STALE_ISSUE
    assert fake.calls[0].url.params["state"] == "open"


def test_stale_issue_close_action(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(f"{BASE}/issues", [[{"number": 1, "updated_at": ago(365)}]])
    [f] = scanner(client, config_from_dict({"issues": {"close": True}})).scan_issues()
    assert f.action is Action.CLOSE_ISSUE


# ---------------------------------------------------------------- actions


def run(i: int, wf: int, days: float, status: str = "completed") -> dict[str, Any]:
    return {
        "id": i,
        "name": f"wf{wf}",
        "workflow_id": wf,
        "run_number": i,
        "status": status,
        "conclusion": "success",
        "created_at": ago(days),
    }


def test_workflow_runs_keep_latest_per_workflow(client: GitHubClient, fake: FakeGitHub) -> None:
    runs = [run(i, 1, 100 + i) for i in range(1, 8)] + [run(50, 2, 200)]
    fake.add_pages(f"{BASE}/actions/runs", [{"total_count": 8, "workflow_runs": runs}])
    found = scanner(client).scan_workflow_runs()
    # Workflow 1 keeps its 5 newest runs (ids 1..5), so 6 and 7 go; workflow 2 has one run.
    assert sorted(f.ref["id"] for f in found) == [6, 7]
    assert all(f.action is Action.DELETE_RUN for f in found)
    assert fake.calls[0].url.params["exclude_pull_requests"] == "true"


def test_workflow_runs_skip_recent_and_in_progress(client: GitHubClient, fake: FakeGitHub) -> None:
    runs = [run(1, 1, 100, status="in_progress"), run(2, 1, 5), run(3, 1, 90)]
    fake.add_pages(f"{BASE}/actions/runs", [{"workflow_runs": runs}])
    cfg = config_from_dict({"workflow_runs": {"keep_latest": 0}})
    found = scanner(client, cfg).scan_workflow_runs()
    assert [f.ref["id"] for f in found] == [3]


def test_workflow_runs_respect_max_runs(client: GitHubClient, fake: FakeGitHub) -> None:
    runs = [run(i, 1, 100) for i in range(10)]
    fake.add_pages(f"{BASE}/actions/runs", [{"workflow_runs": runs}])
    cfg = config_from_dict({"workflow_runs": {"keep_latest": 0, "max_runs": 3}})
    assert len(scanner(client, cfg).scan_workflow_runs()) == 3


def test_artifacts_filters(client: GitHubClient, fake: FakeGitHub) -> None:
    arts = [
        {
            "id": 1,
            "name": "big-old",
            "size_in_bytes": 50 * 1024**2,
            "expired": False,
            "created_at": ago(30),
        },
        {
            "id": 2,
            "name": "expired",
            "size_in_bytes": 50 * 1024**2,
            "expired": True,
            "created_at": ago(30),
        },
        {"id": 3, "name": "tiny", "size_in_bytes": 10, "expired": False, "created_at": ago(30)},
        {
            "id": 4,
            "name": "fresh",
            "size_in_bytes": 50 * 1024**2,
            "expired": False,
            "created_at": ago(1),
        },
    ]
    fake.add_pages(f"{BASE}/actions/artifacts", [{"artifacts": arts}])
    cfg = config_from_dict({"artifacts": {"min_size_mb": 1}})
    [f] = scanner(client, cfg).scan_artifacts()
    assert f.target == "big-old"
    assert f.size_bytes == 50 * 1024**2
    assert "50.0 MB" in f.reason


def test_artifacts_include_expired(client: GitHubClient, fake: FakeGitHub) -> None:
    arts = [{"id": 2, "name": "e", "size_in_bytes": 1, "expired": True, "created_at": ago(30)}]
    fake.add_pages(f"{BASE}/actions/artifacts", [{"artifacts": arts}])
    cfg = config_from_dict({"artifacts": {"include_expired": True, "delete": False}})
    [f] = scanner(client, cfg).scan_artifacts()
    assert f.action is Action.REPORT


# ----------------------------------------------------------------- labels


def test_unused_labels(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(
        f"{BASE}/labels",
        [
            [
                {"name": "bug"},
                {"name": "area: ui"},
                {"name": "ancient"},
                {"name": "Pinned"},
                {"name": "mine"},
            ]
        ],
    )
    fake.add_pages(f"{BASE}/issues", [[{"number": 1, "labels": [{"name": "Area: UI"}]}]])
    cfg = config_from_dict({"labels": {"keep": ["MINE"], "delete": True}})
    [f] = scanner(client, cfg).scan_labels()
    assert f.target == "ancient"
    assert f.action is Action.DELETE_LABEL
    assert fake.calls[1].url.params["state"] == "all"


def test_default_labels_flagged_when_not_kept(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(f"{BASE}/labels", [[{"name": "bug"}]])
    fake.add_pages(f"{BASE}/issues", [[]])
    cfg = config_from_dict({"labels": {"keep_default_labels": False}})
    assert [f.target for f in scanner(client, cfg).scan_labels()] == ["bug"]


def test_no_labels_skips_issue_listing(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(f"{BASE}/labels", [[]])
    assert scanner(client).scan_labels() == []
    assert len(fake.calls) == 1


# ------------------------------------------------------ hygiene / archive


def test_hygiene_lists_missing_items(client: GitHubClient) -> None:
    s = scanner(client, description=None, license=None, topics=[])
    [f] = s.scan_hygiene()
    assert f.reason == "Missing description, license, topics"
    assert f.action is Action.REPORT


def test_hygiene_clean_repo_and_skip_private(client: GitHubClient) -> None:
    assert scanner(client).scan_hygiene() == []
    cfg = config_from_dict({"hygiene": {"skip_private": True}})
    assert scanner(client, cfg, private=True, description=None).scan_hygiene() == []


def test_hygiene_respects_requirements(client: GitHubClient) -> None:
    cfg = config_from_dict({"hygiene": {"require_topics": False, "require_license": False}})
    assert scanner(client, cfg, topics=[], license=None).scan_hygiene() == []


def test_archive_candidate(client: GitHubClient) -> None:
    [f] = scanner(client, pushed_at=ago(500)).scan_archive()
    assert f.category is Category.ARCHIVE_CANDIDATE
    assert f.action is Action.REPORT
    cfg = config_from_dict({"archive": {"archive": True}})
    assert scanner(client, cfg, pushed_at=ago(500)).scan_archive()[0].action is Action.ARCHIVE_REPO


def test_archive_skips_active_with_issues_or_archived(client: GitHubClient) -> None:
    assert scanner(client, pushed_at=ago(10)).scan_archive() == []
    assert scanner(client, pushed_at=ago(500), open_issues_count=2).scan_archive() == []
    assert scanner(client, pushed_at=ago(500), archived=True).scan_archive() == []
    cfg = config_from_dict({"archive": {"require_no_open_issues": False}})
    assert len(scanner(client, cfg, pushed_at=ago(500), open_issues_count=2).scan_archive()) == 1


# ----------------------------------------------------------------- driver


def test_run_only_selected_checks(client: GitHubClient, fake: FakeGitHub) -> None:
    findings, errors = scanner(client, description=None).run(["hygiene"])
    assert [f.category for f in findings] == [Category.HYGIENE]
    assert errors == []
    assert fake.calls == []


def test_run_collects_errors_and_ignores_actions_404(
    client: GitHubClient, fake: FakeGitHub
) -> None:
    cfg = config_from_dict(
        {
            "branches": {"enabled": False},
            "pull_requests": {"enabled": False},
            "labels": {"enabled": False},
            "hygiene": {"enabled": False},
            "archive": {"enabled": False},
        }
    )
    fake.add("GET", f"{BASE}/issues", {"message": "Issues are disabled"}, status=410)
    findings, errors = scanner(client, cfg).run()
    assert findings == []
    assert len(errors) == 1 and "[issues]" in errors[0] and "410" in errors[0]


def test_archived_repo_only_gets_repo_level_checks(client: GitHubClient, fake: FakeGitHub) -> None:
    findings, _ = scanner(client, archived=True, description=None).run()
    assert [f.category for f in findings] == [Category.HYGIENE]
    assert fake.calls == []
