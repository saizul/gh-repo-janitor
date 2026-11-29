# gh-repo-janitor

[![CI](https://github.com/saizul/gh-repo-janitor/actions/workflows/ci.yml/badge.svg)](https://github.com/saizul/gh-repo-janitor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/saizul/gh-repo-janitor?sort=semver)](https://github.com/saizul/gh-repo-janitor/releases)
[![License: MIT](https://img.shields.io/github/license/saizul/gh-repo-janitor)](LICENSE)
[![Stars](https://img.shields.io/github/stars/saizul/gh-repo-janitor?style=social)](https://github.com/saizul/gh-repo-janitor/stargazers)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)

**Find and clean up GitHub clutter across a whole user or organization, safely.**

Merged branches nobody deleted, pull requests nobody looks at, issues from three years ago,
thousands of old workflow runs, artifacts eating your Actions storage, labels nobody uses,
repos without a description or license. `gh-repo-janitor` finds all of it in one pass and
writes a Markdown or JSON report. When you are happy with what it found, `--apply` cleans it up.

```console
$ export GITHUB_TOKEN=...            # read from the environment only
$ gh-repo-janitor scan --owner my-org
scanning my-org/api
scanning my-org/web
# GitHub janitor report: my-org
Scanned 2 repositories and found 37 items, 31 of them actionable.
Old artifacts use 1.8 GB of Actions storage.
...
$ gh-repo-janitor scan --owner my-org --apply   # asks before changing anything
```

## Features

- **Merged branches**, detected two ways: the compare API (branch fully contained in the default
  branch) and merged pull requests, so **squash and rebase merges are caught too**.
- **Stale branches**: unmerged branches with no commits for N days (report only by default).
- **Stale pull requests and issues**, with exempt labels, optional draft exemption, a polite
  closing comment, and issues closed as *not planned*.
- **Old workflow runs**, always keeping the newest N runs of every workflow.
- **Old artifacts**, with size filters and a total of the storage they use.
- **Unused labels**, keeping GitHub's default labels and your own allow list.
- **Repository hygiene**: missing description, license or topics.
- **Archive candidates**: repos with no pushes for a year and no open issues.
- **Safe by default**: dry run unless `--apply`; confirmation prompt; default, protected,
  pattern-protected and open-PR branches are never touched; a branch is only deleted if it still
  points at the commit seen during the scan; closing, label deletion and archiving are opt-in.
- **Works at scale**: `Link` header pagination, waits out primary rate limits, honours
  `retry-after` on secondary limits, retries 5xx responses.
- **Runs anywhere**: CLI, `python -m gh_repo_janitor`, or as a GitHub Action with the report in
  the job summary. GitHub Enterprise Server works through `GITHUB_API_URL`.
- Typed (mypy strict), two runtime dependencies (`httpx`, `PyYAML`).

## Install

Python 3.11 or newer.

```bash
pipx install git+https://github.com/saizul/gh-repo-janitor@v0.1.0
# or
pip install git+https://github.com/saizul/gh-repo-janitor@v0.1.0
```

Wheels and source archives are also attached to every
[GitHub release](https://github.com/saizul/gh-repo-janitor/releases). The package is not on PyPI
yet.

## Quick start

```bash
export GITHUB_TOKEN=...                       # a personal access token, see below

gh-repo-janitor scan --owner my-org           # dry run, Markdown report to stdout
gh-repo-janitor scan --owner my-org -o report.md
gh-repo-janitor scan --owner me --repo api --repo web --only branches,artifacts
gh-repo-janitor scan --owner my-org -f json -o report.json

gh-repo-janitor init-config janitor.yml       # commented config with every option
gh-repo-janitor scan -c janitor.yml --apply   # shows a summary and asks for "yes"
```

## CLI reference

```text
gh-repo-janitor scan [options]
  --owner NAME           user or organization to scan
  --repo NAME            only this repo (name or owner/name); repeatable
  -c, --config PATH      YAML config file
  --only LIST            comma-separated checks: branches, pull_requests, issues,
                         workflow_runs, artifacts, labels, hygiene, archive
  -f, --format md|json   report format (default md)
  -o, --output PATH      write the report to a file instead of stdout
  --summary-file PATH    also append the Markdown report here (e.g. $GITHUB_STEP_SUMMARY)
  --apply                perform the actions; asks for confirmation
  -y, --yes              skip the confirmation (required when stdin is not a terminal)
  --include-forks        also scan forks (skipped by default)
  --include-archived     also scan archived repos (skipped by default)
  --max-repos N          stop after N repositories
  --fail-on-findings     exit 3 when anything actionable is found (dry run)
  -v, --verbose          debug logging to stderr
  -q, --quiet            no progress output

gh-repo-janitor init-config [PATH] [--force]
gh-repo-janitor --version
```

Progress and logs go to stderr, the report to stdout, so `gh-repo-janitor scan ... > report.md`
works.

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | GitHub API or network error |
| 2 | Usage, config or authentication error |
| 3 | Actionable findings with `--fail-on-findings` |
| 4 | `--apply` ran but at least one action failed |

## What gets checked and what `--apply` does

| Check | Finds | `--apply` does | On by default |
| --- | --- | --- | --- |
| `branches` | merged branches | deletes the branch | yes |
| `branches` | stale unmerged branches | deletes if `delete_stale: true` | report only |
| `pull_requests` | open PRs idle for 90 days | comments and closes if `close: true` | report only |
| `issues` | open issues idle for 180 days | comments and closes as not planned if `close: true` | report only |
| `workflow_runs` | completed runs older than 30 days beyond the newest 5 per workflow | deletes the run | yes |
| `artifacts` | unexpired artifacts older than 7 days | deletes the artifact | yes |
| `labels` | labels on no issue or PR | deletes if `delete: true` | report only |
| `hygiene` | missing description, license or topics | nothing, report only | report only |
| `archive` | no pushes for 365 days, no open issues | archives if `archive: true` | report only |

Branches are never touched when they are the default branch, protected, match a `protect`
pattern (`main`, `master`, `develop`, `dev`, `release/*`, `gh-pages` by default), or are the head
of an open pull request. Archived repositories are read-only, so only `hygiene` and `archive`
run for them.

## Configuration

Every key is optional. `gh-repo-janitor init-config` writes the full file with comments; see
[`examples/janitor.yml`](examples/janitor.yml) and the more aggressive
[`examples/janitor-strict.yml`](examples/janitor-strict.yml).

```yaml
owner: my-org
exclude_repos: ["*-archive", "my-org/website"]   # glob on name or owner/name

branches:
  stale_days: 120
  delete_stale: false
  protect: [main, "release/*"]

pull_requests:
  stale_days: 60
  close: true
  exempt_drafts: true
  exempt_labels: [pinned, security]
  comment: "Closing after {days} days without activity. Reopen any time."

workflow_runs:
  older_than_days: 14
  keep_latest: 3

artifacts:
  older_than_days: 3
  min_size_mb: 1

labels:
  delete: true
  keep: [triage]
```

Unknown keys and wrong types are rejected with a clear message (`Unknown key(s) in
config.branches: stail_days`), so a typo never silently falls back to a default. CLI flags
override the file.

## Token permissions

The token is read from `GITHUB_TOKEN` only. A classic token needs the `repo` scope (`public_repo`
is enough for public repositories). For a fine-grained token, grant only what your checks need:

| Check | Read (scan) | Write (`--apply`) |
| --- | --- | --- |
| branches | Contents, Pull requests | Contents |
| pull_requests | Pull requests | Pull requests |
| issues, labels | Issues | Issues |
| workflow_runs, artifacts | Actions | Actions |
| archive | Metadata | Administration |

Write permissions are taken from GitHub's
[fine-grained token permission reference](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens).

## GitHub Action

```yaml
name: Repo janitor
on:
  schedule:
    - cron: "0 3 * * 1"
  workflow_dispatch:

jobs:
  janitor:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: saizul/gh-repo-janitor@v0.1.0
        with:
          owner: my-org
          config: .github/janitor.yml
          apply: "false"                        # set to "true" once you trust the report
          token: ${{ secrets.JANITOR_TOKEN }}   # PAT; GITHUB_TOKEN only covers this repo
```

| Input | Default | Description |
| --- | --- | --- |
| `owner` | repository owner | user or organization |
| `repos` | all | comma or newline separated list |
| `config` | none | path to the YAML config |
| `only` | all | comma-separated checks |
| `apply` | `false` | `true` performs the cleanup (no prompt) |
| `format` | `md` | `md` or `json` |
| `output` | `janitor-report.md` | report file; also exposed as the `report` output |
| `fail-on-findings` | `false` | fail the step when something actionable is found |
| `job-summary` | `true` | append the Markdown report to the job summary |
| `token` | `github.token` | token for the API |
| `python-version` | `3.12` | Python used to run the tool |

A complete scheduled workflow with a manual "apply" switch is in
[`examples/weekly-cleanup.yml`](examples/weekly-cleanup.yml).

## Examples

Only report Actions storage across an organization, as JSON for another tool:

```bash
gh-repo-janitor scan --owner my-org --only workflow_runs,artifacts -f json -o storage.json
jq '.summary.artifact_bytes' storage.json
```

Fail a CI job when repos lack a license or description:

```bash
gh-repo-janitor scan --owner my-org --only hygiene --fail-on-findings
```

Delete merged branches in one repo without a prompt:

```bash
gh-repo-janitor scan --owner me --repo api --only branches --apply --yes
```

## FAQ

**Is it safe to run?**
Without `--apply` it only sends `GET` requests. With `--apply` it shows how many of each action it
is about to perform and waits for you to type `yes`. Closing PRs and issues, deleting labels,
deleting stale unmerged branches and archiving repos also need their config flag.

**Why was a squash-merged branch detected but not a rebased one?**
Squash and rebase merges create new commits, so the compare API cannot see that the branch was
merged. The tool also checks the last 300 closed pull requests and treats a branch as merged when
a merged PR has the same head commit. Older merges fall back to the stale-branch rule.

**Can I undo a deletion?**
Deleted branches can be restored from the pull request page on GitHub. Deleted workflow runs,
artifacts and labels cannot be restored. Closed PRs and issues can be reopened. Archived repos
can be unarchived in the settings.

**It is slow on a big organization.**
Each branch costs one or two API calls and every run and artifact is listed. Use `--only`,
`--repo`, `max_branches` and `max_runs` to narrow the scan. Rate limits are waited out
automatically for up to 15 minutes at a time.

**Does it work with GitHub Enterprise Server?**
It uses `GITHUB_API_URL` (set automatically in Actions), for example
`https://ghe.example.com/api/v3`. It has only been tested against github.com.

**Why do I get errors for some repositories?**
Errors such as missing permissions are collected per repository and check and listed at the end
of the report, so one locked repo does not stop the scan.

## Roadmap

Ideas for upcoming releases. Items marked *good first issue* are a nice way to start.

- [ ] `--since` filter so only repos pushed recently are scanned (*good first issue*)
- [ ] Add an HTML report format (*good first issue*)
- [ ] Show the total number of workflow runs per repo in the summary (*good first issue*)
- [ ] `exclude_labels` for the label check using glob patterns (*good first issue*)
- [ ] Respect a `.github/janitor.yml` in each repo for per-repo overrides
- [ ] Old releases and pre-releases, stale deployments and environments
- [ ] Old GitHub Packages container versions
- [ ] Concurrency for large organizations, with a shared rate-limit budget
- [ ] Publish to PyPI

## Contributing

Contributions are welcome, from typo fixes to new checks. Read [CONTRIBUTING.md](CONTRIBUTING.md)
for setup, tests and a list of beginner-friendly issues. Please follow the
[Code of Conduct](CODE_OF_CONDUCT.md) and report security problems privately as described in
[SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © Saizul Amin
