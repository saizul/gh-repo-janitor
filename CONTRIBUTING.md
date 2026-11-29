# Contributing to gh-repo-janitor

Thanks for helping. This guide gets you from clone to pull request.

## Development setup

```bash
git clone https://github.com/saizul/gh-repo-janitor
cd gh-repo-janitor
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Python 3.11, 3.12 and 3.13 are tested in CI.

## Checks

Run the same steps as CI before opening a pull request:

```bash
ruff check .
ruff format --check .     # or `ruff format .` to fix
mypy
pytest --cov=gh_repo_janitor
python -m build           # optional, checks packaging
```

## Tests

- Tests never call the real GitHub API. `tests/conftest.py` has a small `FakeGitHub` router that
  plugs into `httpx.MockTransport`. Register responses with `fake.add(...)`, paginated lists with
  `fake.add_pages(...)` and custom logic with `fake.add_handler(...)`.
- Time is fixed with `NOW` and `ago(days)` so age-based rules are deterministic.
- Every new check needs tests for what it finds, what it skips, and the report-only versus
  actionable case.
- Never put real tokens in tests. Use `FAKE_TOKEN`.

## Project layout

```text
src/gh_repo_janitor/
  client.py    REST client: auth headers, pagination, rate limits, retries
  config.py    dataclass config, YAML loading and validation, sample config
  scanners.py  read-only checks that turn API data into findings
  janitor.py   repo discovery, scan orchestration, the --apply step
  report.py    Markdown and JSON reports
  cli.py       argparse entry point
action.yml     composite GitHub Action
```

## Adding a check

1. Add a config dataclass in `config.py` and a section in `SAMPLE_CONFIG`.
2. Add a `Category` (and an `Action` if it can change something) in `models.py`.
3. Add a `scan_*` method to `RepoScanner` and register it in `checks()`.
4. Handle the action in `janitor.apply_finding`.
5. Link the GitHub REST docs for each endpoint in your pull request.
6. Update README tables and CHANGELOG.

Destructive behaviour must stay behind both `--apply` and a config flag unless it is clearly
safe (deleting a merged branch is, closing someone's issue is not).

## Good first issues

1. Add `--since DAYS` to skip repositories without pushes in the last N days.
2. Add an HTML report format next to Markdown and JSON.
3. Allow glob patterns in `labels.keep` (for example `"area: *"`).
4. Show the total size of old artifacts per repository in the Markdown report.
5. Print a one-line summary to stderr at the end of a `--quiet` run when there are errors.
6. Add `branches.min_age_days` so freshly merged branches are kept for a few days.
7. Add `pull_requests.exempt_authors` (for example `dependabot[bot]`).
8. Support `GITHUB_TOKEN_FILE` to read the token from a file (useful with Docker secrets).
9. Add a `--list-checks` flag that prints every check with its default action.
10. Improve the error message when a fine-grained token lacks a permission, naming the permission.

Comment on an issue before starting so nobody duplicates work.

## Pull requests

- Keep each pull request focused on one change.
- Use clear commit messages in the imperative mood ("Add HTML report").
- Fill in the template, including how you tested.
- Be patient and kind in reviews; see the [Code of Conduct](CODE_OF_CONDUCT.md).

## Releasing (maintainers)

1. Update the version in `pyproject.toml` and `src/gh_repo_janitor/__init__.py`.
2. Move the `Unreleased` notes in `CHANGELOG.md` under the new version.
3. Tag `vX.Y.Z` and publish a GitHub release. The release workflow builds the sdist and wheel and
   attaches them to the release.
