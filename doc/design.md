# Caroler design notes

These notes cover how Caroler is put together and why. Sections marked **(planned)** describe intent rather than code. Where these notes and the code disagree, the code wins: fix whichever is wrong.

## Principles

- **asyncio to the core.** Caroler uses no threads, except for blocking calls it doesn't own. The SQLite store runs on one dedicated thread, and feedparser will run under `asyncio.to_thread` **(planned)**.
- **Data plus functions.** Records are frozen dataclasses, and stages are plain coroutine functions you pass in. Classes appear only where something owns state, such as `Frontier` and `SqliteStore`.
- **No Pydantic.** If plain dataclasses can't express something, stop and think about it rather than reaching for a validation framework.
- **Contracts at the boundaries.** `Request` normalizes its URL on construction and rejects anything that isn't absolute http(s). Links and `Location` headers taken from a page are untrusted input, so bad ones are dropped rather than crashing the crawl. Config values are checked when they load. Type hints are kept light.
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
  - `Outcome` is `done`, `redirected`, `gone` or `failed`. Every finished request has exactly one.
  - `limit` is reported only in `crawl()`'s return value and is never stored (see Limits).
- **Stages** (`caroler.crawl`): each stage is a pool of `concurrency` workers joined by bounded `asyncio.Queue`s, so a slow stage applies backpressure upstream.
  - A request counts as *in flight* from the moment the frontier releases it until its outcome is recorded, at whichever stage it ends.
  - The crawl ends when nothing is pending and nothing is in flight.
  - An exception in any stage gives that request the outcome `failed`, gets logged, and the crawl carries on.
- **Default stages:**
  - fetch: aiohttp, with the timeout, body cap and User-Agent taken from `[http]`. It doesn't follow redirects (see Redirects).
  - interpret: `interpret_links`, which takes `<a>` and `<area>` hrefs from HTML pages, honours `<base>`, and resolves against `final_url`.
  - act: none.
  - scope: the seeds' hosts, with a leading `www.` ignored.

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

- Crawls are **resumable by default**. The state lives at `[crawl] state`, which defaults to `.caroler/frontier.sqlite3`. Set it to `""` (or `None` in code) for an in-memory crawl.
- **On reopen**, every stored id counts as seen. Rows without an outcome go back into the pending queue, and that includes requests that were in flight when the process died. Delivery is therefore at least once.
- **Write order is what makes resume safe:**
  1. A page's links are persisted before the page's own outcome. A crash between the two re-fetches the page instead of losing its links.
  2. An outcome is persisted before the frontier frees the slot, so a crawl can't be judged finished while an outcome is still unsaved.
- Rerunning a finished crawl against the same state does nothing. Re-crawling with revalidation is part of the HTTP caching work **(planned)**.
- The state file is per crawl. Two unrelated crawls sharing a file would see each other's requests as already done. Set `[crawl] state` per crawl, or to `""` for in-memory.

## Configuration

`caroler.config` defines one frozen dataclass for each TOML table: `[crawl]` is `CrawlSettings`, `[politeness]` is `Politeness`, and `[http]` is `HttpSettings`. They are grouped in `Config`, and `crawl(config=...)` takes one.

- Defaults live in the code. `config.example.toml` lists every key with its default, and a test keeps the two in step.
- `load_config(path)` raises `ValueError` on an unknown table or key, or a value out of range, so a typo can't quietly fall back to a default.
- Loading is explicit. The library never looks for a `config.toml` on its own.

## Limits

- **`max_requests`** caps the requests *released* in one run. Once the budget is spent, the loop stops releasing, lets in-flight requests finish, and returns. The returned `limit` count is the number still pending.
  - Those requests are *not* given an outcome in the store. They stay pending, so the next run with the same state file continues the crawl, which lets a big crawl run in batches.
- **`max_depth`** filters discovered links when they are queued. Seeds are depth 0, and a link is one deeper than its page. A link that is too deep is never queued, so it never gets an outcome.

## Redirects

The fetcher returns a 3xx response as it is, instead of following it. The crawl then queues the `Location` target as a new request, so redirects get the same treatment as links:

- **Dedup.** A redirect to a page that has already been seen costs no second fetch of that page, whichever of the two was found first.
- **Scope.** A redirect can't take the crawl off-site, which aiohttp's own redirect-following allowed.
- **Politeness.** The target waits out its host's delay.

Details:

- The target keeps the original request's depth (a redirect isn't a link hop), priority and headers. The hop count travels in `meta['redirects']`.
- 301, 302 and 303 switch the method to GET, as browsers do. 307 and 308 keep it.
- The original request's outcome is `redirected`. A redirect with no usable `Location`, or one past `max_redirects` hops, is `failed`.
- Redirect loops end through dedup. Chains of new URLs end at the hop cap.
- Any fetcher passed to `crawl()` must also return redirects rather than follow them. A fetcher that follows redirects anyway (such as a future browser fetcher) bypasses all of this; it sets `final_url`, which is then used as the base for resolving links.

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
