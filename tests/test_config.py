from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from gh_repo_janitor.config import (
    SAMPLE_CONFIG,
    Config,
    ConfigError,
    config_from_dict,
    load_config,
)


def test_defaults_are_safe() -> None:
    c = Config()
    assert c.branches.delete_merged is True
    assert c.branches.delete_stale is False
    assert c.pull_requests.close is False
    assert c.issues.close is False
    assert c.labels.delete is False
    assert c.archive.archive is False
    assert "main" in c.branches.protect


def test_none_path_returns_defaults() -> None:
    assert load_config(None) == Config()


def test_sample_config_parses_and_matches_defaults() -> None:
    parsed = config_from_dict(yaml.safe_load(SAMPLE_CONFIG))
    assert parsed == Config()


def test_load_from_file(tmp_path: Path) -> None:
    p = tmp_path / "j.yml"
    p.write_text("owner: acme\nbranches:\n  stale_days: 30\n  protect: [main]\n")
    c = load_config(p)
    assert c.owner == "acme"
    assert c.branches.stale_days == 30
    assert c.branches.protect == ["main"]
    assert c.issues.stale_days == 180


def test_empty_file_is_defaults(tmp_path: Path) -> None:
    p = tmp_path / "j.yml"
    p.write_text("")
    assert load_config(p) == Config()


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yml")


def test_invalid_yaml(tmp_path: Path) -> None:
    p = tmp_path / "j.yml"
    p.write_text("owner: [unclosed\n")
    with pytest.raises(ConfigError, match="Invalid YAML"):
        load_config(p)


def test_top_level_must_be_mapping(tmp_path: Path) -> None:
    p = tmp_path / "j.yml"
    p.write_text("- a\n- b\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(p)


def test_unknown_key_is_reported_with_allowed_keys() -> None:
    with pytest.raises(ConfigError, match=r"Unknown key\(s\) in config.branches: stail_days"):
        config_from_dict({"branches": {"stail_days": 3}})


def test_unknown_top_level_key() -> None:
    with pytest.raises(ConfigError, match="colour"):
        config_from_dict({"colour": "blue"})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"branches": {"stale_days": "ten"}}, "integer"),
        ({"branches": {"stale_days": -1}}, ">= 0"),
        ({"branches": {"stale_days": True}}, "integer"),
        ({"labels": {"delete": "yes"}}, "true or false"),
        ({"artifacts": {"min_size_mb": "big"}}, "number"),
        ({"exclude_repos": "x"}, "list of strings"),
        ({"owner": 5}, "string"),
        ({"branches": "nope"}, "mapping"),
        ({"pull_requests": {"comment": 3}}, "string"),
    ],
)
def test_type_validation(data: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        config_from_dict(data)


def test_float_accepts_int() -> None:
    assert config_from_dict({"artifacts": {"min_size_mb": 5}}).artifacts.min_size_mb == 5.0


def test_null_list_becomes_empty() -> None:
    assert config_from_dict({"exclude_repos": None}).exclude_repos == []


def test_bad_repo_entry() -> None:
    with pytest.raises(ConfigError, match="owner/name"):
        config_from_dict({"repos": ["a/b/c"]})


def test_comment_template_only_allows_days() -> None:
    with pytest.raises(ConfigError, match="days"):
        config_from_dict({"issues": {"comment": "bye {user}"}})
    ok = config_from_dict({"issues": {"comment": "idle {days}d"}})
    assert ok.issues.comment.format(days=3) == "idle 3d"


def test_exclude_patterns() -> None:
    c = config_from_dict({"exclude_repos": ["*-archive", "acme/legacy-*"]})
    assert c.is_excluded("old-archive", "acme/old-archive")
    assert c.is_excluded("legacy-api", "acme/legacy-api")
    assert not c.is_excluded("api", "acme/api")
