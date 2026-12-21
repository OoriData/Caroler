# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The crawl loop: frontier → fetch → interpret → act, each stage a worker pool joined by bounded queues.

A request is in flight from its release by the frontier until its outcome is recorded, at whichever
stage it ends. The crawl ends when nothing is pending and nothing is in flight.
'''

import asyncio
import time
from collections import Counter
from contextlib import AsyncExitStack

import structlog
from structlog.contextvars import bound_contextvars

from caroler.fetch import aiohttp_fetcher, new_session
from caroler.frontier import Frontier, Politeness
from caroler.links import interpret_links
from caroler.model import Outcome, Request
from caroler.store import SqliteStore

logger = structlog.get_logger('caroler')

DEFAULT_STATE = '.caroler/frontier.sqlite3'


def same_hosts(seeds):
    '''Scope predicate: follow links only to the seeds' hosts.'''
    hosts = {s.host for s in seeds}
    return lambda request: request.host in hosts


async def crawl(seeds, *, fetch=None, interpret=interpret_links, act=None, scope=None,
                politeness: Politeness = Politeness(), concurrency: int = 8, state=DEFAULT_STATE,
                clock=time.monotonic) -> Counter:
    '''
    Crawl from `seeds` (URLs or Requests) and return a Counter of this run's outcomes.

    fetch: `async (Request) -> Response`; default is aiohttp with Caroler's session defaults
    interpret: `async (Response) -> Result`; default follows an HTML page's links
    act: optional `async (Result) -> None`, for each interpreted result (store items, notify…)
    scope: `(Request) -> bool` for discovered links; default stays on the seeds' hosts. Seeds always go in.
    state: path of the SQLite file that makes the crawl resumable, or None for in-memory only.
      Rerunning with the same file resumes; requests that already have an outcome aren't fetched again.
    '''
    if concurrency < 1:
        raise ValueError('concurrency must be at least 1')
    seeds = [s if isinstance(s, Request) else Request(s) for s in seeds]
    scope = scope or same_hosts(seeds)
    frontier = Frontier(politeness)
    outcomes = Counter()
    wake = asyncio.Event()  # set whenever the frontier may have something newly ready

    async with AsyncExitStack() as stack:
        store = await stack.enter_async_context(SqliteStore(state)) if state else None
        if store:
            frontier.restore(*await store.load())
        if fetch is None:
            fetch = aiohttp_fetcher(await stack.enter_async_context(new_session()))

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

        fetch_q = asyncio.Queue(concurrency)
        interpret_q = asyncio.Queue(concurrency)
        act_q = asyncio.Queue(concurrency)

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
                    if response.status in (404, 410):
                        await finish(request, Outcome.GONE)
                    elif response.status >= 400:
                        logger.info('error status', status=response.status)
                        await finish(request, Outcome.FAILED)
                    else:
                        await interpret_q.put(response)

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
                    await enqueue([link for link in result.links if scope(link)])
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
        async with asyncio.TaskGroup() as tg:
            stages = (fetch_worker, interpret_worker) + ((act_worker,) if act else ())
            workers = [tg.create_task(w()) for w in stages for _ in range(concurrency)]
            while not frontier.finished:
                request, wait = frontier.next_ready(clock())
                if request:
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

    logger.info('crawl finished', **{str(k): v for k, v in outcomes.items()})
    return outcomes
