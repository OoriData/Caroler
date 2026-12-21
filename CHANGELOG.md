# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project seed: `pyproject.toml` (hatchling, `pylib` → `caroler`), package skeleton, smoke test, README (Python 3.14+, aiohttp + structlog core)
- Core crawl loop, `caroler.crawl()`: frontier → fetch → interpret → act worker pools joined by bounded queues; returns a Counter of outcomes (`done` / `gone` / `failed`)
- `Frontier`: request dedup and per-host politeness (`Politeness(delay, concurrency)`), with hosts interleaving longest-waiting-first
- `SqliteStore`: crawls are resumable by default (`.caroler/frontier.sqlite3`; `state=None` for in-memory)
- aiohttp fetcher (`aiohttp_fetcher`, `new_session`) with an honest User-Agent, a timeout and a 10 MiB body cap
- `extract_links` / `interpret_links` (selectolax), and stdlib URL normalization and fingerprints (`caroler.url`)
- `doc/design.md`: architecture and decisions
