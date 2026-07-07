"""CLI entry point for reader-engine.

This is a Phase 0 skeleton: the argument surface is defined and stable, but the
command bodies are stubs. The engine implementation fills them in against the
preserved-item contract (CONTRACT.md).
"""

from __future__ import annotations

import argparse
import sys

from . import __version__


class NotImplementedCommand(Exception):
    """Raised by stub command handlers until the engine is implemented."""


def _stub(name: str) -> int:
    raise NotImplementedCommand(
        f"`reader {name}` is not implemented yet (Phase 0 skeleton). "
        f"See CONTRACT.md for the output contract this command must satisfy."
    )


def cmd_add_feed(args: argparse.Namespace) -> int:
    return _stub("add-feed")


def cmd_add_index(args: argparse.Namespace) -> int:
    return _stub("add-index")


def cmd_capture(args: argparse.Namespace) -> int:
    return _stub("capture")


def cmd_list(args: argparse.Namespace) -> int:
    return _stub("list")


def cmd_poll(args: argparse.Namespace) -> int:
    return _stub("poll")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reader",
        description="Follow RSS/Atom feeds, index pages, and single URLs; emit preserved-item folders.",
    )
    parser.add_argument("--version", action="version", version=f"reader-engine {__version__}")
    parser.add_argument(
        "--sources",
        default="sources.toml",
        help="Path to the source registry (default: sources.toml).",
    )
    parser.add_argument(
        "--out",
        default="out",
        help="Output directory for preserved-item folders (default: out/).",
    )
    parser.add_argument(
        "--state",
        default="state",
        help="Directory for per-source poller state (default: state/).",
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
    except NotImplementedCommand as exc:
        print(f"reader: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
