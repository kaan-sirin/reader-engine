"""Small pure helpers: timestamps, slugs, and plain-text metrics.

These have no I/O and no third-party deps so they are trivially testable.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone

__all__ = [
    "utc_now",
    "iso_z",
    "folder_stamp",
    "slugify",
    "collapse_ws",
    "reading_time_min",
    "excerpt",
]


def utc_now() -> datetime:
    """Timezone-aware current time in UTC."""
    return datetime.now(timezone.utc)


def iso_z(dt: datetime | None) -> str | None:
    """Render a datetime as UTC ISO8601 with a trailing ``Z``.

    Naive datetimes are assumed to already be UTC. Returns ``None`` for ``None``
    so manifest fields can carry the value straight through.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc).replace(microsecond=0)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def folder_stamp(dt: datetime) -> str:
    """Sortable ``YYYYMMDDTHHMMSSZ`` stamp used as a folder-name prefix."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def slugify(text: str, *, maxlen: int = 60) -> str:
    """ASCII, lower-case, hyphen-separated slug suitable for a folder name."""
    if not text:
        return "untitled"
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > maxlen:
        text = text[:maxlen].rsplit("-", 1)[0] or text[:maxlen]
    text = text.strip("-")
    return text or "untitled"


def collapse_ws(text: str) -> str:
    """Collapse all runs of whitespace to single spaces and strip."""
    return re.sub(r"\s+", " ", text or "").strip()


def reading_time_min(text_chars: int) -> int:
    """``ceil(chars / 1000)``, floored at 1 (per CONTRACT.md)."""
    return max(1, math.ceil(text_chars / 1000)) if text_chars else 1


def excerpt(text: str, *, n: int = 300) -> str:
    """First ``n`` chars of collapsed plain text, for list/river views."""
    text = collapse_ws(text)
    if len(text) <= n:
        return text
    cut = text[:n]
    # Prefer to break on a word boundary when one is reasonably close.
    if " " in cut[-40:]:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…"
