# Security policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 0.1.x   | yes       |

## Reporting a vulnerability

Please do not open a public issue for security problems.

Report it privately through GitHub: open the
[Security tab](https://github.com/saizul/gh-repo-janitor/security) of this repository and
choose **Report a vulnerability**. Include the version, what you ran, what happened, and what
you expected. A minimal reproduction helps a lot.

You can expect an acknowledgement within 3 working days and a status update within 10. Once a
fix is released you will be credited in the changelog unless you prefer otherwise.

## How the tool handles credentials

- The token is read only from the `GITHUB_TOKEN` environment variable. There is no flag for it,
  so it does not end up in shell history or process listings.
- The token is sent only to the configured API host (`GITHUB_API_URL`, default
  `https://api.github.com`). Pagination links pointing anywhere else are refused.
- The token is never written to logs, reports or error messages.
- Every run is a dry run unless `--apply` is passed, and `--apply` asks for confirmation unless
  `--yes` is given.

Use the narrowest token that covers the checks you run, and prefer a fine-grained token limited
to the repositories you want to clean.
