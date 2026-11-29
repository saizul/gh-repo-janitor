from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from gh_repo_janitor import __version__
from gh_repo_janitor.cli import (
    EXIT_ACTION_FAILED,
    EXIT_ERROR,
    EXIT_FINDINGS,
    EXIT_OK,
    EXIT_USAGE,
    main,
)
from gh_repo_janitor.client import GitHubClient

from .conftest import API, FAKE_TOKEN, FakeGitHub, ago, repo_json

ARTIFACTS_ONLY = ["--only", "artifacts"]


class TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)


@pytest.fixture
def org(fake: FakeGitHub) -> FakeGitHub:
    fake.add("GET", "/users/acme", {"type": "Organization"})
    fake.add_pages("/orgs/acme/repos", [[repo_json("app")]])
    fake.add_pages(
        "/repos/acme/app/actions/artifacts",
        [
            {
                "artifacts": [
                    {
                        "id": 5,
                        "name": "dist",
                        "size_in_bytes": 2048,
                        "expired": False,
                        "created_at": ago(40),
                    }
                ]
            }
        ],
    )
    fake.add("DELETE", "/repos/acme/app/actions/artifacts/5", status=204)
    return fake


def invoke(fake: FakeGitHub, *argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()

    def factory(token: str) -> GitHubClient:
        assert token == FAKE_TOKEN
        return GitHubClient(
            token, base_url=API, transport=httpx.MockTransport(fake.handle), sleep=lambda s: None
        )

    code = main(
        list(argv), client_factory=factory, stdin=stdin or io.StringIO(), stdout=out, stderr=err
    )
    return code, out.getvalue(), err.getvalue()


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_no_command_prints_help(fake: FakeGitHub) -> None:
    code, _, err = invoke(fake)
    assert code == EXIT_USAGE
    assert "usage:" in err


def test_dry_run_markdown_to_stdout(org: FakeGitHub) -> None:
    code, out, err = invoke(org, "scan", "--owner", "acme", *ARTIFACTS_ONLY)
    assert code == EXIT_OK
    assert "would delete artifact" in out
    assert "scanning acme/app" in err
    assert org.paths("DELETE") == []
    assert FAKE_TOKEN not in out + err


def test_json_output_to_file(org: FakeGitHub, tmp_path: Path) -> None:
    target = tmp_path / "report.json"
    code, out, _ = invoke(
        org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "-f", "json", "-o", str(target), "-q"
    )
    assert code == EXIT_OK and out == ""
    data = json.loads(target.read_text())
    assert data["summary"]["actionable"] == 1


def test_summary_file_appends_markdown(org: FakeGitHub, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("existing\n")
    invoke(
        org,
        "scan",
        "--owner",
        "acme",
        *ARTIFACTS_ONLY,
        "-f",
        "json",
        "--summary-file",
        str(summary),
        "-q",
    )
    text = summary.read_text()
    assert text.startswith("existing\n# GitHub janitor report")


def test_fail_on_findings(org: FakeGitHub) -> None:
    code, _, _ = invoke(org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--fail-on-findings")
    assert code == EXIT_FINDINGS


def test_apply_with_yes(org: FakeGitHub) -> None:
    code, out, err = invoke(org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--apply", "--yes")
    assert code == EXIT_OK
    assert org.paths("DELETE") == ["/repos/acme/app/actions/artifacts/5"]
    assert "artifact deleted" in err
    assert "Mode: **apply**" in out


def test_apply_non_interactive_without_yes_refuses(org: FakeGitHub) -> None:
    code, _, err = invoke(org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--apply")
    assert code == EXIT_USAGE
    assert "--yes" in err
    assert org.paths("DELETE") == []


def test_apply_interactive_confirmed(org: FakeGitHub) -> None:
    code, _, err = invoke(
        org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--apply", stdin=TTY("yes\n")
    )
    assert code == EXIT_OK
    assert "1  delete artifact" in err
    assert len(org.paths("DELETE")) == 1


def test_apply_interactive_declined(org: FakeGitHub) -> None:
    code, out, err = invoke(
        org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--apply", stdin=TTY("no\n")
    )
    assert code == EXIT_OK
    assert "Aborted" in err and out == ""
    assert org.paths("DELETE") == []


def test_apply_failure_exit_code(org: FakeGitHub) -> None:
    org.add("DELETE", "/repos/acme/app/actions/artifacts/5", {"message": "Forbidden"}, status=403)
    code, _, err = invoke(org, "scan", "--owner", "acme", *ARTIFACTS_ONLY, "--apply", "-y")
    assert code == EXIT_ACTION_FAILED
    assert "FAILED" in err


def test_missing_token(fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    code, _, err = invoke(fake, "scan", "--owner", "acme")
    assert code == EXIT_USAGE
    assert "GITHUB_TOKEN" in err


def test_missing_owner(fake: FakeGitHub) -> None:
    code, _, err = invoke(fake, "scan")
    assert code == EXIT_USAGE and "--owner" in err


def test_bad_only_value(fake: FakeGitHub) -> None:
    code, _, err = invoke(fake, "scan", "--owner", "acme", "--only", "branches,cats")
    assert code == EXIT_USAGE and "cats" in err


def test_bad_config_file(fake: FakeGitHub, tmp_path: Path) -> None:
    cfg = tmp_path / "c.yml"
    cfg.write_text("branches:\n  nope: 1\n")
    code, _, err = invoke(fake, "scan", "--owner", "acme", "-c", str(cfg))
    assert code == EXIT_USAGE and "nope" in err


def test_negative_max_repos(fake: FakeGitHub) -> None:
    code, _, _ = invoke(fake, "scan", "--owner", "acme", "--max-repos", "-1")
    assert code == EXIT_USAGE


def test_api_error_exit_code(fake: FakeGitHub) -> None:
    code, _, err = invoke(fake, "scan", "--owner", "ghost")
    assert code == EXIT_ERROR
    assert "404" in err


def test_bad_credentials(fake: FakeGitHub) -> None:
    fake.add("GET", "/users/acme", {"message": "Bad credentials"}, status=401)
    code, _, err = invoke(fake, "scan", "--owner", "acme")
    assert code == EXIT_USAGE and "401" in err


def test_repo_flag_without_owner(fake: FakeGitHub) -> None:
    fake.add("GET", "/repos/octo/x", repo_json("x", owner="octo", description=None))
    code, out, _ = invoke(fake, "scan", "--repo", "octo/x", "--only", "hygiene")
    assert code == EXIT_OK
    assert "Missing description" in out


def test_init_config(tmp_path: Path, fake: FakeGitHub) -> None:
    target = tmp_path / "janitor.yml"
    code, _, _ = invoke(fake, "init-config", str(target))
    assert code == EXIT_OK and "branches:" in target.read_text()
    code, _, err = invoke(fake, "init-config", str(target))
    assert code == EXIT_USAGE and "exists" in err
    assert invoke(fake, "init-config", str(target), "--force")[0] == EXIT_OK
