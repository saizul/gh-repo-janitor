"""YAML configuration with strict validation and safe defaults."""

from __future__ import annotations

import dataclasses
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar, get_type_hints

import yaml


class ConfigError(ValueError):
    """Raised for invalid configuration files."""


DEFAULT_LABELS = (
    "bug",
    "documentation",
    "duplicate",
    "enhancement",
    "good first issue",
    "help wanted",
    "invalid",
    "question",
    "wontfix",
)

DEFAULT_STALE_COMMENT = (
    "Closing this as it has had no activity for {days} days. "
    "Feel free to reopen if it is still relevant."
)


@dataclass
class BranchRules:
    enabled: bool = True
    delete_merged: bool = True
    stale_days: int = 120
    delete_stale: bool = False
    protect: list[str] = field(
        default_factory=lambda: ["main", "master", "develop", "dev", "release/*", "gh-pages"]
    )
    skip_open_pr_heads: bool = True
    max_branches: int = 500


@dataclass
class StaleRules:
    enabled: bool = True
    stale_days: int = 90
    close: bool = False
    exempt_labels: list[str] = field(default_factory=lambda: ["pinned", "security", "keep"])
    comment: str = DEFAULT_STALE_COMMENT


@dataclass
class PullRequestRules(StaleRules):
    exempt_drafts: bool = False


@dataclass
class IssueRules(StaleRules):
    stale_days: int = 180


@dataclass
class WorkflowRunRules:
    enabled: bool = True
    older_than_days: int = 30
    keep_latest: int = 5
    delete: bool = True
    max_runs: int = 2000


@dataclass
class ArtifactRules:
    enabled: bool = True
    older_than_days: int = 7
    min_size_mb: float = 0.0
    include_expired: bool = False
    delete: bool = True


@dataclass
class LabelRules:
    enabled: bool = True
    keep_default_labels: bool = True
    keep: list[str] = field(default_factory=list)
    delete: bool = False


@dataclass
class HygieneRules:
    enabled: bool = True
    require_description: bool = True
    require_license: bool = True
    require_topics: bool = True
    skip_private: bool = False


@dataclass
class ArchiveRules:
    enabled: bool = True
    inactive_days: int = 365
    archive: bool = False
    require_no_open_issues: bool = True


@dataclass
class Config:
    owner: str | None = None
    repos: list[str] = field(default_factory=list)
    exclude_repos: list[str] = field(default_factory=list)
    include_forks: bool = False
    include_archived: bool = False
    max_repos: int = 0
    branches: BranchRules = field(default_factory=BranchRules)
    pull_requests: PullRequestRules = field(default_factory=PullRequestRules)
    issues: IssueRules = field(default_factory=IssueRules)
    workflow_runs: WorkflowRunRules = field(default_factory=WorkflowRunRules)
    artifacts: ArtifactRules = field(default_factory=ArtifactRules)
    labels: LabelRules = field(default_factory=LabelRules)
    hygiene: HygieneRules = field(default_factory=HygieneRules)
    archive: ArchiveRules = field(default_factory=ArchiveRules)

    def is_excluded(self, repo_name: str, full_name: str) -> bool:
        return any(
            fnmatch.fnmatchcase(repo_name, pat) or fnmatch.fnmatchcase(full_name, pat)
            for pat in self.exclude_repos
        )


SECTIONS = (
    "branches",
    "pull_requests",
    "issues",
    "workflow_runs",
    "artifacts",
    "labels",
    "hygiene",
    "archive",
)

T = TypeVar("T")


