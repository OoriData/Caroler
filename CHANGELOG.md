# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project seed: `pyproject.toml` (hatchling, `pylib` → `caroler`), package skeleton, smoke test, README (Python 3.14+, aiohttp + structlog core)
- Core crawl loop, `caroler.crawl()`: frontier → fetch → interpret → act worker pools joined by bounded queues; returns a Counter of outcomes (`done` / `gone` / `failed`)
- `Frontier`: request dedup and per-host politeness (`Politeness(delay, concurrency)`), with hosts interleaving longest-waiting-first
- `SqliteStore`: crawls are resumable by default (`.caroler/frontier.sqlite3` by default)
- aiohttp fetcher (`aiohttp_fetcher`, `new_session`) with an honest User-Agent, a timeout and a 10 MiB body cap
- `extract_links` / `interpret_links` (selectolax), and stdlib URL normalization and fingerprints (`caroler.url`)
- `doc/design.md`: architecture and decisions
- Configuration: `Config` (`[crawl]`, `[politeness]`, `[http]` tables) with defaults in code, `load_config()` for TOML files, and `config.example.toml` documenting every key
- Request limits: `max_requests` per run (the rest stay pending, reported as `limit`) and `max_depth`
- Redirects are scheduled by the crawl (`redirected` outcome, `max_redirects`), so targets are deduplicated, in scope and polite
- Declarative dispatch: `caroler.match` matchers (URL, response and content, combined with `&`, `|` and `~`), `Rule`, `Plugin`, `dispatch()` to build an interpret stage, and `load_plugins()` via the `caroler.plugins` entry-point group
- `Response.media_type` and `Response.tree` (lazily parsed HTML, shared by matchers and handlers)
- Built-in plugins: `links`, `jsonld`, `feeds` (RSS and Atom discovery and parsing; new dependency `feedparser`), and `wordpress` (REST API posts)
- robots.txt (stdlib parser, RFC 9309 status handling): `disallowed` outcome; `Crawl-delay` / `Request-rate` set the host's delay (capped by `[robots] max_crawl_delay`); a host is paused until its robots.txt is known
- Retries for transient failures (network errors, 408/429/5xx, unreachable robots.txt) through the frontier, with exponential backoff and `Retry-After`; new `[retry]` settings
- RFC 9111 HTTP cache (`caroler.cache.cached`, driving hishel's state machine; new dependency `hishel[async]`): conditional GET on re-crawls, `unchanged` outcome (`[crawl] skip_unchanged`), `[http] cache` path
- `sitemaps` plugin: robots.txt `Sitemap:` discovery, XML/gzip/plain-text sitemaps and indexes (XML handling adapted from Crawlee)
- Event stream (`caroler.events`): `crawl(..., observe=[...])` passes every request lifecycle event to observers; logs are built from it
- `caroler.Stats`: counts by outcome, status, host, fetcher and cache, plus latency histograms, from events
- `caroler.otel.otel_observer()` (extra `otel`): a span per request attempt with child spans per stage
- `caroler.dashboard.Dashboard` and the `caroler crawl` command (extra `cli`): items as JSON lines on stdout, live dashboard on stderr

### Changed

- `crawl()` takes `config=` in place of the `politeness`, `concurrency` and `state` keyword arguments
- The aiohttp fetcher no longer follows redirects
- 408, 429 and 5xx responses are retried before ending as `failed`
- Lifecycle log lines are now the event names (`finished`, `retrying`…); failures log at info with a `reason`
- The default scope treats `www.` hosts as the same site
