# Caroler design notes

These notes cover how Caroler is put together and why. Sections marked **(planned)** describe intent rather than code. Where these notes and the code disagree, the code wins: fix whichever is wrong.

## Principles

- **asyncio to the core.** Caroler uses no threads, except for blocking calls it doesn't own. The SQLite store runs on one dedicated thread, and feedparser will run under `asyncio.to_thread` **(planned)**.
- **Data plus functions.** Records are frozen dataclasses, and stages are plain coroutine functions you pass in. Classes appear only where something owns state, such as `Frontier` and `SqliteStore`.
- **No Pydantic.** If plain dataclasses can't express something, stop and think about it rather than reaching for a validation framework.
- **Contracts at the boundaries.** `Request` normalizes its URL on construction and rejects anything that isn't absolute http(s). Links taken from a page are untrusted input, so bad ones are dropped rather than crashing the crawl. Type hints are kept light.
- **Every piece usable alone.** `extract_links`, `interpret_links`, `aiohttp_fetcher`, `Frontier` and `SqliteStore` all work outside a crawl.
- **Good HTTP citizen by default.** Caroler sends an honest User-Agent and applies a per-host delay. robots.txt, `Retry-After` and conditional GET come in later phases **(planned)**.

## Pipeline

```
seeds ─► Frontier ──► fetch ──► interpret ──► act
            ▲                       │
            └──── in-scope links ◄──┘
```

- **Records** (`caroler.model`):
  - `Request` holds the normalized URL, method, headers, priority, depth, parent id and `meta`. Its `id` is a fingerprint of the method and URL.
  - `Response` holds the status, headers with lowercase names, the body bytes and `final_url`.
  - `Result` holds `items` and `links`.
  - `Outcome` is `done`, `gone` or `failed`. Every request ends with exactly one.
- **Stages** (`caroler.crawl`): each stage is a pool of `concurrency` workers joined by bounded `asyncio.Queue`s, so a slow stage applies backpressure upstream.
  - A request counts as *in flight* from the moment the frontier releases it until its outcome is recorded, at whichever stage it ends.
  - The crawl ends when nothing is pending and nothing is in flight.
  - An exception in any stage gives that request the outcome `failed`, gets logged, and the crawl carries on.
- **Default stages:**
  - fetch: aiohttp with a 30-second total timeout and a 10 MiB body cap.
  - interpret: `interpret_links`, which takes `<a>` and `<area>` hrefs from HTML pages, honours `<base>`, and resolves against `final_url`.
  - act: none.
  - scope: the seeds' hosts.

## Frontier and politeness

`caroler.frontier.Frontier` is pure logic. Callers pass in `now`, so tests drive time directly.

- **Dedup** is by request id. Ids restored from the store count as seen.
- **Politeness** sets `delay`, the seconds between the *starts* of consecutive requests to one host, and `concurrency`, the number of requests to one host in flight at once.
- **Interleaving.** Of the hosts that are free to go, the one that has waited longest goes first. Hosts therefore rotate naturally, and a host with a short cycle can't starve the others.
- Within a host, higher `priority` goes first. Ties are first in, first out.
- `next_ready(now)` returns either a request, or how long to wait. It returns no wait time when only a completion can free a host. The crawl loop sleeps until that deadline or until it is woken by a new link or a completion.
- Selection scans every host, so it is O(hosts) per release. That is fine for thousands of hosts; switch to a heap if profiling says otherwise.

## Persistence and resume

`caroler.store.SqliteStore` writes one row per request ever queued. `outcome` stays NULL until the request finishes.

- Crawls are **resumable by default**. The state lives at `.caroler/frontier.sqlite3`; pass `state=None` for an in-memory crawl.
- **On reopen**, every stored id counts as seen. Rows without an outcome go back into the pending queue, and that includes requests that were in flight when the process died. Delivery is therefore at least once.
- **Write order is what makes resume safe:**
  1. A page's links are persisted before the page's own outcome. A crash between the two re-fetches the page instead of losing its links.
  2. An outcome is persisted before the frontier frees the slot, so a crawl can't be judged finished while an outcome is still unsaved.
- Rerunning a finished crawl against the same state does nothing. Re-crawling with revalidation is part of the HTTP caching work **(planned)**.
- The state file is per crawl. Two unrelated crawls sharing a file would see each other's requests as already done.

## URLs

`caroler.url` uses only the stdlib. Crawling doesn't need full IRI handling. (aiohttp brings in yarl; Caroler's own code doesn't use it.) `normalize` does the following:

- lowercases the scheme and host
- IDNA-encodes the host
- drops the default port and the fragment
- writes an empty path as `/`
- percent-encodes non-ASCII characters in the path and query, keeping existing escapes

It doesn't yet strip tracking parameters, sort the query string or use the public-suffix list **(planned, as needed)**.

## Decisions

| Decision | Why |
|---|---|
| Build Caroler's own framework, and port selected Crawlee pieces with attribution rather than forking | Crawlee's core models are Pydantic throughout (31 modules), and its crawlers are a class hierarchy with one subclass per parser and fetcher pairing. |
| aiohttp, not httpx or httpx2 | Pydantic forked httpx as `httpx2`, and Crawlee moved to the fork. aiohttp is mature, and it takes the proxy per request, which suits a proxy pool. |
| Python 3.14+ | Matches Anya. The 3.14 stdlib `urllib.robotparser` handles wildcards and longest-match, so Caroler needs no extra robots.txt library. |
| selectolax (lexbor) for HTML | Fast, and it detects the charset. Never BeautifulSoup or Parsel. |
| stdlib SQLite on one dedicated thread | Gives resume without adding a dependency, and keeps blocking I/O off the event loop. |

## Planned

- **HTTP caching.** RFC 9111 caching, driving hishel 2.x's state machine (which isn't tied to any HTTP library) from the fetch step. hishel has no aiohttp integration, and an aiohttp middleware can't easily build a response from cached bytes. When a revalidation returns `304`, the outcome is `unchanged`. aiohttp-client-cache was considered and rejected: it is expiry-based, and Cache-Control revalidation isn't implemented.
- **Politeness and robots.txt:** the stdlib parser for robots.txt and `Crawl-delay`, plus `Retry-After`, exponential backoff and retries via tenacity.
- **Declarative dispatch:** `Rule` objects that pair a matcher on the URL, the response or the content with a handler. Plugins are data, loaded from the `caroler.plugins` entry points.
- **Shortcut plugins:** JSON-LD, feed autodiscovery (feedparser), sitemaps and the WordPress REST API.
  - **Sitemaps:** port Crawlee's parser, which is Apache-2.0. Anything only ultimate-sitemap-parser covers gets a clean-room implementation from the specs, because USP is GPL-3.0.
- **Dynamic pages:** a Playwright-API browser fetcher (patchright), with a CDP endpoint mode for Lightpanda and Obscura, plus escalation when a page is blocked or needs JavaScript. impit for browser-like TLS fingerprints.
- **Proxies and sessions:** tiered proxy escalation.
- **Observability:** an event stream, run statistics and optional OpenTelemetry spans. Every stage already binds `request_id`, `url` and `stage` in the structlog context.
- **LLM plugins:** WordLoom prompts and an injected `inference` callable. LLM output is untrusted input.
- **Main content:** `clean_html` and `html2markdown` from Amara.
