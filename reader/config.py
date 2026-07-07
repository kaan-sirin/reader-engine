"""The ``sources.toml`` registry: load, mutate, and persist source entries.

The file is engine-managed. Reading uses the stdlib ``tomllib`` (Python 3.11+);
writing uses a tiny serializer scoped to the ``[[source]]`` array-of-tables
schema so we don't take a TOML-writer dependency. Unknown keys on a source are
preserved on round-trip.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["Source", "Registry", "load_registry"]

VALID_KINDS = ("rss", "index", "single")

_HEADER = (
    "# reader-engine source registry (managed by the `reader` CLI).\n"
    "# `id` must be unique and stable. See examples/sources.toml.\n"
)

# Order used when serializing a source table, so files stay readable/diffable.
_KEY_ORDER = (
    "id",
    "kind",
    "url",
    "title",
    "tags",
    "link_selector_hint",
    "captured",
    "enabled",
)


@dataclass
class Source:
    """One entry in ``sources.toml``.

    ``extra`` carries any keys we don't model explicitly so they survive a
    load/save round-trip.
    """

    id: str
    kind: str
    url: str
    title: str | None = None
    tags: list[str] = field(default_factory=list)
    enabled: bool = True
    link_selector_hint: str | None = None
    captured: bool | None = None
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Source":
        known = {
            "id",
            "kind",
            "url",
            "title",
            "tags",
            "enabled",
            "link_selector_hint",
            "captured",
        }
        extra = {k: v for k, v in d.items() if k not in known}
        return cls(
            id=d["id"],
            kind=d["kind"],
            url=d["url"],
            title=d.get("title"),
            tags=list(d.get("tags", [])),
            enabled=bool(d.get("enabled", True)),
            link_selector_hint=d.get("link_selector_hint"),
            captured=d.get("captured"),
            extra=extra,
        )

    def to_dict(self) -> dict:
        d: dict = {"id": self.id, "kind": self.kind, "url": self.url}
        if self.title is not None:
            d["title"] = self.title
        if self.tags:
            d["tags"] = list(self.tags)
        if self.link_selector_hint is not None:
            d["link_selector_hint"] = self.link_selector_hint
        if self.captured is not None:
            d["captured"] = self.captured
        d["enabled"] = self.enabled
        d.update(self.extra)
        return d


class Registry:
    """A mutable, ordered collection of :class:`Source` backed by a TOML file."""

    def __init__(self, path: Path, sources: list[Source]):
        self.path = Path(path)
        self.sources = sources

    def __iter__(self):
        return iter(self.sources)

    def __len__(self):
        return len(self.sources)

    def get(self, source_id: str) -> Source | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def has(self, source_id: str) -> bool:
        return self.get(source_id) is not None

    def unique_id(self, base: str) -> str:
        """Return ``base`` or ``base-2``/``base-3``/… if it collides."""
        if not self.has(base):
            return base
        n = 2
        while self.has(f"{base}-{n}"):
            n += 1
        return f"{base}-{n}"

    def add(self, source: Source) -> Source:
        if self.has(source.id):
            raise ValueError(f"source id already exists: {source.id!r}")
        self.sources.append(source)
        return source

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(_dump(self.sources), encoding="utf-8")


def load_registry(path: str | Path) -> Registry:
    """Load ``sources.toml`` into a :class:`Registry` (empty if absent)."""
    path = Path(path)
    if not path.exists():
        return Registry(path, [])
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    raw = data.get("source", [])
    sources = [Source.from_dict(s) for s in raw]
    seen: set[str] = set()
    for s in sources:
        if s.id in seen:
            raise ValueError(f"duplicate source id in {path}: {s.id!r}")
        seen.add(s.id)
        if s.kind not in VALID_KINDS:
            raise ValueError(f"source {s.id!r} has unknown kind {s.kind!r}")
    return Registry(path, sources)


# --- minimal TOML serialization (scoped to our schema) --------------------


def _dump(sources: list[Source]) -> str:
    out = [_HEADER]
    for s in sources:
        out.append("[[source]]\n")
        out.append(_dump_table(s.to_dict()))
        out.append("\n")
    return "".join(out)


def _dump_table(d: dict) -> str:
    ordered = sorted(d.items(), key=lambda kv: (_KEY_ORDER.index(kv[0]) if kv[0] in _KEY_ORDER else len(_KEY_ORDER), kv[0]))
    return "".join(f"{k} = {_fmt(v)}\n" for k, v in ordered)


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return _fmt_str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_fmt(x) for x in v) + "]"
    raise TypeError(f"cannot serialize TOML value of type {type(v).__name__}")


def _fmt_str(s: str) -> str:
    escaped = (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'
