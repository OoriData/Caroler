# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''Records that flow between crawl stages.'''

from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property

from selectolax.lexbor import LexborHTMLParser

from caroler.url import fingerprint, host_of, normalize


class Outcome(StrEnum):
    '''How a request ended. Every finished request gets exactly one.'''
    DONE = 'done'      # fetched, interpreted and acted on
    GONE = 'gone'      # 404 / 410
    FAILED = 'failed'  # error status, or an exception in any stage
    REDIRECTED = 'redirected'  # 3xx; the target, if in scope, was queued as its own request
    UNCHANGED = 'unchanged'  # served from the HTTP cache (fresh, or revalidated with a 304); not interpreted
    DISALLOWED = 'disallowed'  # robots.txt says no
    # Not persisted: reported by crawl() for requests left pending when the request budget ran out
    LIMIT = 'limit'


@dataclass(frozen=True)
class Request:
    '''
    Something to fetch. The URL is normalized on construction (ValueError if it isn't absolute http(s)),
    and `id` is derived from method + URL, so equal requests deduplicate.
    `meta` is free for plugins, but must be JSON-serializable, since the frontier persists it.
    The crawl itself uses meta['redirects'] (redirect hops so far).
    '''
    url: str
    method: str = 'GET'
    headers: dict = field(default_factory=dict)
    priority: int = 0  # higher goes first, within a host
    depth: int = 0
    parent: str | None = None  # id of the request whose page linked here
    meta: dict = field(default_factory=dict)
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, 'url', normalize(self.url))
        object.__setattr__(self, 'method', self.method.upper())
        object.__setattr__(self, 'id', fingerprint(self.method, self.url))

    @property
    def host(self) -> str:
        return host_of(self.url)


@dataclass(frozen=True)
class Response:
    '''
    What a fetcher returns. `headers` has lowercase names; repeated fields are joined with ', '.
    `final_url` is where redirects ended, and is the base for resolving links.
    '''
    request: Request
    status: int
    headers: dict
    body: bytes
    final_url: str
    fetcher: str
    from_cache: bool = False  # the body came from the HTTP cache
    revalidated: bool = False  # a conditional request was sent; with from_cache, the server said 304

    @cached_property
    def media_type(self) -> str:
        '''Content-Type without parameters, lowercased: 'text/html; charset=utf-8' → 'text/html'.'''
        return self.headers.get('content-type', '').split(';', 1)[0].strip().lower()

    @cached_property
    def tree(self) -> LexborHTMLParser | None:
        '''
        The parsed HTML (selectolax/lexbor), or None if this isn't an HTML response.
        Parsed at most once, then shared by every matcher and handler that asks.
        '''
        if self.media_type not in ('text/html', 'application/xhtml+xml'):
            return None
        return LexborHTMLParser(self.body, encoding=True)  # detects charset from BOM / <meta>


@dataclass(frozen=True)
class Result:
    '''What interpretation produces: extracted items, and requests to crawl next.'''
    request: Request
    items: tuple = ()
    links: tuple = ()
