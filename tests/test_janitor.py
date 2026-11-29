from __future__ import annotations

import json

import pytest

from gh_repo_janitor.client import GitHubClient, GitHubError
from gh_repo_janitor.config import Config, config_from_dict
from gh_repo_janitor.janitor import apply_finding, apply_findings, discover_repos, scan
from gh_repo_janitor.models import Action, Category, Finding

from .conftest import NOW, FakeGitHub, repo_json


def only_hygiene(**extra: object) -> Config:
    data: dict[str, object] = {
        s: {"enabled": False}
        for s in (
            "branches",
            "pull_requests",
            "issues",
            "workflow_runs",
            "artifacts",
            "labels",
            "archive",
        )
    }
    data.update(extra)
    return config_from_dict(data)


# ------------------------------------------------------------- discovery


def test_discover_org_repos_filters(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/users/acme", {"login": "acme", "type": "Organization"})
    fake.add_pages(
        "/orgs/acme/repos",
        [
            [
                repo_json("zeta"),
                repo_json("alpha"),
                repo_json("forked", fork=True),
                repo_json("old", archived=True),
                repo_json("dead", disabled=True),
                repo_json("tmp-archive"),
            ]
        ],
    )
    cfg = config_from_dict({"owner": "acme", "exclude_repos": ["*-archive"]})
    repos = discover_repos(client, cfg)
    assert [r.name for r in repos] == ["alpha", "zeta"]
    assert fake.calls[1].url.params["type"] == "all"


def test_discover_includes_forks_and_archived_when_asked(
    client: GitHubClient, fake: FakeGitHub
) -> None:
    fake.add("GET", "/users/acme", {"type": "Organization"})
    fake.add_pages("/orgs/acme/repos", [[repo_json("f", fork=True), repo_json("a", archived=True)]])
    cfg = config_from_dict({"owner": "acme", "include_forks": True, "include_archived": True})
    assert len(discover_repos(client, cfg)) == 2


def test_discover_authenticated_user_uses_user_repos(
    client: GitHubClient, fake: FakeGitHub
) -> None:
    fake.add("GET", "/users/Saizul", {"type": "User"})
    fake.add("GET", "/user", {"login": "saizul"})
    fake.add_pages("/user/repos", [[repo_json("private-thing", owner="saizul", private=True)]])
    repos = discover_repos(client, config_from_dict({"owner": "Saizul"}))
    assert [r.full_name for r in repos] == ["saizul/private-thing"]
    assert fake.calls[-1].url.params["affiliation"] == "owner"


def test_discover_other_user(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/users/octo", {"type": "User"})
    fake.add("GET", "/user", {"login": "me"})
    fake.add_pages("/users/octo/repos", [[repo_json("hello", owner="octo")]])
    assert [r.name for r in discover_repos(client, config_from_dict({"owner": "octo"}))] == [
        "hello"
    ]


def test_discover_with_installation_token_without_user(
    client: GitHubClient, fake: FakeGitHub
) -> None:
    fake.add("GET", "/users/octo", {"type": "User"})
    fake.add("GET", "/user", {"message": "Resource not accessible by integration"}, status=403)
    fake.add_pages("/users/octo/repos", [[repo_json("hello", owner="octo")]])
    assert len(discover_repos(client, config_from_dict({"owner": "octo"}))) == 1


def test_discover_explicit_repos(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/repos/acme/api", repo_json("api", fork=True))
    fake.add("GET", "/repos/other/web", repo_json("web", owner="other"))
    cfg = config_from_dict({"owner": "acme", "repos": ["api", "other/web"]})
    assert [r.full_name for r in discover_repos(client, cfg)] == ["acme/api", "other/web"]


def test_discover_needs_owner(client: GitHubClient) -> None:
    with pytest.raises(GitHubError, match="owner"):
        discover_repos(client, Config())
    with pytest.raises(GitHubError, match="needs an owner"):
        discover_repos(client, config_from_dict({"repos": ["api"]}))


def test_discover_max_repos(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/users/acme", {"type": "Organization"})
    fake.add_pages("/orgs/acme/repos", [[repo_json("c"), repo_json("a"), repo_json("b")]])
    cfg = config_from_dict({"owner": "acme", "max_repos": 2})
    assert [r.name for r in discover_repos(client, cfg)] == ["a", "b"]


def test_scan_end_to_end_hygiene(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/users/acme", {"type": "Organization"})
    fake.add_pages("/orgs/acme/repos", [[repo_json("a", description=None), repo_json("b")]])
    seen: list[str] = []
    result = scan(client, only_hygiene(owner="acme"), now=NOW, progress=seen.append)
    assert seen == ["acme/a", "acme/b"]
    assert result.repos_scanned == ["acme/a", "acme/b"]
    assert [f.repo for f in result.findings] == ["acme/a"]
    # A scan never writes.
    assert fake.paths("DELETE") == [] and fake.paths("PATCH") == [] and fake.paths("POST") == []


def test_scan_owner_inferred_from_repos(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/repos/octo/x", repo_json("x", owner="octo"))
    result = scan(client, only_hygiene(repos=["octo/x"]), now=NOW)
    assert result.owner == "octo"


# ------------------------------------------------------------------ apply


def finding(action: Action, target: str = "t", **ref: object) -> Finding:
    return Finding(Category.HYGIENE, "acme/app", target, "r", action=action, ref=dict(ref))


def test_delete_branch_verifies_sha(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/repos/acme/app/git/ref/heads/feat/x", {"object": {"sha": "s1"}})
    fake.add("DELETE", "/repos/acme/app/git/refs/heads/feat/x", status=204)
    out = apply_finding(client, Config(), finding(Action.DELETE_BRANCH, "feat/x", sha="s1"))
    assert out.ok and out.message == "branch deleted"
    assert fake.paths("DELETE") == ["/repos/acme/app/git/refs/heads/feat/x"]


def test_delete_branch_skips_when_moved(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/repos/acme/app/git/ref/heads/x", {"object": {"sha": "new"}})
    out = apply_finding(client, Config(), finding(Action.DELETE_BRANCH, "x", sha="old"))
    assert not out.ok and "moved" in out.message
    assert fake.paths("DELETE") == []


def test_close_pr_comments_then_closes(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("POST", "/repos/acme/app/issues/4/comments", {"id": 1}, status=201)
    fake.add("PATCH", "/repos/acme/app/pulls/4", {"state": "closed"})
    out = apply_finding(client, Config(), finding(Action.CLOSE_PR, number=4, days=90))
    assert out.ok
    comment, patch = fake.calls
    assert "90 days" in json.loads(comment.content)["body"]
    assert json.loads(patch.content) == {"state": "closed"}


def test_close_issue_not_planned_without_comment(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("PATCH", "/repos/acme/app/issues/8", {"state": "closed"})
    cfg = config_from_dict({"issues": {"comment": ""}})
    out = apply_finding(client, cfg, finding(Action.CLOSE_ISSUE, number=8, days=180))
    assert out.ok
    assert fake.paths() == ["/repos/acme/app/issues/8"]
    assert json.loads(fake.calls[0].content) == {"state": "closed", "state_reason": "not_planned"}


@pytest.mark.parametrize(
    ("action", "ref", "path"),
    [
        (Action.DELETE_RUN, {"id": 11}, "/repos/acme/app/actions/runs/11"),
        (Action.DELETE_ARTIFACT, {"id": 22}, "/repos/acme/app/actions/artifacts/22"),
        (Action.DELETE_LABEL, {"name": "area: ui/ux"}, "/repos/acme/app/labels/area%3A%20ui%2Fux"),
    ],
)
def test_delete_actions(
    client: GitHubClient, fake: FakeGitHub, action: Action, ref: dict[str, object], path: str
) -> None:
    fake.add("DELETE", path, status=204)
    out = apply_finding(client, Config(), finding(action, **ref))
    assert out.ok, out.message
    assert fake.calls[0].url.raw_path.decode() == path


def test_archive_repo(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("PATCH", "/repos/acme/app", {"archived": True})
    assert apply_finding(client, Config(), finding(Action.ARCHIVE_REPO)).ok
    assert json.loads(fake.calls[0].content) == {"archived": True}


def test_apply_failure_is_captured(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("DELETE", "/repos/acme/app/actions/runs/1", {"message": "Forbidden"}, status=403)
    out = apply_finding(client, Config(), finding(Action.DELETE_RUN, id=1))
    assert not out.ok and "403" in out.message


def test_apply_findings_skips_report_only(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("DELETE", "/repos/acme/app/actions/runs/1", status=204)
    seen: list[object] = []
    results = apply_findings(
        client,
        Config(),
        [finding(Action.REPORT), finding(Action.DELETE_RUN, id=1)],
        progress=seen.append,
    )
    assert len(results) == 1 and results[0].ok
    assert seen == results
