"""Command-line interface."""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from . import __version__
from .client import AuthError, GitHubClient, GitHubError, token_from_env
from .config import SAMPLE_CONFIG, SECTIONS, Config, ConfigError, load_config
from .janitor import apply_findings, scan
from .models import ActionResult, Finding
from .report import render

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_FINDINGS = 3
EXIT_ACTION_FAILED = 4

ClientFactory = Callable[[str], GitHubClient]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gh-repo-janitor",
        description="Find and clean up GitHub clutter across a user or organization. "
        "Dry run by default.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    s = sub.add_parser("scan", help="scan repositories and report (and optionally clean up)")
    s.add_argument("--owner", help="user or organization to scan")
    s.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="NAME",
        help="only scan this repo (name or owner/name); repeatable",
    )
    s.add_argument("-c", "--config", help="path to a YAML config file")
    s.add_argument(
        "--only",
        help=f"comma-separated checks to run: {','.join(SECTIONS)}",
    )
    s.add_argument("-f", "--format", choices=["md", "json"], default="md", help="report format")
    s.add_argument("-o", "--output", help="write the report to this file instead of stdout")
    s.add_argument("--summary-file", help="also append the Markdown report to this file")
    s.add_argument("--apply", action="store_true", help="perform the actions (asks to confirm)")
    s.add_argument("-y", "--yes", action="store_true", help="skip the confirmation prompt")
    s.add_argument("--include-forks", action="store_true", default=None)
    s.add_argument("--include-archived", action="store_true", default=None)
    s.add_argument("--max-repos", type=int, help="stop after this many repositories")
    s.add_argument(
        "--fail-on-findings",
        action="store_true",
        help=f"exit {EXIT_FINDINGS} if anything actionable was found (useful in CI)",
    )
    s.add_argument("-v", "--verbose", action="store_true", help="debug logging to stderr")
    s.add_argument("-q", "--quiet", action="store_true", help="no progress output")

    i = sub.add_parser("init-config", help="write a commented sample config file")
    i.add_argument("path", nargs="?", default="janitor.yml")
    i.add_argument("--force", action="store_true", help="overwrite an existing file")
    return parser


def _merge_cli(config: Config, args: argparse.Namespace) -> Config:
    if args.owner:
        config.owner = args.owner
    if args.repo:
        config.repos = list(args.repo)
    if args.include_forks:
        config.include_forks = True
    if args.include_archived:
        config.include_archived = True
    if args.max_repos is not None:
        if args.max_repos < 0:
            raise ConfigError("--max-repos must be >= 0")
        config.max_repos = args.max_repos
    return config


def _parse_only(value: str | None) -> list[str] | None:
    if not value:
        return None
    names = [v.strip() for v in value.split(",") if v.strip()]
    unknown = [n for n in names if n not in SECTIONS]
    if unknown:
        raise ConfigError(f"Unknown check(s) for --only: {', '.join(unknown)}")
    return names


def _confirm(findings: list[Finding], stdin: TextIO, stderr: TextIO) -> bool:
    counts = Counter(f.action.value for f in findings)
    stderr.write("About to perform these changes:\n")
    for action, count in sorted(counts.items()):
        stderr.write(f"  {count:>5}  {action.replace('_', ' ')}\n")
    stderr.write("Type 'yes' to continue: ")
    stderr.flush()
    answer = stdin.readline().strip().lower()
    return answer == "yes"


def _default_factory(token: str) -> GitHubClient:
    return GitHubClient(token)


def run_scan(
    args: argparse.Namespace,
    *,
    client_factory: ClientFactory,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    try:
        config = _merge_cli(load_config(args.config), args)
        only = _parse_only(args.only)
    except ConfigError as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_USAGE
    if not config.owner and not any("/" in r for r in config.repos):
        stderr.write("error: pass --owner (or set `owner:` in the config)\n")
        return EXIT_USAGE

    try:
        token = token_from_env()
    except AuthError as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_USAGE

    def progress(name: str) -> None:
        if not args.quiet:
            stderr.write(f"scanning {name}\n")

    def action_progress(outcome: ActionResult) -> None:
        if not args.quiet:
            status = "ok" if outcome.ok else "FAILED"
            f = outcome.finding
            stderr.write(f"{status:>6}  {f.repo}  {f.target}: {outcome.message}\n")

    client = client_factory(token)
    try:
        result = scan(client, config, only=only, progress=progress)
        actionable = [f for f in result.findings if f.actionable]
        if args.apply and actionable:
            if not args.yes:
                if not stdin.isatty():
                    stderr.write(
                        "error: --apply needs confirmation; pass --yes when not running "
                        "interactively\n"
                    )
                    return EXIT_USAGE
                if not _confirm(actionable, stdin, stderr):
                    stderr.write("Aborted, nothing was changed.\n")
                    return EXIT_OK
            result.actions = apply_findings(client, config, actionable, action_progress)
            result.applied = True
        elif args.apply:
            result.applied = True
    except AuthError as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_USAGE
    except GitHubError as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_ERROR
    finally:
        client.close()

    report = render(result, args.format)
    if args.output:
        Path(args.output).write_text(report, encoding="utf-8")
        if not args.quiet:
            stderr.write(f"report written to {args.output}\n")
    else:
        stdout.write(report)
    if args.summary_file:
        md = report if args.format == "md" else render(result, "md")
        with open(args.summary_file, "a", encoding="utf-8") as fh:
            fh.write(md)

    if any(not a.ok for a in result.actions):
        return EXIT_ACTION_FAILED
    if args.fail_on_findings and actionable and not result.applied:
        return EXIT_FINDINGS
    return EXIT_OK


def run_init(args: argparse.Namespace, stderr: TextIO) -> int:
    path = Path(args.path)
    if path.exists() and not args.force:
        stderr.write(f"error: {path} already exists (use --force to overwrite)\n")
        return EXIT_USAGE
    path.write_text(SAMPLE_CONFIG, encoding="utf-8")
    stderr.write(f"wrote {path}\n")
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: ClientFactory = _default_factory,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    err = stderr or sys.stderr
    if args.command is None:
        parser.print_help(err)
        return EXIT_USAGE
    if args.command == "init-config":
        return run_init(args, err)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=err,
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
    return run_scan(
        args,
        client_factory=client_factory,
        stdin=stdin or sys.stdin,
        stdout=stdout or sys.stdout,
        stderr=err,
    )
