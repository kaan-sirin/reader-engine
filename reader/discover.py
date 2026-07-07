"""Discovery heuristics: find a feed for ``add-feed`` and pull candidate post
links out of an ``index`` page.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import feedparser
from bs4 import BeautifulSoup
from readability import Document

from .fetch import FetchError, Fetcher

__all__ = ["DiscoveredFeed", "discover_feed", "extract_index_links", "page_title"]

FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+json")
COMMON_FEED_PATHS = ("/feed", "/feed/", "/atom.xml", "/rss.xml", "/feed.xml", "/index.xml", "/rss")

# Link targets that are never articles.
_NONPOST_PREFIXES = ("mailto:", "tel:", "javascript:", "#")
_NONPOST_EXT = (
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".pdf", ".zip",
    ".css", ".js", ".xml", ".rss", ".atom", ".mp3", ".mp4", ".ico",
)


@dataclass
class DiscoveredFeed:
    url: str
    title: str | None


def page_title(html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    h1 = soup.find("h1")
    if h1:
        return h1.get_text(strip=True) or None
    return None


def _looks_like_feed(content: bytes) -> tuple[bool, str | None]:
    parsed = feedparser.parse(content)
    version = parsed.get("version") or ""
    has_entries = bool(parsed.get("entries"))
    if version and has_entries:
        title = (parsed.feed.get("title") if parsed.get("feed") else None) or None
        return True, title
    return False, None


def discover_feed(fetcher: Fetcher, url: str) -> DiscoveredFeed:
    """Discover an RSS/Atom feed from a site URL.

    Tries, in order: the URL itself (in case it already *is* a feed), a
    ``<link rel="alternate">`` in the page ``<head>``, then common feed paths.
    """
    result = fetcher.get(url)

    # The URL might already be a feed.
    is_feed, title = _looks_like_feed(result.content)
    if is_feed:
        return DiscoveredFeed(url=result.url, title=title)

    html = result.text
    soup = BeautifulSoup(html, "html.parser")

    # <link rel="alternate" type="application/rss+xml" href="...">
    for link in soup.find_all("link", rel=True):
        rels = link.get("rel") or []
        rels = [r.lower() for r in (rels if isinstance(rels, list) else [rels])]
        if "alternate" not in rels:
            continue
        if (link.get("type") or "").lower() in FEED_TYPES and link.get("href"):
            feed_url = fetcher.resolve(result.url, link["href"])
            feed_title = link.get("title")
            if not feed_title:
                try:
                    _, feed_title = _looks_like_feed(fetcher.get(feed_url).content)
                except FetchError:
                    feed_title = None
            return DiscoveredFeed(url=feed_url, title=feed_title or page_title(html))

    # Common feed paths.
    parts = urlsplit(result.url)
    origin = f"{parts.scheme}://{parts.netloc}"
    for path in COMMON_FEED_PATHS:
        candidate = origin + path
        try:
            cand = fetcher.get(candidate)
        except FetchError:
            continue
        is_feed, feed_title = _looks_like_feed(cand.content)
        if is_feed:
            return DiscoveredFeed(url=cand.url, title=feed_title or page_title(html))

    raise FetchError(f"no feed found at or linked from {url}")


def extract_index_links(
    html: str, base_url: str, *, link_selector_hint: str | None = None
) -> list[str]:
    """Extract candidate post URLs from an index/archive page.

    Runs readability to isolate the main content region, then collects the links
    inside it. An optional CSS ``link_selector_hint`` (from sources.toml) is
    tried first; if it yields nothing we fall back to generic heuristics.
    """
    full_soup = BeautifulSoup(html, "html.parser")

    # Isolate the main content region so we skip site chrome (nav/footer/sidebar).
    try:
        main_html = Document(html, url=base_url).summary(html_partial=True)
    except Exception:
        main_html = html
    main_soup = BeautifulSoup(main_html, "html.parser")
    if not main_soup.find("a"):
        # Readability stripped the links (common on link-list archives); use the
        # full page instead.
        main_soup = full_soup

    anchors = []
    if link_selector_hint:
        # Honor the hint against the isolated region first, then the whole page
        # (readability may have reshaped the tags the selector targets).
        for soup in (main_soup, full_soup):
            try:
                anchors = soup.select(link_selector_hint)
            except Exception:
                anchors = []
            if anchors:
                break
    if not anchors:
        anchors = main_soup.find_all("a")

    base_netloc = urlsplit(base_url).netloc
    seen: set[str] = set()
    links: list[str] = []
    for a in anchors:
        href = (a.get("href") or "").strip()
        if not _is_candidate_href(href):
            continue
        absolute = _normalize(Fetcher.resolve(base_url, href))
        # Same-origin only (exact host match — not a prefix, so
        # example.com.evil.com is rejected); skip the index page itself.
        if urlsplit(absolute).netloc != base_netloc:
            continue
        if _normalize(absolute) == _normalize(base_url):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        links.append(absolute)
    return links


def _is_candidate_href(href: str) -> bool:
    if not href:
        return False
    low = href.lower()
    if low.startswith(_NONPOST_PREFIXES):
        return False
    path = urlsplit(low).path
    if any(path.endswith(ext) for ext in _NONPOST_EXT):
        return False
    return True


def _normalize(url: str) -> str:
    parts = urlsplit(url)
    # Drop the fragment; keep query (some archives paginate via query).
    return parts._replace(fragment="").geturl().rstrip("/")
