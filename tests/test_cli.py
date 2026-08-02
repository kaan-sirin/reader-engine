"""End-to-end tests for reader-engine against a local HTTP server.

A tiny ``ThreadingHTTPServer`` serves generated fixtures (an Atom feed, an index
page, article pages, and an image) so the real fetch → readability → preserve
path runs, just without touching the public internet. We assert the emitted
folders and ``manifest.json`` match CONTRACT.md, that dedupe holds across two
polls, and that ``--dry-run`` writes nothing.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reader import SCHEMA
from reader.__main__ import build_parser, main
from reader.config import load_registry
from reader.engine import _struct_to_dt, add_feed, capture, list_sources, poll
from reader.fetch import FetchError, Fetcher, FetchResult

# 1x1 transparent PNG.
PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000154a24f9f0000000049454e44ae426082"
)

PARA = (
    "This is a substantial paragraph of body text that exists so the "
    "readability extractor has enough real content to identify this element "
    "as the main article region rather than site navigation or boilerplate. "
)

ARTICLE_TMPL = """<!doctype html>
<html><head><title>{title}</title></head>
<body>
<nav id="site-nav"><a href="/">Home</a> <a href="/about.html">About</a></nav>
<script>window.__tracking = true;</script>
<article>
  <h1>{title}</h1>
  <p>{para}</p>
  <p>{para}</p>
  <p>{para}</p>
  <p>{para}</p>
  <p><img src="img1.png" alt="a diagram"></p>
  <p>{para}</p>
  <p>{para}</p>
</article>
<footer>© Test site footer, all rights reserved.</footer>
</body></html>
"""

FEED_TMPL = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Test Weblog</title>
  <link href="{base}/"/>
  <id>{base}/</id>
  <entry>
    <title>First Post</title>
    <link href="{base}/article1.html"/>
    <id>tag:test,2026:/first-post</id>
    <author><name>Ada Lovelace</name></author>
    <published>2026-07-06T20:00:00Z</published>
    <summary>Summary of the first post.</summary>
  </entry>
  <entry>
    <title>Second Post</title>
    <link href="{base}/article2.html"/>
    <id>tag:test,2026:/second-post</id>
    <published>2026-07-05T10:00:00Z</published>
    <summary>Summary of the second post.</summary>
  </entry>
</feed>
"""

INDEX_TMPL = """<!doctype html>
<html><head><title>The Archive</title></head>
<body>
<nav><a href="/">Home</a> <a href="/about.html">About</a></nav>
<main class="post-list">
  <article><a href="/article3.html">Third Post</a></article>
  <article><a href="/article4.html">Fourth Post</a></article>
</main>
<footer><a href="/privacy.html">Privacy</a></footer>
</body></html>
"""

SITE_TMPL = """<!doctype html>
<html><head>
<title>A Blog With A Feed</title>
<link rel="alternate" type="application/atom+xml" href="/feed.xml" title="A Blog With A Feed">
</head><body><h1>Welcome</h1></body></html>
"""


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass


@pytest.fixture
def site(tmp_path):
    """Serve a generated fixture site over HTTP; yield (base_url, docroot)."""
    docroot = tmp_path / "site"
    docroot.mkdir()
    handler = partial(_QuietHandler, directory=str(docroot))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"

    (docroot / "feed.xml").write_text(FEED_TMPL.format(base=base), encoding="utf-8")
    (docroot / "index.html").write_text(INDEX_TMPL, encoding="utf-8")
    (docroot / "site.html").write_text(SITE_TMPL, encoding="utf-8")
    for i, title in enumerate(
        ["First Post", "Second Post", "Third Post", "Fourth Post"], start=1
    ):
        (docroot / f"article{i}.html").write_text(
            ARTICLE_TMPL.format(title=title, para=PARA), encoding="utf-8"
        )
    (docroot / "img1.png").write_bytes(PNG_BYTES)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield base, docroot
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def fetcher():
    # No rate limiting / robots delay so the suite is fast; the polite path is
    # still exercised (headers, robots.txt lookups return allow-all on 404).
    return Fetcher(min_interval=0.0)


