# reader-engine

A small, generic **feed reader engine**: follow public RSS/Atom feeds, feedless
blog *index/archive* pages (scrape + diff), and one-off *read-later* URLs — and
turn each new post into a **preserved item on disk** that any downstream tool can
consume.

The engine has exactly one job:

> Given a list of sources, produce well-formed **preserved-item folders** plus a
> `manifest.json` for each new post.

That's it. It never notifies you, never renders a UI, and never assumes anything
about what reads its output. The **[preserved-item contract](CONTRACT.md)** is
the entire public API — read that folder and you've integrated.

## Why a filesystem contract instead of a plugin framework

Most feed readers couple fetching to storage to UI. `reader-engine` deliberately
stops at "well-formed items on disk." A consumer plugs in by *reading the output
folder*, not by registering a callback. That keeps the engine tiny and lets very
different downstreams — a personal knowledge base, an Obsidian vault, a static
site generator, a `cron | jq` one-liner — all use it without the engine knowing
they exist.

(This engine was extracted from the reader layer of a personal knowledge vault;
the vault consumes the output folder via a thin adapter and adds search, an AI
Q&A layer, and promotion into a wiki. None of that lives here.)

## Source kinds

| `kind`   | Behaviour |
|----------|-----------|
| `rss`    | Parse RSS/Atom; each entry is a candidate post. Dedupe on guid/id. |
| `index`  | Fetch an archive/index page, extract post links, diff against last-seen; new links get fetched as full articles. |
| `single` | Capture one URL once, then mark done. Never polled. ("read later") |

## CLI

```bash
reader add-feed  <url>              # auto-discover a feed from a site URL
reader add-index <url>              # register an archive page to watch (scrape + diff)
reader capture   <url>              # single-URL read-later; captured once
reader list                         # show sources + poller state
reader poll [--source <id>] [--dry-run]   # poll all/one source, emit new items
```

## Output

Each new post is written as a folder under the configured output directory:

```
<out>/20260706T221500Z-simon-willison-some-post/
  manifest.json         # the contract — see CONTRACT.md
  source.html           # cleaned, readability-extracted main content
  source.raw.html       # optional: original untouched HTML
  assets/images/        # preserved inline images
```

## Status

Early development. See `CONTRACT.md` for the stable interface and the vault spec
for the design rationale. MIT licensed.
