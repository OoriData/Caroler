# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
robots.txt (RFC 9309), with the stdlib parser: on Python 3.14 it handles * and $ wildcards and longest match.

Status handling follows the RFC:
- 2xx: parse the rules
- 3xx: follow up to 5 redirects; beyond that, treat as unavailable (allow all)
- 4xx: unavailable, so allow all, except 429
- 429, 5xx, network errors: unreachable. RobotsUnreachable is raised and nothing is cached, so the
  crawl retries the request (re-fetching robots.txt) like any transient failure.

Known stdlib limit: a fractional Crawl-delay (e.g. 0.5) is ignored; integers and Request-rate work.
'''

import asyncio
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import structlog

from caroler.model import Request

logger = structlog.get_logger('caroler')

MAX_REDIRECTS = 5


class RobotsUnreachable(Exception):
    '''robots.txt couldn't be fetched (429, 5xx, network); the RFC says assume complete disallow for now.'''


def robots_url(url: str) -> str:
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}/robots.txt'


def parse_robots(status: int, body: bytes) -> RobotFileParser:
    '''Rules from a final (non-redirect) robots.txt response. Raises RobotsUnreachable for 429 and 5xx.'''
    rules = RobotFileParser()
    if 200 <= status < 300:
        rules.parse(body.decode('utf-8', errors='replace').splitlines())
    elif status == 429 or status >= 500:
        raise RobotsUnreachable(f'robots.txt status {status}')
    else:
        rules.allow_all = True
    return rules


def site_delay(rules: RobotFileParser, user_agent: str) -> float | None:
    '''The delay between requests that robots.txt asks of this agent, in seconds, if any.'''
    delays = []
    if (crawl_delay := rules.crawl_delay(user_agent)) is not None:
        delays.append(float(crawl_delay))
    if (rate := rules.request_rate(user_agent)) is not None and rate.requests > 0:
        delays.append(rate.seconds / rate.requests)
    return max(delays) if delays else None


class Robots:
    '''
    Per-origin robots.txt rules, fetched once per run with the crawl's own fetch function.

    on_load: optional `async (robots_txt_url, rules, response)` called once per origin when its rules
      are first loaded (response is None after too many or bad redirects). The crawl uses it
      to apply Crawl-delay and to let plugins see robots.txt (for Sitemap: lines).
    '''

    def __init__(self, fetch, user_agent: str, on_load=None):
        self.fetch = fetch
        self.user_agent = user_agent
        self.on_load = on_load
        self._rules: dict[str, RobotFileParser] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def known(self, url: str) -> bool:
        '''Whether the rules for this URL's origin are already loaded.'''
        return robots_url(url) in self._rules

    async def allowed(self, request: Request) -> bool:
        '''Whether robots.txt lets this agent fetch the request's URL. May raise RobotsUnreachable.'''
        return (await self.rules_for(request.url)).can_fetch(self.user_agent, request.url)

    async def rules_for(self, url: str) -> RobotFileParser:
        origin = robots_url(url)
        if (rules := self._rules.get(origin)) is not None:
            return rules
        async with self._locks.setdefault(origin, asyncio.Lock()):  # one fetch per origin, however many ask
            if (rules := self._rules.get(origin)) is not None:
                return rules
            rules, response = await self._fetch(origin)
            self._rules[origin] = rules
            logger.debug('robots.txt loaded', robots=origin, status=response.status if response else None)
            if self.on_load:
                await self.on_load(origin, rules, response)
            return rules

    async def _fetch(self, url):
        request = Request(url, meta={'robots': True})
        for _ in range(MAX_REDIRECTS + 1):
            try:
                response = await self.fetch(request)
            except Exception as e:  # network trouble: unreachable, which the crawl retries
                raise RobotsUnreachable(f'robots.txt fetch failed: {e!r}') from e
            location = response.headers.get('location')
            if not (300 <= response.status < 400 and location):
                return parse_robots(response.status, response.body), response
            try:
                request = Request(urljoin(response.final_url, location), meta={'robots': True})
            except ValueError:
                break
        rules = RobotFileParser()
        rules.allow_all = True  # too many redirects, or a bad one: unavailable
        return rules, None