def _paths(tmp_path):
    return (
        str(tmp_path / "sources.toml"),
        str(tmp_path / "out"),
        str(tmp_path / "state"),
    )


def _write_sources(tmp_path, base):
    src = tmp_path / "sources.toml"
    src.write_text(
        "[[source]]\n"
        'id = "test-blog"\n'
        'kind = "rss"\n'
        f'url = "{base}/feed.xml"\n'
        'title = "Test Weblog"\n'
        "enabled = true\n\n"
        "[[source]]\n"
        'id = "test-index"\n'
        'kind = "index"\n'
        f'url = "{base}/index.html"\n'
        'title = "The Archive"\n'
        'link_selector_hint = "article a"\n'
        "enabled = true\n",
        encoding="utf-8",
    )
    return str(src)


# --- argument-surface smoke tests (kept from the skeleton) -----------------


def test_version_flag():
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--version"])
    assert exc.value.code == 0


def test_subcommands_registered():
    parser = build_parser()
    for cmd in ("add-feed", "add-index", "capture", "list", "poll"):
        argv = [cmd] if cmd in ("list", "poll") else [cmd, "u"]
        args = parser.parse_args(argv)
        assert hasattr(args, "func")


def test_path_defaults_read_host_environment(monkeypatch, tmp_path):
    config = tmp_path / "vault-sources.toml"
    store = tmp_path / "vault-store"
    state = tmp_path / "vault-state"
    monkeypatch.setenv("READER_CONFIG", str(config))
    monkeypatch.setenv("READER_STORE", str(store))
    monkeypatch.setenv("READER_STATE", str(state))

    args = build_parser().parse_args(["list"])

    assert args.sources == str(config)
    assert args.out == str(store)
    assert args.state == str(state)


def test_explicit_paths_override_host_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("READER_CONFIG", "env-sources.toml")
    monkeypatch.setenv("READER_STORE", "env-store")
    monkeypatch.setenv("READER_STATE", "env-state")
    sources, out, state = _paths(tmp_path)

    args = build_parser().parse_args(
        ["--sources", sources, "--out", out, "--state", state, "list"]
    )

    assert args.sources == sources
    assert args.out == out
    assert args.state == state


