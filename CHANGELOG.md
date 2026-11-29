# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-29

### Added

- `gh-repo-janitor scan` for a user, an organization or an explicit list of repositories.
- Checks: merged branches (compare API and merged pull requests, so squash merges are caught),
  stale unmerged branches, stale pull requests, stale issues, old workflow runs (keeping the
  newest N per workflow), old artifacts with size totals, unused labels, missing
  description/license/topics, and archive candidates.
- Dry run by default. `--apply` asks for confirmation, `--yes` for automation.
- Safety rails: default, protected, pattern-protected and open-PR branches are never touched;
  a branch is only deleted if it still points at the commit seen during the scan.
- YAML configuration with strict validation and `init-config` to write a commented sample.
- Markdown and JSON reports, `--summary-file` for GitHub job summaries.
- Pagination via `Link` headers, primary and secondary rate-limit handling, retries on 5xx.
- Composite GitHub Action (`action.yml`).

[Unreleased]: https://github.com/saizul/gh-repo-janitor/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/saizul/gh-repo-janitor/releases/tag/v0.1.0
