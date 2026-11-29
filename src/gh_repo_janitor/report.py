"""Markdown and JSON reports."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from . import __version__
from .models import CATEGORY_TITLES, Category, Finding, ScanResult
from .scanners import human_size, now_utc


def summarize(result: ScanResult) -> dict[str, Any]:
    by_cat = Counter(f.category for f in result.findings)
    actionable = sum(1 for f in result.findings if f.actionable)
    reclaim = sum(f.size_bytes for f in result.findings if f.category is Category.ARTIFACT)
    return {
        "repos_scanned": len(result.repos_scanned),
        "findings": len(result.findings),
        "actionable": actionable,
        "artifact_bytes": reclaim,
        "by_category": {c.value: by_cat.get(c, 0) for c in Category},
        "errors": len(result.errors),
    }


def to_json(result: ScanResult, *, generated_at: datetime | None = None) -> str:
    payload = {
        "tool": "gh-repo-janitor",
        "version": __version__,
        "generated_at": (generated_at or now_utc()).isoformat(timespec="seconds"),
        "owner": result.owner,
        "mode": "apply" if result.applied else "dry-run",
        "summary": summarize(result),
        "repos": result.repos_scanned,
        "findings": [f.to_dict() for f in result.findings],
        "actions": [a.to_dict() for a in result.actions],
        "errors": result.errors,
    }
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _target(f: Finding) -> str:
    label = _cell(f.target)
    return f"[{label}]({f.url})" if f.url else f"`{label}`"


def _will(f: Finding, applied: bool) -> str:
    if not f.actionable:
        return "report only"
    verb = f.action.value.replace("_", " ")
    return verb if applied else f"would {verb}"


def to_markdown(result: ScanResult, *, generated_at: datetime | None = None) -> str:
    summary = summarize(result)
    when = (generated_at or now_utc()).strftime("%Y-%m-%d %H:%M UTC")
    mode = "apply" if result.applied else "dry run (nothing was changed)"
    lines = [
        f"# GitHub janitor report: {result.owner or 'repositories'}",
        "",
        f"Generated {when} by gh-repo-janitor {__version__}. Mode: **{mode}**.",
        "",
        f"Scanned **{summary['repos_scanned']}** repositories and found "
        f"**{summary['findings']}** items, **{summary['actionable']}** of them actionable.",
    ]
    if summary["artifact_bytes"]:
        lines.append(
            f"Old artifacts use **{human_size(summary['artifact_bytes'])}** of Actions storage."
        )
    lines += ["", "| Category | Count |", "| --- | ---: |"]
    for cat in Category:
        lines.append(f"| {CATEGORY_TITLES[cat]} | {summary['by_category'][cat.value]} |")

    grouped: dict[Category, list[Finding]] = defaultdict(list)
    for f in result.findings:
        grouped[f.category].append(f)
    for cat in Category:
        items = grouped.get(cat)
        if not items:
            continue
        lines += ["", f"## {CATEGORY_TITLES[cat]} ({len(items)})", ""]
        lines += ["| Repository | Item | Reason | Action |", "| --- | --- | --- | --- |"]
        for f in sorted(items, key=lambda x: (x.repo.lower(), x.target.lower())):
            lines.append(
                f"| {_cell(f.repo)} | {_target(f)} | {_cell(f.reason)} | "
                f"{_will(f, result.applied)} |"
            )

    if result.actions:
        ok = sum(1 for a in result.actions if a.ok)
        lines += ["", f"## Actions ({ok}/{len(result.actions)} succeeded)", ""]
        lines += ["| Repository | Item | Result |", "| --- | --- | --- |"]
        for a in result.actions:
            status = "ok" if a.ok else "failed"
            lines.append(
                f"| {_cell(a.finding.repo)} | {_cell(a.finding.target)} | "
                f"{status}: {_cell(a.message)} |"
            )

    if result.errors:
        lines += ["", f"## Errors ({len(result.errors)})", ""]
        lines += [f"- {_cell(e)}" for e in result.errors]

    if not result.applied and summary["actionable"]:
        lines += ["", "Run again with `--apply` to perform the actions above."]
    return "\n".join(lines) + "\n"


def render(result: ScanResult, fmt: str, *, generated_at: datetime | None = None) -> str:
    if fmt == "json":
        return to_json(result, generated_at=generated_at)
    if fmt in ("md", "markdown"):
        return to_markdown(result, generated_at=generated_at)
    raise ValueError(f"Unknown report format: {fmt}")
