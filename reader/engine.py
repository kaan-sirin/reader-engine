"""Command orchestration: the logic behind each CLI verb.

The CLI in ``__main__`` is a thin wrapper over these functions; tests call them
directly (passing a rate-limit-disabled fetcher) so the network path is real but
fast.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import feedparser

from .config import Source, load_registry
from .discover import DiscoveredFeed, discover_feed, extract_index_links, page_title
from .fetch import FetchError, Fetcher
from .preserve import Post, PreserveResult, preserve
from .state import load_state, save_state
from .util import folder_stamp, slugify, utc_now

__all__ = [
    "add_feed",
    "add_index",
    "capture",
    "list_sources",
    "poll",
    "PollReport",
    "SourceReport",
    "ListRow",
]


# --- reporting dataclasses -------------------------------------------------


@dataclass
class SourceReport:
    source_id: str
    kind: str
    status: str = "ok"            # ok | not_modified | disabled | skipped | error
    new_items: list[str] = field(default_factory=list)
    error: str | None = None
    note: str | None = None


@dataclass
class PollReport:
    dry_run: bool
    sources: list[SourceReport] = field(default_factory=list)

    @property
    def total_new(self) -> int:
        return sum(len(s.new_items) for s in self.sources)


@dataclass
class ListRow:
    source: Source
    last_polled: str | None
    seen_count: int


# --- helpers ---------------------------------------------------------------


def _domain_slug(url: str) -> str:
    host = urlsplit(url).netloc.split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    return slugify(host) or "source"


def _struct_to_dt(st: time.struct_time | None) -> datetime | None:
    if not st:
        return None
    try:
        # feedparser's *_parsed values are UTC struct_times.  ``mktime``
        # interprets them as local time, which shifts a feed's timestamps on
        # hosts outside UTC.  Build an explicitly UTC datetime instead.
        return datetime(*st[:6], tzinfo=timezone.utc)
    except (OverflowError, ValueError):
        return None


def _entry_guid(entry) -> str | None:
    guid = entry.get("id") or entry.get("guid")
    if guid:
        return str(guid)
    return entry.get("link")


def _entry_content_html(entry) -> str | None:
    contents = entry.get("content")
    if contents:
        for c in contents:
            if c.get("value"):
                return c["value"]
    return entry.get("summary")


# --- add-feed / add-index / capture ----------------------------------------


def add_feed(sources_path: str | Path, url: str, fetcher: Fetcher) -> Source:
    reg = load_registry(sources_path)
    discovered: DiscoveredFeed = discover_feed(fetcher, url)
    title = discovered.title
    base = slugify(title) if title else _domain_slug(discovered.url)
    source = Source(
        id=reg.unique_id(base),
        kind="rss",
        url=discovered.url,
        title=title,
        enabled=True,
    )
    reg.add(source)
    reg.save()
    return source


def add_index(sources_path: str | Path, url: str, fetcher: Fetcher) -> Source:
    reg = load_registry(sources_path)
    title = None
    try:
        result = fetcher.get(url, check_robots=True)
        title = page_title(result.text)
        url = result.url
    except FetchError:
        pass  # register anyway; poll will surface the error later
    source = Source(
        id=reg.unique_id(_domain_slug(url)),
        kind="index",
        url=url,
        title=title,
        enabled=True,
    )
    reg.add(source)
    reg.save()
    return source


def capture(
    sources_path: str | Path,
    out_dir: str | Path,
    state_dir: str | Path,
    url: str,
    fetcher: Fetcher,
    *,
    dry_run: bool = False,
) -> tuple[Source, PreserveResult | None]:
    """Register a ``single`` source and preserve it immediately (read-later).

    Single sources are never polled, so ``capture`` does the one-shot fetch and
    flips ``captured=true`` on success.
    """
    reg = load_registry(sources_path)
    now = utc_now()
    result = fetcher.get(url)
    html = result.text
    title = page_title(html) or url
    source = Source(
        id=reg.unique_id(f"single-{folder_stamp(now)[:8]}-{slugify(title)}"),
        kind="single",
        url=result.url,
        title=title,
        captured=False,
        enabled=True,
    )
    post = Post(title=title, url=result.url, guid=result.url)
    preserved = preserve(
        fetcher, out_dir, source, post, html, raw_html=html,
        captured_at=now, dry_run=dry_run,
    )
    if not dry_run:
        source.captured = True
        reg.add(source)
        reg.save()
    return source, preserved


def list_sources(sources_path: str | Path, state_dir: str | Path) -> list[ListRow]:
    reg = load_registry(sources_path)
    rows = []
    for s in reg:
        st = load_state(state_dir, s.id)
        # Count in the keyspace the source's kind dedupes on, so an rss item
        # (which records both a guid and a url) isn't counted twice.
        seen = len(st.seen_guids) if s.kind == "rss" else len(st.seen_urls)
        rows.append(ListRow(source=s, last_polled=st.last_polled, seen_count=seen))
    return rows


# --- poll -------------------------------------------------------------------


def poll(
    sources_path: str | Path,
    out_dir: str | Path,
    state_dir: str | Path,
    *,
    source_id: str | None = None,
    dry_run: bool = False,
    fetcher: Fetcher | None = None,
) -> PollReport:
    reg = load_registry(sources_path)
    fetcher = fetcher or Fetcher()
    report = PollReport(dry_run=dry_run)

    for source in reg:
        if source_id and source.id != source_id:
            continue
        rep = SourceReport(source_id=source.id, kind=source.kind)

        if source.kind == "single":
            rep.status = "skipped"
            rep.note = "single sources are captured once, never polled"
            report.sources.append(rep)
            continue
        if not source.enabled:
            rep.status = "disabled"
            report.sources.append(rep)
            continue

        state = load_state(state_dir, source.id)
        try:
            if source.kind == "rss":
                _poll_rss(fetcher, out_dir, source, state, rep, dry_run)
            elif source.kind == "index":
                _poll_index(fetcher, out_dir, source, state, rep, dry_run)
            else:
                rep.status = "error"
                rep.error = f"unknown kind {source.kind!r}"
        except FetchError as exc:
            rep.status = "error"
            rep.error = str(exc)

        if not dry_run and rep.status not in ("error",):
            state.last_polled = folder_stamp(utc_now())
            save_state(state_dir, state)
        report.sources.append(rep)

    return report


def _poll_rss(fetcher, out_dir, source, state, rep, dry_run):
    result = fetcher.get(source.url, etag=state.etag, last_modified=state.last_modified)
    if result.not_modified:
        rep.status = "not_modified"
        return

    parsed = feedparser.parse(result.content)
    feed_title = parsed.feed.get("title") if parsed.get("feed") else None
    if feed_title and not source.title:
        source.title = feed_title  # cosmetic; not persisted here

    all_candidates_handled = True
    for entry in parsed.entries:
        link = entry.get("link")
        guid = _entry_guid(entry)
        if not guid:
            continue
        if guid in state.seen_guids:
            continue

        post = Post(
            title=entry.get("title") or (link or guid),
            url=link or guid,
            author=entry.get("author"),
            published=_struct_to_dt(entry.get("published_parsed") or entry.get("updated_parsed")),
            guid=guid,
        )

        try:
            article_html, raw_html = _article_html_for(fetcher, post.url, entry)
        except FetchError as exc:
            # One unreachable article must not abort the whole feed (which would
            # discard the cursor and re-emit already-written items next poll).
            # Leave the guid and feed validators unchanged so a later poll can
            # retry it even when the feed itself has not changed.
            all_candidates_handled = False
            rep.note = (rep.note or "") + f"skip {post.url}: {exc}; "
            continue
        pres = preserve(
            fetcher, out_dir, source, post, article_html,
            raw_html=raw_html, dry_run=dry_run,
        )
        rep.new_items.append(pres.folder_name)
        if not dry_run:
            state.seen_guids.add(guid)
            if post.url:
                state.seen_urls.add(post.url)

    # A conditional GET only protects us when every unseen entry was handled.
    # Otherwise keeping the prior validators forces a full feed response next
    # time, allowing the failed entry to be retried without duplicating the
    # already-seen entries.
    if not dry_run and all_candidates_handled:
        state.etag = result.etag or state.etag
        state.last_modified = result.last_modified or state.last_modified


def _poll_index(fetcher, out_dir, source, state, rep, dry_run):
    result = fetcher.get(
        source.url, etag=state.etag, last_modified=state.last_modified,
        check_robots=True,
    )
    if result.not_modified:
        rep.status = "not_modified"
        return
    if not dry_run:
        state.etag = result.etag or state.etag
        state.last_modified = result.last_modified or state.last_modified

    links = extract_index_links(
        result.text, result.url, link_selector_hint=source.link_selector_hint
    )
    new_links = [u for u in links if u not in state.seen_urls]

    for url in new_links:
        try:
            art = fetcher.get(url, check_robots=True)
        except FetchError as exc:
            # Record the failure but keep going; mark it seen so we don't retry
            # a permanently-dead link every poll.
            rep.note = (rep.note or "") + f"skip {url}: {exc}; "
            if not dry_run:
                state.seen_urls.add(url)
            continue
        # Two index links can redirect to the same article; skip if the
        # resolved URL was already preserved this run or a previous one.
        if art.url in state.seen_urls:
            if not dry_run:
                state.seen_urls.add(url)
            continue
        html = art.text
        post = Post(
            title=page_title(html) or url,
            url=art.url,
            guid=art.url,
        )
        pres = preserve(
            fetcher, out_dir, source, post, html, raw_html=html, dry_run=dry_run,
        )
        rep.new_items.append(pres.folder_name)
        if not dry_run:
            state.seen_urls.add(url)
            if art.url != url:
                state.seen_urls.add(art.url)


def _article_html_for(fetcher: Fetcher, url: str, entry) -> tuple[str, str | None]:
    """Fetch the article page; fall back to feed-provided content on failure."""
    try:
        art = fetcher.get(url)
        return art.text, art.text
    except FetchError:
        content = _entry_content_html(entry)
        if content:
            return f"<html><body>{content}</body></html>", None
        raise
