"""Per-source poller cursors under ``state/<source-id>.json``.

Engine-internal only — NOT part of the preserved-item contract. Existence of
this state is what makes ``poll`` idempotent (dedupe) and polite (ETag /
If-Modified-Since).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["SourceState", "load_state", "save_state"]


@dataclass
class SourceState:
    source_id: str
    last_polled: str | None = None
    seen_urls: set[str] = field(default_factory=set)
    seen_guids: set[str] = field(default_factory=set)
    etag: str | None = None
    last_modified: str | None = None

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "last_polled": self.last_polled,
            # Sorted for stable, diff-friendly files.
            "seen_urls": sorted(self.seen_urls),
            "seen_guids": sorted(self.seen_guids),
            "etag": self.etag,
            "last_modified": self.last_modified,
        }


def _state_path(state_dir: str | Path, source_id: str) -> Path:
    return Path(state_dir) / f"{source_id}.json"


def load_state(state_dir: str | Path, source_id: str) -> SourceState:
    path = _state_path(state_dir, source_id)
    if not path.exists():
        return SourceState(source_id=source_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    return SourceState(
        source_id=data.get("source_id", source_id),
        last_polled=data.get("last_polled"),
        seen_urls=set(data.get("seen_urls", [])),
        seen_guids=set(data.get("seen_guids", [])),
        etag=data.get("etag"),
        last_modified=data.get("last_modified"),
    )


def save_state(state_dir: str | Path, state: SourceState) -> None:
    path = _state_path(state_dir, state.source_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state.to_dict(), indent=2) + "\n", encoding="utf-8")
