from __future__ import annotations

import json

import pytest

from gh_repo_janitor.models import Action, ActionResult, Category, Finding, ScanResult
from gh_repo_janitor.report import render, summarize, to_json, to_markdown

from .conftest import NOW


def sample() -> ScanResult:
    return ScanResult(
        owner="acme",
        repos_scanned=["acme/app", "acme/web"],
        findings=[
            Finding(
                Category.MERGED_BRANCH,
                "acme/app",
                "feat|pipe",
                "Merged: PR #1 was merged",
                action=Action.DELETE_BRANCH,
                url="https://github.com/acme/app/tree/feat",
            ),
            Finding(
                Category.ARTIFACT,
                "acme/web",
                "dist",
                "3.0 MB, 20 days old",
                action=Action.DELETE_ARTIFACT,
                size_bytes=3 * 1024 * 1024,
            ),
            Finding(Category.HYGIENE, "acme/web", "web", "Missing license"),
        ],
        errors=["acme/web [labels]: boom"],
    )


def test_summary_counts() -> None:
    s = summarize(sample())
    assert s["repos_scanned"] == 2
    assert s["findings"] == 3
    assert s["actionable"] == 2
    assert s["artifact_bytes"] == 3 * 1024 * 1024
    assert s["by_category"]["merged_branch"] == 1
    assert s["by_category"]["stale_pr"] == 0
    assert s["errors"] == 1


def test_json_report_shape() -> None:
    data = json.loads(to_json(sample(), generated_at=NOW))
    assert data["tool"] == "gh-repo-janitor"
    assert data["mode"] == "dry-run"
    assert data["generated_at"] == "2026-06-01T12:00:00+00:00"
    assert data["findings"][0]["category"] == "merged_branch"
    assert data["findings"][0]["action"] == "delete_branch"
    assert data["errors"] == ["acme/web [labels]: boom"]


def test_markdown_dry_run() -> None:
    md = to_markdown(sample(), generated_at=NOW)
    assert md.startswith("# GitHub janitor report: acme")
    assert "dry run (nothing was changed)" in md
    assert "## Merged branches (1)" in md
    assert "would delete branch" in md
    assert "report only" in md
    assert "3.0 MB" in md
    assert "## Errors (1)" in md
    assert "--apply" in md
    assert "## Stale pull requests" not in md


def test_markdown_escapes_pipes_and_links() -> None:
    md = to_markdown(sample(), generated_at=NOW)
    assert "[feat\\|pipe](https://github.com/acme/app/tree/feat)" in md
    assert "`dist`" in md


def test_markdown_apply_mode_lists_actions() -> None:
    result = sample()
    result.applied = True
    result.actions = [
        ActionResult(result.findings[0], True, "branch deleted"),
        ActionResult(result.findings[1], False, "HTTP 403"),
    ]
    md = to_markdown(result, generated_at=NOW)
    assert "Mode: **apply**" in md
    assert "## Actions (1/2 succeeded)" in md
    assert "failed: HTTP 403" in md
    assert "Run again with `--apply`" not in md
    assert json.loads(to_json(result))["actions"][1]["ok"] is False


def test_empty_report() -> None:
    md = to_markdown(ScanResult(owner="acme"), generated_at=NOW)
    assert "found **0** items" in md
    assert "--apply" not in md


def test_render_dispatch() -> None:
    assert render(sample(), "json").startswith("{")
    assert render(sample(), "markdown").startswith("#")
    with pytest.raises(ValueError, match="Unknown"):
        render(sample(), "html")
