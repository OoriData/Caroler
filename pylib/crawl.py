# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The crawl loop: frontier → fetch → interpret → act, each stage a worker pool joined by bounded queues.

A request is in flight from its release by the frontier until its outcome is recorded, at whichever
stage it ends. The crawl ends when nothing is pending and nothing is in flight, or when the request
budget is spent and the requests already released have finished.
'''

import asyncio
import time
from collections import Counter
from contextlib import AsyncExitStack
from urllib.parse import urljoin

import structlog
from structlog.contextvars import bound_contextvars

from caroler.config import Config
from caroler.fetch import aiohttp_fetcher, new_session
from caroler.frontier import Frontier
from caroler.links import interpret_links
from caroler.model import Outcome, Request
from caroler.store import SqliteStore

logger = structlog.get_logger('caroler')

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_TO_GET = frozenset({301, 302, 303})  # statuses after which the redirect is followed with GET, as browsers do


def _site(host):
    return host.removeprefix('www.')


def same_hosts(seeds):
    '''Scope predicate: follow links only to the seeds' hosts, treating example.com and www.example.com as one.'''
    sites = {_site(s.host) for s in seeds}
    return lambda request: _site(request.host) in sites


def redirect_target(request, response):
    '''
    The request to make for a redirect response, or None if it has no usable Location.
    Same depth as the original (a redirect isn't a link hop); the hop count rides in meta['redirects'].
    '''
    location = response.headers.get('location')
    if not location:
        return None
    try:
        return Request(urljoin(response.final_url, location),
                       method='GET' if response.status in _TO_GET else request.method,
                       headers=request.headers, priority=request.priority, depth=request.depth, parent=request.id,
                       meta={**request.meta, 'redirects': request.meta.get('redirects', 0) + 1})
    except ValueError:  # untrusted header: not an http(s) URL
        return None


async def crawl(seeds, *, fetch=None, interpret=interpret_links, act=None, scope=None,
                config: Config = Config(), clock=time.monotonic) -> Counter:
    '''
    Crawl from `seeds` (URLs or Requests) and return a Counter of this run's outcomes.
    If the request budget ran out, the `limit` count is how many requests are still pending;
    they stay pending in the state file, so the next run with it carries on.

    fetch: `async (Request) -> Response`; default is aiohttp, set up from config.http.
      It must return redirects (3xx) rather than follow them, so the crawl can schedule the targets.
    interpret: `async (Response) -> Result`; default follows an HTML page's links
    act: optional `async (Result) -> None`, for each interpreted result (store items, notify…)
    scope: `(Request) -> bool` for discovered links and redirect targets; default stays on the
      seeds' hosts. Seeds always go in.
    config: settings, e.g. from caroler.load_config('config.toml'). Rerunning with the same
      config.crawl.state file resumes; requests that already have an outcome aren't fetched again.
    '''
    settings = config.crawl
    seeds = [s if isinstance(s, Request) else Request(s) for s in seeds]
    scope = scope or same_hosts(seeds)
    frontier = Frontier(config.politeness)
    outcomes = Counter()
    wake = asyncio.Event()  # set whenever the frontier may have something newly ready

    async with AsyncExitStack() as stack:
        store = await stack.enter_async_context(SqliteStore(settings.state)) if settings.state else None
        if store:
            frontier.restore(*await store.load())
        if fetch is None:
            session = await stack.enter_async_context(new_session(config.http))
            fetch = aiohttp_fetcher(session, config.http.max_body)

        async def enqueue(requests):
            new = frontier.add(requests)
            if new:
                if store:
                    await store.add(new)
                wake.set()

        async def finish(request, outcome):
            # Persist first: a crash after this point must not re-fetch, and the crawl
            # must not be seen as finished before the outcome is safe.
            if store:
                await store.complete(request.id, outcome)
            frontier.complete(request)
            outcomes[outcome] += 1
            logger.debug('request finished', outcome=str(outcome))
            wake.set()

        async def redirect(request, response):
            target = redirect_target(request, response)
            if target is None:
                logger.info('redirect without usable location', status=response.status)
                await finish(request, Outcome.FAILED)
            elif target.meta['redirects'] > settings.max_redirects:
                logger.info('too many redirects', target=target.url)
                await finish(request, Outcome.FAILED)
            else:
                # Target first, then the original's outcome (same crash-safety order as links)
                logger.debug('redirected', target=target.url, in_scope=scope(target))
                await enqueue([target] if scope(target) else [])
                await finish(request, Outcome.REDIRECTED)

        fetch_q = asyncio.Queue(settings.concurrency)
        interpret_q = asyncio.Queue(settings.concurrency)
        act_q = asyncio.Queue(settings.concurrency)

        async def fetch_worker():
            while True:
                request = await fetch_q.get()
                with bound_contextvars(request_id=request.id, url=request.url, stage='fetch'):
                    try:
                        response = await fetch(request)
                    except Exception:  # recover: record the failure, keep crawling
                        logger.exception('fetch failed')
                        await finish(request, Outcome.FAILED)
                        continue
                    if response.status in REDIRECT_STATUSES:
                        await redirect(request, response)
                    elif response.status in (404, 410):
                        await finish(request, Outcome.GONE)
                    elif response.status >= 300:
                        logger.info('unhandled status', status=response.status)
                        await finish(request, Outcome.FAILED)
                    else:
                        await interpret_q.put(response)

        def wanted(link):
            return scope(link) and (settings.max_depth is None or link.depth <= settings.max_depth)

        async def interpret_worker():
            while True:
                response = await interpret_q.get()
                request = response.request
                with bound_contextvars(request_id=request.id, url=request.url, stage='interpret'):
                    try:
                        result = await interpret(response)
                    except Exception:
                        logger.exception('interpret failed')
                        await finish(request, Outcome.FAILED)
                        continue
                    # Children are persisted before the parent's outcome, so a crash in between
                    # re-fetches the parent rather than losing its links.
                    await enqueue([link for link in result.links if wanted(link)])
                    if act:
                        await act_q.put(result)
                    else:
                        await finish(request, Outcome.DONE)

        async def act_worker():
            while True:
                result = await act_q.get()
                request = result.request
                with bound_contextvars(request_id=request.id, url=request.url, stage='act'):
                    try:
                        await act(result)
                    except Exception:
                        logger.exception('act failed')
                        await finish(request, Outcome.FAILED)
                        continue
                    await finish(request, Outcome.DONE)

        await enqueue(seeds)
        released = 0
        async with asyncio.TaskGroup() as tg:
            stages = (fetch_worker, interpret_worker) + ((act_worker,) if act else ())
            workers = [tg.create_task(w()) for w in stages for _ in range(settings.concurrency)]
            while not frontier.finished:
                budget_left = settings.max_requests is None or released < settings.max_requests
                if not budget_left and frontier.in_flight == 0:
                    break
                request, wait = frontier.next_ready(clock()) if budget_left else (None, None)
                if request:
                    released += 1
                    await fetch_q.put(request)
                    continue
                wake.clear()
                try:
                    async with asyncio.timeout(wait):
                        await wake.wait()
                except TimeoutError:
                    pass
            for w in workers:
                w.cancel()

    if frontier.pending:
        outcomes[Outcome.LIMIT] = frontier.pending
    logger.info('crawl finished', **{str(k): v for k, v in outcomes.items()})
    return outcomes
