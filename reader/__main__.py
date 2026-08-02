"""CLI entry point for reader-engine.

The argument surface was fixed in the Phase 0 skeleton; the command bodies here
delegate to :mod:`reader.engine`, which produces preserved-item folders per
CONTRACT.md.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__, engine
from .fetch import Fetcher, FetchError


def _fetcher(args: argparse.Namespace) -> Fetcher:
    return Fetcher(
        min_interval=args.rate_limit,
        respect_robots=not args.no_robots,
    )


def cmd_add_feed(args: argparse.Namespace) -> int:
    src = engine.add_feed(args.sources, args.url, _fetcher(args))
    print(f"added feed source {src.id!r}: {src.url}")
    if src.title:
        print(f"  title: {src.title}")
    print(f"  registered in {args.sources}")
    return 0


def cmd_add_index(args: argparse.Namespace) -> int:
    src = engine.add_index(args.sources, args.url, _fetcher(args))
    print(f"added index source {src.id!r}: {src.url}")
    if src.title:
        print(f"  title: {src.title}")
    print(f"  registered in {args.sources}")
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    src, result = engine.capture(
        args.sources, args.out, args.state, args.url, _fetcher(args)
    )
    if result and result.written:
        print(f"captured {src.id!r} -> {result.path}")
    else:
        print(f"captured {src.id!r} ({result.folder_name if result else 'nothing'})")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    rows = engine.list_sources(args.sources, args.state)
    if not rows:
        print(f"no sources registered in {args.sources}")
        return 0
    for row in rows:
        s = row.source
        flags = []
        if not s.enabled:
            flags.append("disabled")
        if s.kind == "single":
            flags.append("captured" if s.captured else "pending")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        print(f"{s.id}  ({s.kind}){flag_str}")
        print(f"    url: {s.url}")
        if s.title:
            print(f"    title: {s.title}")
        polled = row.last_polled or "never"
        print(f"    last_polled: {polled}   seen: {row.seen_count}")
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    report = engine.poll(
        args.sources,
        args.out,
        args.state,
        source_id=args.source,
        dry_run=args.dry_run,
        fetcher=_fetcher(args),
    )
    prefix = "[dry-run] " if args.dry_run else ""
    for rep in report.sources:
        if rep.status == "ok":
            n = len(rep.new_items)
            print(f"{prefix}{rep.source_id} ({rep.kind}): {n} new")
            for name in rep.new_items:
                print(f"    + {name}")
        else:
            detail = rep.error or rep.note
            line = f"{prefix}{rep.source_id} ({rep.kind}): {rep.status}"
            print(f"{line} — {detail}" if detail else line)
    verb = "would emit" if args.dry_run else "emitted"
    print(f"{prefix}{verb} {report.total_new} new item(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reader",
        description="Follow RSS/Atom feeds, index pages, and single URLs; emit preserved-item folders.",
    )
    parser.add_argument("--version", action="version", version=f"reader-engine {__version__}")
    # Paths default to CLI-friendly names but fall back to env so a host adapter
    # (e.g. the vault) can point the engine at its own locations without flags.
    parser.add_argument(
        "--sources",
        default=os.environ.get("READER_CONFIG") or "sources.toml",
        help="Path to the source registry (env: READER_CONFIG; default: sources.toml).",
    )
    parser.add_argument(
        "--out",
        default=os.environ.get("READER_STORE") or "out",
        help="Output directory for preserved-item folders (env: READER_STORE; default: out/).",
    )
    parser.add_argument(
        "--state",
        default=os.environ.get("READER_STATE") or "state",
        help="Directory for per-source poller state (env: READER_STATE; default: state/).",
    )
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        help="Minimum seconds between requests to the same host (default: 1.0).",
    )
    parser.add_argument(
        "--no-robots",
        action="store_true",
        help="Do not consult robots.txt when crawling index pages.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_add_feed = sub.add_parser("add-feed", help="Auto-discover a feed from a site URL and register it.")
    p_add_feed.add_argument("url")
    p_add_feed.set_defaults(func=cmd_add_feed)

    p_add_index = sub.add_parser("add-index", help="Register an archive/index page to watch (scrape + diff).")
    p_add_index.add_argument("url")
    p_add_index.set_defaults(func=cmd_add_index)

    p_capture = sub.add_parser("capture", help="Single-URL read-later: capture one URL once.")
    p_capture.add_argument("url")
    p_capture.set_defaults(func=cmd_capture)

    p_list = sub.add_parser("list", help="Show sources and poller state.")
    p_list.set_defaults(func=cmd_list)

    p_poll = sub.add_parser("poll", help="Poll all/one source and emit new preserved items.")
    p_poll.add_argument("--source", help="Poll only this source id.")
    p_poll.add_argument("--dry-run", action="store_true", help="Report new items without writing them.")
    p_poll.set_defaults(func=cmd_poll)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (FetchError, ValueError) as exc:
        print(f"reader: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