def test_module_invocation():
    proc = subprocess.run(
        [sys.executable, "-m", "reader", "--help"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "add-feed" in proc.stdout


def test_list_on_missing_registry_is_clean(tmp_path):
    sources, out, state = _paths(tmp_path)
    assert main(["--sources", sources, "--state", state, "list"]) == 0


# --- contract / behaviour tests --------------------------------------------


CONTRACT_KEYS = {
    "schema", "kind", "captured_at", "source", "post", "content", "images",
}
SOURCE_KEYS = {"id", "kind", "title", "url"}
POST_KEYS = {"title", "url", "author", "published", "guid"}
CONTENT_KEYS = {
    "html_path", "raw_html_path", "text_chars", "reading_time_min", "excerpt",
}
IMAGE_KEYS = {"src", "alt", "local_path", "bytes", "error"}


def _assert_manifest_shape(manifest):
    assert set(manifest) == CONTRACT_KEYS
    assert manifest["schema"] == SCHEMA
    assert manifest["kind"] == "reader_item"
    assert manifest["captured_at"].endswith("Z")
    assert set(manifest["source"]) == SOURCE_KEYS
    assert set(manifest["post"]) == POST_KEYS
    assert set(manifest["content"]) == CONTENT_KEYS
    for img in manifest["images"]:
        assert set(img) == IMAGE_KEYS


def test_poll_rss_emits_contract_items(tmp_path, site, fetcher):
    base, _ = site
    sources = _write_sources(tmp_path, base)
    out = tmp_path / "out"
    state = tmp_path / "state"

    report = poll(sources, out, state, source_id="test-blog", fetcher=fetcher)
    assert report.total_new == 2

    folders = sorted(p for p in out.iterdir() if p.is_dir())
    assert len(folders) == 2
    for folder in folders:
        # Folder name shape: <YYYYMMDDTHHMMSSZ>-<source-id>-<slug>
        name = folder.name
        assert "-test-blog-" in name
        assert name[:16].endswith("Z")
        assert (folder / "manifest.json").exists()
        assert (folder / "source.html").exists()
        assert (folder / "source.raw.html").exists()

        manifest = json.loads((folder / "manifest.json").read_text())
        _assert_manifest_shape(manifest)
        assert manifest["source"]["id"] == "test-blog"
        assert manifest["source"]["kind"] == "rss"
        assert manifest["content"]["text_chars"] > 0
        assert manifest["content"]["reading_time_min"] >= 1

        # The inline image was downloaded and rewritten to a relative path.
        assert manifest["images"], "expected at least one image record"
        img = manifest["images"][0]
        assert img["error"] is None
        assert img["local_path"] == "assets/images/img1.png"
        assert img["bytes"] == len(PNG_BYTES)
        assert (folder / img["local_path"]).exists()
        html = (folder / "source.html").read_text()
        assert "assets/images/img1.png" in html
        # Readability stripped site chrome and scripts.
        assert "site-nav" not in html
        assert "__tracking" not in html

    # The first post carries author + published straight from the feed.
    first = next(
        json.loads((f / "manifest.json").read_text())
        for f in folders
        if "first-post" in json.loads((f / "manifest.json").read_text())["post"]["guid"]
    )
    assert first["post"]["author"] == "Ada Lovelace"
    assert first["post"]["published"] == "2026-07-06T20:00:00Z"
    assert first["post"]["guid"] == "tag:test,2026:/first-post"


def test_poll_is_idempotent_across_two_polls(tmp_path, site, fetcher):
    base, _ = site
    sources = _write_sources(tmp_path, base)
    out = tmp_path / "out"
    state = tmp_path / "state"

    first = poll(sources, out, state, source_id="test-blog", fetcher=fetcher)
    assert first.total_new == 2
    count_after_first = len(list(out.iterdir()))

    second = poll(sources, out, state, source_id="test-blog", fetcher=fetcher)
    assert second.total_new == 0  # every guid already seen
    assert len(list(out.iterdir())) == count_after_first

    st = json.loads((state / "test-blog.json").read_text())
    assert len(st["seen_guids"]) == 2
    assert st["last_polled"] is not None


def test_index_scrape_and_diff(tmp_path, site, fetcher):
    base, _ = site
    sources = _write_sources(tmp_path, base)
    out = tmp_path / "out"
    state = tmp_path / "state"

    report = poll(sources, out, state, source_id="test-index", fetcher=fetcher)
    assert report.total_new == 2  # article3 + article4, not nav/footer links

    folders = [p for p in out.iterdir() if "-test-index-" in p.name]
    assert len(folders) == 2

    st = json.loads((state / "test-index.json").read_text())
    assert any("article3" in u for u in st["seen_urls"])
    assert any("article4" in u for u in st["seen_urls"])
    # Chrome links must not have been treated as posts.
    assert not any("about.html" in u for u in st["seen_urls"])
    assert not any("privacy.html" in u for u in st["seen_urls"])

    # Second poll finds nothing new (diff against seen_urls).
    again = poll(sources, out, state, source_id="test-index", fetcher=fetcher)
    assert again.total_new == 0


def test_dry_run_writes_nothing(tmp_path, site, fetcher):
    base, _ = site
    sources = _write_sources(tmp_path, base)
    out = tmp_path / "out"
    state = tmp_path / "state"

    report = poll(sources, out, state, dry_run=True, fetcher=fetcher)
    assert report.total_new == 4  # 2 rss + 2 index would be emitted

    assert not out.exists() or not any(out.iterdir())
    assert not state.exists() or not any(state.iterdir())

    # A real poll afterwards still emits everything (dry run left no state).
    real = poll(sources, out, state, fetcher=fetcher)
    assert real.total_new == 4


def test_capture_single(tmp_path, site, fetcher):
    base, _ = site
    sources, out, state = _paths(tmp_path)

    src, result = capture(sources, out, state, f"{base}/article1.html", fetcher)
    assert src.kind == "single"
    assert src.captured is True
    assert result.written
    assert result.path.exists()

    manifest = json.loads((result.path / "manifest.json").read_text())
    _assert_manifest_shape(manifest)
    assert manifest["source"]["kind"] == "single"

    # Registered and flipped to captured in sources.toml.
    reg = load_registry(sources)
    stored = reg.get(src.id)
    assert stored is not None and stored.captured is True

    # `single` sources are never polled.
    report = poll(sources, out, state, fetcher=fetcher)
    single_rep = next(r for r in report.sources if r.source_id == src.id)
    assert single_rep.status == "skipped"
    assert single_rep.new_items == []


def test_add_feed_autodiscovery(tmp_path, site, fetcher):
    base, _ = site
    sources = str(tmp_path / "sources.toml")

    src = add_feed(sources, f"{base}/site.html", fetcher)
    assert src.kind == "rss"
    assert src.url == f"{base}/feed.xml"

    reg = load_registry(sources)
    assert reg.get(src.id) is not None

    # The discovered feed actually polls into contract items.
    out = tmp_path / "out"
    state = tmp_path / "state"
    report = poll(sources, out, state, source_id=src.id, fetcher=fetcher)
    assert report.total_new == 2


FEED_WITH_DEAD_ENTRY = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Partial Feed</title>
  <link href="{base}/"/>
  <id>{base}/</id>
  <entry>
    <title>Good One</title><link href="{base}/article1.html"/>
    <id>tag:test,2026:/good-1</id>
  </entry>
  <entry>
    <title>Dead Link</title><link href="{base}/does-not-exist.html"/>
    <id>tag:test,2026:/dead</id>
  </entry>
  <entry>
    <title>Good Two</title><link href="{base}/article2.html"/>
    <id>tag:test,2026:/good-2</id>
  </entry>
</feed>
"""


def test_rss_partial_failure_preserves_cursor(tmp_path, site, fetcher):
    # A dead article link (404, no feed-provided content) must not abort the
    # whole feed and lose the cursor for the items already written.
    base, docroot = site
    (docroot / "feed_partial.xml").write_text(
        FEED_WITH_DEAD_ENTRY.format(base=base), encoding="utf-8"
    )
    sources = tmp_path / "sources.toml"
    sources.write_text(
        "[[source]]\n"
        'id = "partial"\n'
        'kind = "rss"\n'
        f'url = "{base}/feed_partial.xml"\n'
        "enabled = true\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    state = tmp_path / "state"

    first = poll(str(sources), out, state, fetcher=fetcher)
    assert first.total_new == 2  # both good entries, dead one skipped

    st = json.loads((state / "partial.json").read_text())
    assert st["seen_guids"] == ["tag:test,2026:/good-1", "tag:test,2026:/good-2"]

    # Second poll: good entries already seen -> no duplicates emitted.
    second = poll(str(sources), out, state, fetcher=fetcher)
    assert second.total_new == 0
    assert len([p for p in out.iterdir() if p.is_dir()]) == 2


def test_rss_parsed_timestamp_is_not_interpreted_as_local_time(monkeypatch):
    parsed_utc = time.strptime("2026-07-06T20:00:00Z", "%Y-%m-%dT%H:%M:%SZ")

    def local_time_conversion_must_not_be_used(_):
        raise AssertionError("feedparser timestamps must not use local-time mktime")

    monkeypatch.setattr("reader.engine.time.mktime", local_time_conversion_must_not_be_used)

    assert _struct_to_dt(parsed_utc) == datetime(2026, 7, 6, 20, 0, tzinfo=timezone.utc)


def test_rss_retries_failed_entry_before_committing_validators(tmp_path):
    feed_url = "https://feed.example/feed.xml"
    article_url = "https://feed.example/retry-me.html"
    etag = '"feed-v1"'
    feed = f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Retry feed</title>
  <entry>
    <title>Retry me</title><link href="{article_url}"/>
    <id>tag:test,2026:/retry-me</id>
  </entry>
</feed>
""".encode()
    article = (
        "<html><body><article><h1>Retry me</h1>"
        f"<p>{PARA}</p><p>{PARA}</p><p>{PARA}</p>"
        "</article></body></html>"
    ).encode()

    class ConditionalFeedFetcher:
        def __init__(self):
            self.article_is_available = False
            self.feed_etags: list[str | None] = []

        def get(self, url, *, etag=None, last_modified=None, check_robots=False):
            if url == feed_url:
                self.feed_etags.append(etag)
                if etag == '"feed-v1"':
                    return FetchResult(url=url, status_code=304, content=b"", headers={})
                return FetchResult(
                    url=url, status_code=200, content=feed, headers={"ETag": '"feed-v1"'},
                )
            if url == article_url:
                if not self.article_is_available:
                    raise FetchError("temporary article failure")
                return FetchResult(
                    url=url, status_code=200, content=article,
                    headers={"Content-Type": "text/html"},
                )
            raise AssertionError(f"unexpected URL: {url}")

    sources = tmp_path / "sources.toml"
    sources.write_text(
        "[[source]]\n"
        'id = "retry"\n'
        'kind = "rss"\n'
        f'url = "{feed_url}"\n'
        "enabled = true\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    state = tmp_path / "state"
    fetcher = ConditionalFeedFetcher()

    first = poll(str(sources), out, state, fetcher=fetcher)
    assert first.total_new == 0
    assert json.loads((state / "retry.json").read_text())["etag"] is None

    # The feed has not changed, but the first failure must leave validators
    # uncommitted so the article is retried instead of receiving a 304.
    fetcher.article_is_available = True
    second = poll(str(sources), out, state, fetcher=fetcher)
    assert second.total_new == 1
    assert fetcher.feed_etags == [None, None]
    assert json.loads((state / "retry.json").read_text())["etag"] == etag

    # Once every candidate is preserved, conditional revalidation resumes.
    third = poll(str(sources), out, state, fetcher=fetcher)
    assert third.sources[0].status == "not_modified"
    assert fetcher.feed_etags == [None, None, etag]


def test_folder_names_are_unique_on_collision(tmp_path, fetcher):
    # Two posts with the same title captured in the same second must land in
    # distinct folders (CONTRACT.md: folder names are unique).
    from datetime import datetime, timezone

    from reader.config import Source
    from reader.preserve import Post, preserve

    src = Source(id="dup", kind="single", url="https://x.example/", title="X")
    when = datetime(2026, 7, 6, 22, 15, 0, tzinfo=timezone.utc)
    html = "<html><body><article><h1>Same Title</h1><p>Body text here.</p></article></body></html>"
    out = tmp_path / "out"

    a = preserve(fetcher, out, src, Post("Same Title", "https://x.example/a", guid="a"), html, captured_at=when)
    b = preserve(fetcher, out, src, Post("Same Title", "https://x.example/b", guid="b"), html, captured_at=when)

    assert a.folder_name != b.folder_name
    assert a.path.exists() and b.path.exists()
    assert (a.path / "manifest.json").exists()
    assert (b.path / "manifest.json").exists()


def test_list_reports_state(tmp_path, site, fetcher):
    base, _ = site
    sources = _write_sources(tmp_path, base)
    out = tmp_path / "out"
    state = tmp_path / "state"
    poll(sources, out, state, source_id="test-blog", fetcher=fetcher)

    rows = list_sources(sources, state)
    blog = next(r for r in rows if r.source.id == "test-blog")
    assert blog.last_polled is not None
    assert blog.seen_count == 2
