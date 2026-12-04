"""Command-line entry point: ``python -m heirloom audit --owner <user>``."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from . import __version__
from .cluster import cluster
from .fetch import GitHubClient, HeirloomError, get_token
from .report import build_state, render_fingerprint, render_json, render_markdown
from .score import analyse, compute_risks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="heirloom",
        description=(
            "Advisory repo-estate reconciler: clusters an account's repos into lineages, "
            "elects a live head per family, emits KEEP/MERGE-INTO-HEAD/ARCHIVE/DELETE verdicts. "
            "Read-only — it never modifies anything on GitHub."
        ),
    )
    parser.add_argument("--version", action="version", version=f"heirloom {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="audit a GitHub owner's repo estate")
    audit.add_argument("--owner", required=True, help="GitHub login whose estate is audited")
    audit.add_argument(
        "--dry-run",
        action="store_true",
        help="mark the report as a dry run (the audit is read-only in every mode; nothing is filed)",
    )
    audit.add_argument(
        "--include-private",
        action="store_true",
        help=(
            "when the token identity differs from --owner, also include that owner's private "
            "repos visible to the token (collaborator visibility)"
        ),
    )
    audit.add_argument("--json", metavar="PATH", help="write the machine-readable model to PATH ('-' = stdout)")
    audit.add_argument("--md", metavar="PATH", help="write the markdown report to PATH ('-' = stdout; default: stdout)")
    audit.add_argument(
        "--fingerprint",
        metavar="PATH",
        help="write the stable change-detection projection to PATH (the weekly Action diffs this, not estate.json)",
    )
    return parser


def _write(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as err:
        raise HeirloomError(f"cannot write {path}: {err}") from err


def cmd_audit(args) -> int:
    now = datetime.now(timezone.utc)
    token = get_token()
    client = GitHubClient(token)
    repos, token_mode = client.list_repos(args.owner, include_private=args.include_private)
    if not repos:
        print(
            f"heirloom: no repositories visible for owner '{args.owner}' — "
            "check the spelling and the token's access.",
            file=sys.stderr,
        )
        return 2

    client.enrich(repos, now=now)
    result = cluster(repos)
    analysis = analyse(result, now)
    risks = compute_risks(analysis)
    state = build_state(args.owner, token_mode, args.dry_run, analysis, risks, now, client.notes)
    md = render_markdown(state)
    js = render_json(state)
    fp = render_fingerprint(state)

    if args.md and args.md != "-":
        _write(args.md, md)
    else:
        sys.stdout.write(md)
    if args.json == "-":
        sys.stdout.write(js)
    elif args.json:
        _write(args.json, js)
    if args.fingerprint == "-":
        sys.stdout.write(fp)
    elif args.fingerprint:
        _write(args.fingerprint, fp)

    counts = state["counts"]
    written = [
        p for p in (args.md, args.json, args.fingerprint) if p and p != "-"
    ]
    print(
        f"heirloom: {counts['total_repos']} repos · {counts['families']} families + "
        f"{counts['strays']} strays · KEEP {counts['keep']} / MERGE {counts['merge_into_head']} / "
        f"ARCHIVE {counts['archive']} / DELETE {counts['delete']}",
        file=sys.stderr,
    )
    if written:
        print("heirloom: wrote " + ", ".join(written), file=sys.stderr)
    print("heirloom: advisory only — nothing was executed against GitHub.", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            return cmd_audit(args)
    except HeirloomError as err:
        print(f"heirloom: {err}", file=sys.stderr)
        return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
