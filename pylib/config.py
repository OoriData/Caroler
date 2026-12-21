# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
Crawl settings: sensible defaults in code, overridable from a TOML file.

Each TOML table maps to one frozen dataclass ([crawl], [politeness], [robots], [retry], [http]); keys left out keep
their defaults. See config.example.toml for every key. Unknown tables or keys are errors, so a typo
can't silently fall back to a default.
'''

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from caroler.__about__ import __version__
from caroler.frontier import Politeness


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _positive_int_or_none(value):
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)


@dataclass(frozen=True)
class CrawlSettings:
    concurrency: int = 8  # workers per stage
    max_requests: int | None = None  # requests released per run; the rest stay pending for the next run
    max_depth: int | None = None  # links deeper than this aren't queued; seeds are depth 0
    max_redirects: int = 10  # redirect hops from one original request
    state: str | None = '.caroler/frontier.sqlite3'  # SQLite file that makes crawls resumable; None or '' for in-memory
    skip_unchanged: bool = True  # a response served from the HTTP cache ends as `unchanged`, not interpreted

    def __post_init__(self):
        _require(isinstance(self.concurrency, int) and self.concurrency >= 1, 'crawl.concurrency must be an int >= 1')
        _require(_positive_int_or_none(self.max_requests), 'crawl.max_requests must be an int >= 0')
        _require(_positive_int_or_none(self.max_depth), 'crawl.max_depth must be an int >= 0')
        _require(_positive_int_or_none(self.max_redirects), 'crawl.max_redirects must be an int >= 0')
        _require(isinstance(self.skip_unchanged, bool), 'crawl.skip_unchanged must be true or false')


def _seconds(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


@dataclass(frozen=True)
class RobotsSettings:
    obey: bool = True  # fetch each origin's robots.txt and skip what it disallows
    max_crawl_delay: float = 60.0  # cap on the delay a site's Crawl-delay / Request-rate can impose, in seconds

    def __post_init__(self):
        _require(isinstance(self.obey, bool), 'robots.obey must be true or false')
        _require(_seconds(self.max_crawl_delay), 'robots.max_crawl_delay must be a number >= 0')


@dataclass(frozen=True)
class RetrySettings:
    '''Transient failures (network errors, 408/429/5xx, unreachable robots.txt) go back to the frontier.'''
    max_retries: int = 2  # retries after the first attempt
    backoff: float = 2.0  # seconds before the first retry, doubling with each one, unless Retry-After says otherwise
    max_wait: float = 300.0  # longest wait honored; a longer Retry-After gives up instead

    def __post_init__(self):
        _require(_positive_int_or_none(self.max_retries) and self.max_retries is not None,
                 'retry.max_retries must be an int >= 0')
        _require(_seconds(self.backoff), 'retry.backoff must be a number >= 0')
        _require(_seconds(self.max_wait), 'retry.max_wait must be a number >= 0')


@dataclass(frozen=True)
class HttpSettings:
    timeout: float = 30.0  # seconds, total per request
    max_body: int = 10 * 1024 * 1024  # bytes; larger bodies fail the request
    user_agent: str = f'Caroler/{__version__} (+https://github.com/OoriData/Caroler)'
    cache: str | None = '.caroler/http-cache.sqlite3'  # RFC 9111 HTTP cache (SQLite); None or '' for none

    def __post_init__(self):
        _require(isinstance(self.timeout, (int, float)) and self.timeout > 0, 'http.timeout must be > 0')
        _require(isinstance(self.max_body, int) and self.max_body > 0, 'http.max_body must be an int > 0')
        _require(isinstance(self.user_agent, str) and self.user_agent, 'http.user_agent must be a non-empty string')


@dataclass(frozen=True)
class Config:
    crawl: CrawlSettings = field(default_factory=CrawlSettings)
    politeness: Politeness = field(default_factory=Politeness)
    robots: RobotsSettings = field(default_factory=RobotsSettings)
    retry: RetrySettings = field(default_factory=RetrySettings)
    http: HttpSettings = field(default_factory=HttpSettings)


def load_config(path) -> Config:
    '''Read a TOML config file. Raises ValueError naming any unknown table or key, or bad value.'''
    with Path(path).open('rb') as f:
        data = tomllib.load(f)
    sections = {f.name: f.default_factory for f in fields(Config)}
    _require(not (unknown := set(data) - set(sections)), f'Unknown config table(s) in {path}: {sorted(unknown)}')
    built = {}
    for name, table in data.items():
        cls = sections[name]
        known = {f.name for f in fields(cls)}
        _require(isinstance(table, dict), f'[{name}] in {path} must be a table')
        _require(not (unknown := set(table) - known), f'Unknown key(s) in [{name}] of {path}: {sorted(unknown)}')
        built[name] = cls(**table)
    return Config(**built)
