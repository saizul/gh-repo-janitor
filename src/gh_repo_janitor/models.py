"""Plain data types shared by scanners, actions and reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class Category(StrEnum):
    MERGED_BRANCH = "merged_branch"
    STALE_BRANCH = "stale_branch"
    STALE_PR = "stale_pr"
    STALE_ISSUE = "stale_issue"
    WORKFLOW_RUN = "workflow_run"
    ARTIFACT = "artifact"
    UNUSED_LABEL = "unused_label"
    HYGIENE = "hygiene"
    ARCHIVE_CANDIDATE = "archive_candidate"


CATEGORY_TITLES: dict[Category, str] = {
    Category.MERGED_BRANCH: "Merged branches",
    Category.STALE_BRANCH: "Stale branches",
    Category.STALE_PR: "Stale pull requests",
    Category.STALE_ISSUE: "Stale issues",
    Category.WORKFLOW_RUN: "Old workflow runs",
    Category.ARTIFACT: "Old artifacts",
    Category.UNUSED_LABEL: "Unused labels",
    Category.HYGIENE: "Repository hygiene",
    Category.ARCHIVE_CANDIDATE: "Archive candidates",
}


class Action(StrEnum):
    """What ``--apply`` would do with a finding. ``REPORT`` means nothing."""

    DELETE_BRANCH = "delete_branch"
    CLOSE_PR = "close_pr"
    CLOSE_ISSUE = "close_issue"
    DELETE_RUN = "delete_run"
    DELETE_ARTIFACT = "delete_artifact"
    DELETE_LABEL = "delete_label"
    ARCHIVE_REPO = "archive_repo"
    REPORT = "report"


@dataclass(frozen=True)
class Repo:
    owner: str
    name: str
    default_branch: str = "main"
    archived: bool = False
    fork: bool = False
    disabled: bool = False
    private: bool = False
    description: str | None = None
    has_license: bool = False
    topics: tuple[str, ...] = ()
    pushed_at: str | None = None
    open_issues_count: int = 0

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Repo:
        owner = data.get("owner") or {}
        full = str(data.get("full_name") or "")
        owner_login = str(owner.get("login") or full.split("/")[0])
        return cls(
            owner=owner_login,
            name=str(data["name"]),
            default_branch=str(data.get("default_branch") or "main"),
            archived=bool(data.get("archived")),
            fork=bool(data.get("fork")),
            disabled=bool(data.get("disabled")),
            private=bool(data.get("private")),
            description=data.get("description") or None,
            has_license=data.get("license") is not None,
            topics=tuple(data.get("topics") or ()),
            pushed_at=data.get("pushed_at"),
            open_issues_count=int(data.get("open_issues_count") or 0),
        )


@dataclass
class Finding:
    category: Category
    repo: str
    target: str
    reason: str
    action: Action = Action.REPORT
    url: str | None = None
    size_bytes: int = 0
    ref: dict[str, Any] = field(default_factory=dict)

    @property
    def actionable(self) -> bool:
        return self.action is not Action.REPORT

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["category"] = self.category.value
        data["action"] = self.action.value
        return data


@dataclass
class ActionResult:
    finding: Finding
    ok: bool
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.finding.repo,
            "category": self.finding.category.value,
            "target": self.finding.target,
            "action": self.finding.action.value,
            "ok": self.ok,
            "message": self.message,
        }


@dataclass
class ScanResult:
    owner: str
    repos_scanned: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    actions: list[ActionResult] = field(default_factory=list)
    applied: bool = False
