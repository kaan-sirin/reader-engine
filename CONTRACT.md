# Preserved-item contract (v1)

This is the **public API** of `reader-engine`. The engine's only guarantee is
that every new post becomes a folder shaped like this. Downstream consumers
depend on *this document*, not on the engine's code. No plugin framework, no
callbacks — read the folder.

## Folder layout

For each new post the engine writes one folder into the configured output
directory. The folder name is `<UTC-timestamp>-<source-id>-<post-slug>`, where
the timestamp is `YYYYMMDDTHHMMSSZ` (sortable, reverse-chron friendly):

```
20260706T221500Z-simon-willison-some-post/
  manifest.json          # required — the contract
  source.html            # required — cleaned readability HTML (main content only)
  source.raw.html        # optional — original untouched HTML, when kept
  assets/images/         # optional — preserved inline images referenced by source.html
```

- Folder names are stable and unique. A consumer MAY use the folder name as an
  idempotency key: if a folder with that name already exists downstream, skip it.
- `source.html` is sanitised main content (scripts/nav/ads stripped). Inline
  `<img>` tags that were successfully downloaded point at `assets/images/...`
  (relative paths); ones that failed keep their original `src` and are recorded
  in `manifest.images` with an `error`.

## `manifest.json`

```jsonc
{
  "schema": "reader-engine/preserved-item@1",
  "kind": "reader_item",
  "captured_at": "2026-07-06T22:15:00Z",   // UTC, when the engine preserved it

  "source": {
    "id": "simon-willison",                 // matches sources.toml id
    "kind": "rss",                          // rss | index | single
    "title": "Simon Willison's Weblog",     // human feed/source title
    "url": "https://simonwillison.net/atom/everything/"
  },

  "post": {
    "title": "Some Post Title",
    "url": "https://simonwillison.net/2026/Jul/6/some-post/",  // canonical post URL
    "author": "Simon Willison",             // may be null
    "published": "2026-07-06T20:00:00Z",    // ISO8601 or null if unknown
    "guid": "tag:simonwillison.net,2026:/some-post"  // stable id; falls back to post.url
  },

  "content": {
    "html_path": "source.html",             // relative path within the folder
    "raw_html_path": "source.raw.html",     // relative path or null
    "text_chars": 8421,                     // plain-text length of main content
    "reading_time_min": 6,                  // ceil(text_chars / ~1000), min 1
    "excerpt": "First ~300 chars of plain text, for list/river views..."
  },

  "images": [
    {
      "src": "https://simonwillison.net/img/x.png",  // original URL
      "alt": "…",
      "local_path": "assets/images/x.png",           // relative path, or null if not downloaded
      "bytes": 20481,                                 // or null
      "error": null                                   // string if download failed, else null
    }
  ]
}
```

### Field rules

- `schema` — version tag. Bump the `@N` suffix on any breaking change; consumers
  MAY reject unknown majors.
- `kind` — always `"reader_item"` in v1.
- All timestamps are UTC ISO8601 (`...Z`).
- `post.guid` is the dedupe key. RSS uses `<guid>`/`<id>`; index/single fall back
  to `post.url`. It is stable across re-polls, so a consumer can also dedupe on it.
- Every relative path is relative to the item folder root.
- Unknown/absent optional values are `null` (not omitted), so consumers can rely
  on the keys existing.

## What the engine does NOT put here

- No read/unread/promoted/dismissed status. That is *consumer* state — the engine
  is stateless about how you triage items. (The reference vault consumer adds its
  own `reader` block to a copy of the manifest; that block is not part of this
  contract.)
- No notifications, no indexing, no rendering. Pure files.

## Poller state (engine-internal, not part of the contract)

The engine keeps per-source cursors under its own state dir
(`state/<source-id>.json`: `last_polled`, `seen_urls`, `seen_guids`, `etag`,
`last_modified`). Consumers SHOULD NOT read these; they exist only so `poll` is
idempotent and polite (ETag / If-Modified-Since).
