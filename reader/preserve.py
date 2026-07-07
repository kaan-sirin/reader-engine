"""The shared preserve pipeline: turn article HTML into a preserved-item folder.

Readability-cleans the HTML into ``source.html`` (main content only), downloads
inline images into ``assets/images/`` (recording failures instead of aborting),
computes the content metrics, and writes ``manifest.json`` EXACTLY per
CONTRACT.md (schema ``reader-engine/preserved-item@1``). Used by every source
kind — rss, index, and single.
"""

from __future__ import annotations

import json
import mimetypes
import posixpath
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from readability import Document

from . import SCHEMA
from .config import Source
from .fetch import FetchError, Fetcher
from .util import collapse_ws, excerpt, folder_stamp, iso_z, reading_time_min, slugify

__all__ = ["Post", "PreserveResult", "preserve"]

HTML_FILENAME = "source.html"
RAW_FILENAME = "source.raw.html"
IMAGE_DIR = "assets/images"


@dataclass
class Post:
    """A candidate post handed to the preserve pipeline."""

    title: str
    url: str
    author: str | None = None
    published: datetime | None = None
    guid: str | None = None

    def dedupe_key(self) -> str:
        """Stable dedupe id: the guid, falling back to the canonical URL."""
        return self.guid or self.url


@dataclass
class PreserveResult:
    folder_name: str
    path: Path | None  # None on a dry run (nothing written)
    manifest: dict
    written: bool
    images: int = 0
    image_errors: int = 0


def preserve(
    fetcher: Fetcher,
    out_dir: str | Path,
    source: Source,
    post: Post,
    article_html: str,
    *,
    raw_html: str | None = None,
    keep_raw: bool = True,
    captured_at: datetime | None = None,
    dry_run: bool = False,
) -> PreserveResult:
    from .util import utc_now

    captured_at = captured_at or utc_now()
    out_dir = Path(out_dir)

    cleaned_html, fallback_title = _readability_clean(article_html, post.url)
    title = post.title or fallback_title or "untitled"

    soup = BeautifulSoup(cleaned_html, "html.parser")
    _strip_chrome(soup)

    # Download inline images. On a dry run we neither fetch nor write; we still
    # enumerate the <img> tags so the reported image count is meaningful.
    image_records: list[dict] = []
    if dry_run:
        folder_name = f"{folder_stamp(captured_at)}-{source.id}-{slugify(title)}"
        folder = out_dir / folder_name
        for img in soup.find_all("img"):
            src = (img.get("src") or "").strip()
            if src and not src.startswith("data:"):
                image_records.append(
                    {
                        "src": fetcher.resolve(post.url, src),
                        "alt": img.get("alt"),
                        "local_path": None,
                        "bytes": None,
                        "error": None,
                    }
                )
    else:
        # Resolve a unique folder before writing anything into it: two posts
        # with the same title captured in the same second must not collide.
        base_name = f"{folder_stamp(captured_at)}-{source.id}-{slugify(title)}"
        folder_name = base_name
        folder = out_dir / folder_name
        n = 2
        while folder.exists():
            folder_name = f"{base_name}-{n}"
            folder = out_dir / folder_name
            n += 1
        image_records = _download_images(fetcher, soup, post.url, folder)

    final_html = str(soup)
    text = collapse_ws(soup.get_text(" "))
    text_chars = len(text)

    raw_html_path = RAW_FILENAME if (keep_raw and raw_html is not None) else None

    manifest = {
        "schema": SCHEMA,
        "kind": "reader_item",
        "captured_at": iso_z(captured_at),
        "source": {
            "id": source.id,
            "kind": source.kind,
            "title": source.title,
            "url": source.url,
        },
        "post": {
            "title": title,
            "url": post.url,
            "author": post.author,
            "published": iso_z(post.published),
            "guid": post.dedupe_key(),
        },
        "content": {
            "html_path": HTML_FILENAME,
            "raw_html_path": raw_html_path,
            "text_chars": text_chars,
            "reading_time_min": reading_time_min(text_chars),
            "excerpt": excerpt(text),
        },
        "images": image_records,
    }

    image_errors = sum(1 for r in image_records if r.get("error"))

    if dry_run:
        return PreserveResult(
            folder_name=folder_name,
            path=None,
            manifest=manifest,
            written=False,
            images=len(image_records),
            image_errors=image_errors,
        )

    folder.mkdir(parents=True, exist_ok=True)
    (folder / HTML_FILENAME).write_text(final_html, encoding="utf-8")
    if raw_html_path:
        (folder / RAW_FILENAME).write_text(raw_html, encoding="utf-8")
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    return PreserveResult(
        folder_name=folder_name,
        path=folder,
        manifest=manifest,
        written=True,
        images=len(image_records),
        image_errors=image_errors,
    )


# Structural chrome that readability occasionally leaves behind. We do NOT
# strip <header> because an article's own title header often lives there.
_CHROME_TAGS = ("nav", "footer", "aside", "script", "style", "form", "iframe", "noscript")


def _strip_chrome(soup: BeautifulSoup) -> None:
    for tag in soup.find_all(_CHROME_TAGS):
        tag.decompose()
    for tag in soup.find_all(attrs={"role": "navigation"}):
        tag.decompose()


def _readability_clean(html: str, url: str) -> tuple[str, str | None]:
    """Return (cleaned main-content HTML, best-guess title)."""
    try:
        doc = Document(html, url=url)
        content = doc.summary(html_partial=True)
        title = doc.short_title() or doc.title() or None
    except Exception:
        # Readability can choke on pathological markup; fall back to raw body.
        content = html
        title = None
    if not content or not collapse_ws(BeautifulSoup(content, "html.parser").get_text()):
        content = html
    return content, title


def _download_images(
    fetcher: Fetcher, soup: BeautifulSoup, base_url: str, folder: Path
) -> list[dict]:
    records: list[dict] = []
    used_names: set[str] = set()
    imgs = soup.find_all("img")
    if not imgs:
        return records

    image_dir = folder / IMAGE_DIR

    for img in imgs:
        raw_src = (img.get("src") or "").strip()
        if not raw_src or raw_src.startswith("data:"):
            continue
        abs_src = fetcher.resolve(base_url, raw_src)
        alt = img.get("alt")
        record = {"src": abs_src, "alt": alt, "local_path": None, "bytes": None, "error": None}
        try:
            result = fetcher.get(abs_src)
            content_type = result.headers.get("Content-Type", "")
            name = _image_filename(abs_src, content_type, used_names)
            used_names.add(name)
            image_dir.mkdir(parents=True, exist_ok=True)
            (image_dir / name).write_bytes(result.content)
            rel = f"{IMAGE_DIR}/{name}"
            img["src"] = rel  # rewrite to relative path in source.html
            record["local_path"] = rel
            record["bytes"] = len(result.content)
        except (FetchError, OSError) as exc:
            # Keep the original src in the HTML; record the failure per contract.
            record["error"] = str(exc)
        records.append(record)
    return records


def _image_filename(url: str, content_type: str, used: set[str]) -> str:
    path = urlsplit(url).path
    base = posixpath.basename(unquote(path)) or "image"
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    stem, ext = posixpath.splitext(base)
    stem = stem or "image"
    if not ext:
        guessed = mimetypes.guess_extension((content_type.split(";")[0] or "").strip())
        ext = guessed or ".img"
    name = f"{stem}{ext}"
    n = 2
    while name in used:
        name = f"{stem}-{n}{ext}"
        n += 1
    return name
