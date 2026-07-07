"""Skeleton CLI smoke tests. Expanded by the engine implementation."""

import subprocess
import sys

import pytest

from reader.__main__ import build_parser, main


def test_version_flag():
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--version"])
    assert exc.value.code == 0


def test_subcommands_registered():
    parser = build_parser()
    for cmd in ("add-feed", "add-index", "capture", "list", "poll"):
        args = parser.parse_args([cmd] if cmd == "list" else [cmd] + (["u"] if cmd != "poll" else []))
        assert hasattr(args, "func")


def test_stub_commands_exit_nonzero():
    # Phase 0: command bodies are stubs and must fail cleanly (exit 2), not crash.
    assert main(["list"]) == 2


def test_module_invocation():
    proc = subprocess.run(
        [sys.executable, "-m", "reader", "--help"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "add-feed" in proc.stdout
