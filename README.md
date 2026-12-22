# Caroler

An asyncio-native web crawling framework, for people who want the complexity of crawling organized as **stages, queues and declarative rules** rather than as a class hierarchy of crawlers.

> **Status: pre-alpha.** The core crawl loop works (see [Quick start](#quick-start)). Most of what's described under *Design* is still to come. The design notes live in [doc/design.md](doc/design.md). Nothing here is stable yet.

## Why another crawler?

Existing Python crawlers each fall short somewhere:

- **Scrapy** is mature, but it is built on Twisted. Embedding it in an asyncio application is a fight.
- **Crawlee for Python** is asyncio-native and well engineered. But it is handler-oriented, it uses Pydantic throughout, and its router dispatches on labels you attach yourself rather than on what a URL or page *is*.
- **Crawl4AI**, **Scrapling** and similar tools are strong at a single job, such as LLM-ready markdown or stealth fetching, and light on queueing and politeness.

Caroler started as a way to scratch the author's own crawling itches, and it borrows freely from all of these. In particular, it ports selected pieces of Crawlee, which shares Caroler's Apache 2.0 license.

## Design in one screen

```
 seeds ─► Frontier ──► Fetch ──► Interpret ──► Act
          (dedup,      (aiohttp, (parse,       (store, notify,
           per-host     browser,  extract,      enqueue more,
           politeness)  impit…)   discover)     call an LLM…)
              ▲                        │
              └──── discovered URLs ◄──┘
```

- **asyncio to the core.** aiohttp is the default fetcher. Every stage is an async worker pool that reads from a channel, and each one can be called on its own, without the rest of the crawler.
- **Staged queues.** The frontier, fetching, interpretation and actions are separate stages joined by channels. The frontier is stored in SQLite, so crawls are resumable by default. Distributed channels are planned. A per-host scheduler gives each site a breather between requests while hosts naturally interleave.
- **Declarative dispatch.** Plugins are data: a list of rules that pair a *matcher* with a *handler*. A matcher can test the URL (`host('en.wikipedia.org')`), the response (`content_type('application/rss+xml')`) or the content (`generator('WordPress')`). Plugins can be built in or installed separately through entry points.
- **Good HTTP citizenship.** Caroler handles conditional GET (ETag and If-Modified-Since) through an RFC 9111 cache, built on hishel's library-independent caching logic. It respects robots.txt, `Crawl-delay` and `Retry-After`.
- **Shortcuts first.** Caroler looks for JSON-LD, RSS and Atom feeds, sitemaps and site APIs (such as the WordPress REST API) before it resorts to scraping HTML.
- **Dynamic pages when needed.** Browser fetchers (Playwright and its stealth variants) are optional. A fetch escalates to a browser only for hosts that need one.
- **One observability story.** structlog for logs and optional OpenTelemetry for traces. Every log line and span carries the same request identity, from the frontier through to the action stage.
- **Pythonic.** Caroler uses plain dataclasses (no Pydantic), dict and registry dispatch, and functions over subclasses. Type hints are used in moderation, and contracts are checked at the boundaries.

## Quick start

```python
import asyncio
import caroler

async def main():
    async def act(result):
        print(result.request.depth, result.request.url)

    config = caroler.load_config('config.toml')  # or caroler.Config() for the defaults
    outcomes = await caroler.crawl(['https://example.com/'], act=act, config=config)
    print(outcomes)  # Counter of done / unchanged / redirected / disallowed / gone / failed / limit

asyncio.run(main())
```

What this does today:

- It follows links from HTML pages and stays on the seeds' hosts unless you pass a `scope` predicate. `example.com` and `www.example.com` count as the same host.
- It handles redirects itself, so a redirect target is deduplicated, checked against scope and spaced out by the per-host delay like any other request.
- It waits out a per-host delay between requests, and different hosts interleave.
- It resumes by default. The frontier is stored in `.caroler/frontier.sqlite3`, so rerunning the same crawl continues where it stopped. Requests that already have an outcome are not fetched again.
- It obeys robots.txt, including `Crawl-delay` and `Request-rate`, capped by `max_crawl_delay`.
- Network errors, 408, 429 and 5xx responses are retried with exponential backoff, and `Retry-After` is honoured.
- It caches HTTP responses per RFC 9111 in `.caroler/http-cache.sqlite3`. A later crawl sends conditional requests (`If-None-Match`, `If-Modified-Since`). When the server answers `304 Not Modified`, or the cached copy is still fresh, the page ends as `unchanged` and isn't processed again.
- `max_requests` caps how many requests one run releases. Whatever is left stays pending for the next run, so a big crawl can go in batches. `max_depth` caps how many links deep it goes.
- Any stage can be replaced:
  - `fetch`: `async (Request) -> Response`
  - `interpret`: `async (Response) -> Result`
  - `act`: `async (Result) -> None`

  Every stage can also be called on its own, outside a crawl.

## Command line

With the `cli` extra (`uv pip install '.[cli]'`):

```bash
caroler crawl https://example.com/ --config=config.toml --plugins=links,jsonld,feeds > items.jsonl
caroler crawl https://example.com/ --dashboard > items.jsonl   # live summary on stderr
```

- Items go to stdout as JSON lines. Logs and the closing statistics go to stderr.
- With no `--plugins`, every installed plugin is used.
- The state and cache files are relative to the working directory, so running the same command again resumes.

## Watching a crawl

The crawl emits an event for each step of each request: queued, released, fetched, interpreted, retrying and finished. Pass observers (plain callables) to `crawl` to get them:

```python
stats = caroler.Stats()
await caroler.crawl(seeds, observe=[stats])
print(stats.summary())  # counts by outcome, status, host and fetcher, cache hits, p50/p90 latencies…
```

Logs are built from the same events. Two other observers come with extras:

- **Dashboard** (`cli` extra): `caroler.dashboard.Dashboard`, a live rich view.
- **OpenTelemetry** (`otel` extra): `caroler.otel.otel_observer()`. Each request attempt becomes a span, with a child span for each stage. You set up the SDK and exporter.

## Plugins

Plugins are bundles of declarative rules. Each rule pairs a matcher, which tests the URL, the response or the page content, with a handler. `dispatch()` turns a set of plugins into an `interpret` stage:

```python
interpret = caroler.dispatch(*caroler.load_plugins('links', 'jsonld', 'feeds', 'sitemaps', 'wordpress'))
outcomes = await caroler.crawl(seeds, interpret=interpret, act=act, config=config)
```

| Plugin | What it does | Items |
|---|---|---|
| `links` | Follows `<a>` and `<area>` links on HTML pages. This is the default `interpret`. | — |
| `jsonld` | Reads embedded JSON-LD, including `@graph` | `jsonld` |
| `feeds` | Finds RSS and Atom feeds from `<link rel="alternate">`, fetches them ahead of other links, and follows their entries | `feed`, `feed_entry` |
| `wordpress` | Recognizes a WordPress site from any of its pages, then reads its posts through the REST API, page by page | `wp_post` |
| `sitemaps` | Finds sitemaps through robots.txt `Sitemap:` lines, reads XML, gzip and plain-text sitemaps and sitemap indexes, and queues the pages they list | `sitemap_url` |

Writing your own plugin:

```python
from caroler import Plugin, Result, Rule
from caroler.match import host, path

async def infobox(response):
    rows = response.tree.css('table.infobox tr')  # the page is parsed once and shared
    return Result(response.request, items=({'kind': 'infobox', 'rows': len(rows)},))

plugin = Plugin('wikipedia', [Rule(host('*.wikipedia.org') & path('/wiki/*'), infobox)])
```

Pass it straight to `dispatch()`. To make it available to `load_plugins()` by name, publish it under the `caroler.plugins` entry-point group. See [doc/design.md](doc/design.md#dispatch-and-plugins) for how rule priority and `final` work.

## Configuration

Every setting has a default. To change any of them, copy [config.example.toml](config.example.toml) to `config.toml`, edit it, and load it with `caroler.load_config()`. The example file lists every key. Unknown tables or keys are errors, so a typo can't quietly fall back to a default.

Not there yet: browsers, proxies and LLM plugins. See [doc/design.md](doc/design.md).

## Install

Requires Python 3.14+.

```bash
uv venv --python 3.14
source .venv/bin/activate
uv pip install .            # or '.[cli]' for the command line and dashboard, '.[otel]' for OpenTelemetry
```

Caroler installs as a real (non-editable) package. After changing anything under `pylib/`, reinstall:

```bash
uv pip install --reinstall-package caroler .
```

## Test

```bash
uv pip install '.[test]'
pytest
```

The default run is unit-only. Tests marked `integration` touch live services such as HTTP or a browser. Run them with `pytest -m integration`.

## Layout

| Path | What |
|---|---|
| `pylib/` | Library source, installed as the `caroler` package |
| `test/` | Test suite |
| `doc/` | Design notes and decisions |
| `config.example.toml` | Every setting, with its default |

## License

Apache 2.0. See [LICENSE](LICENSE). Code adapted from [Crawlee for Python](https://github.com/apify/crawlee-python) (Apache 2.0) keeps its attribution in the module headers.