def _check_type(where: str, value: Any, expected: Any) -> Any:
    origin = getattr(expected, "__origin__", None)
    if expected is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{where} must be true or false, got {value!r}")
        return value
    if expected is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where} must be an integer, got {value!r}")
        if value < 0:
            raise ConfigError(f"{where} must be >= 0, got {value}")
        return value
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{where} must be a number, got {value!r}")
        if value < 0:
            raise ConfigError(f"{where} must be >= 0, got {value}")
        return float(value)
    if expected is str:
        if not isinstance(value, str):
            raise ConfigError(f"{where} must be a string, got {value!r}")
        return value
    if origin is list:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{where} must be a list of strings")
        return list(value)
    if expected == (str | None):
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{where} must be a string")
        return value
    return value  # pragma: no cover - all field types are handled above


def _build(cls: type[T], data: Any, where: str) -> T:
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise ConfigError(f"{where} must be a mapping")
    hints = get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    unknown = sorted(set(data) - names)
    if unknown:
        raise ConfigError(
            f"Unknown key(s) in {where}: {', '.join(unknown)}. Allowed: {', '.join(sorted(names))}"
        )
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        expected = hints[key]
        if dataclasses.is_dataclass(expected):
            kwargs[key] = _build(expected, value, f"{where}.{key}")  # type: ignore[arg-type]
        else:
            kwargs[key] = _check_type(f"{where}.{key}", value, expected)
    return cls(**kwargs)


def config_from_dict(data: dict[str, Any] | None) -> Config:
    config = _build(Config, data or {}, "config")
    for repo in config.repos:
        if repo.count("/") > 1 or not repo.strip("/"):
            raise ConfigError(f"config.repos entry {repo!r} must be 'name' or 'owner/name'")
    _validate_template(config.pull_requests.comment, "pull_requests.comment")
    _validate_template(config.issues.comment, "issues.comment")
    return config


def _validate_template(template: str, where: str) -> None:
    try:
        template.format(days=1)
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(f"{where} may only use the {{days}} placeholder ({exc})") from exc


def load_config(path: str | Path | None) -> Config:
    """Load a YAML config. ``None`` returns the defaults."""
    if path is None:
        return Config()
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"Config file not found: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {p}: {exc}") from exc
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{p} must contain a YAML mapping at the top level")
    return config_from_dict(data)


SAMPLE_CONFIG = """\
# gh-repo-janitor configuration. Every key is optional; shown values are the defaults
# unless noted. Nothing is changed unless you pass --apply.

# owner: my-org              # user or organization (or pass --owner)
# repos: [api, web]          # limit to these repos (name or owner/name); empty = all
exclude_repos: []            # glob patterns, e.g. ["*-archive", "my-org/legacy-*"]
include_forks: false
include_archived: false
max_repos: 0                 # 0 = no limit

branches:
  enabled: true
  delete_merged: true        # merged branches are deleted on --apply
  stale_days: 120
  delete_stale: false        # stale but unmerged branches are only reported
  protect: [main, master, develop, dev, "release/*", gh-pages]
  skip_open_pr_heads: true   # never touch a branch that backs an open PR
  max_branches: 500          # per repo

pull_requests:
  enabled: true
  stale_days: 90
  close: false
  exempt_drafts: false
  exempt_labels: [pinned, security, keep]
  comment: >-
    Closing this as it has had no activity for {days} days.
    Feel free to reopen if it is still relevant.

issues:
  enabled: true
  stale_days: 180
  close: false
  exempt_labels: [pinned, security, keep]

workflow_runs:
  enabled: true
  older_than_days: 30
  keep_latest: 5             # always keep the newest N runs of each workflow
  delete: true
  max_runs: 2000             # per repo, newest first

artifacts:
  enabled: true
  older_than_days: 7
  min_size_mb: 0
  include_expired: false     # expired artifacts no longer count toward storage
  delete: true

labels:
  enabled: true
  keep_default_labels: true  # bug, enhancement, good first issue, ...
  keep: []
  delete: false

hygiene:
  enabled: true
  require_description: true
  require_license: true
  require_topics: true
  skip_private: false

archive:
  enabled: true
  inactive_days: 365
  archive: false             # archiving is opt-in
  require_no_open_issues: true
"""
