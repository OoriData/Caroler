# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The crawl loop: frontier → fetch → interpret → act, each stage a worker pool joined by bounded queues.

A request is in flight from its release by the frontier until its outcome is recorded, at whichever
stage it ends, or until it goes back to the frontier for a retry. The crawl ends when nothing is
pending and nothing is in flight, or when the request budget is spent and the requests already
released have finished.
'''

import asyncio
import time
from collections import Counter
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import structlog
from structlog.contextvars import bound_contextvars, get_contextvars

from caroler.cache import cached, open_storage
from caroler.config import Config
from caroler.events import Event, log_event
from caroler.fetch import TRANSIENT_ERRORS, aiohttp_fetcher, new_session
from caroler.frontier import Frontier
from caroler.links import interpret_links
from caroler.model import Outcome, Request
from caroler.robots import Robots, RobotsUnreachable, site_delay
from caroler.store import SqliteStore
from caroler.url import host_of

logger = structlog.get_logger('caroler')

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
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
    meta = {k: v for k, v in request.meta.items() if k != 'retries'}  # a new URL starts its own retry count
    try:
        return Request(urljoin(response.final_url, location),
                       method='GET' if response.status in _TO_GET else request.method,
                       headers=request.headers, priority=request.priority, depth=request.depth, parent=request.id,
                       meta={**meta, 'redirects': request.meta.get('redirects', 0) + 1})
    except ValueError:  # untrusted header: not an http(s) URL
        return None


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    '''Seconds to wait from a Retry-After header (delta-seconds or HTTP-date), or None if absent or invalid.'''
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:  # HTTP-dates are GMT
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


async def crawl(seeds, *, fetch=None, interpret=interpret_links, act=None, scope=None,
                config: Config = Config(), observe=(), clock=time.monotonic) -> Counter:
    '''
    Crawl from `seeds` (URLs or Requests) and return a Counter of this run's outcomes.
    If the request budget ran out, the `limit` count is how many requests are still pending;
    they stay pending in the state file, so the next run with it carries on.

    fetch: `async (Request) -> Response`; default is aiohttp, set up from config.http.
      It must return redirects (3xx) rather than follow them, so the crawl can schedule the targets.
      It's wrapped in the HTTP cache unless config.http.cache is off.
    interpret: `async (Response) -> Result`; default follows an HTML page's links.
      robots.txt responses pass through it too, but only their links are used (e.g. sitemaps).
    act: optional `async (Result) -> None`, for each interpreted result (store items, notify…)
    scope: `(Request) -> bool` for discovered links and redirect targets; default stays on the
      seeds' hosts. Seeds always go in.
    config: settings, e.g. from caroler.load_config('config.toml'). Rerunning with the same
      config.crawl.state file resumes; requests that already have an outcome aren't fetched again.
    observe: callables `(Event) -> None` that get every crawl event, in order (see caroler.events),
      e.g. a caroler.Stats. They run inline, so keep them quick; one that raises is logged and skipped.
    '''
    settings, retry = config.crawl, config.retry
    seeds = [s if isinstance(s, Request) else Request(s) for s in seeds]
    scope = scope or same_hosts(seeds)
    frontier = Frontier(config.politeness)
    outcomes = Counter()
    wake = asyncio.Event()  # set whenever the frontier may have something newly ready
    observers = (log_event, *observe)

    def emit(kind, request=None, **data):
        event = Event(kind, clock(), request, data)
        for observer in observers:
            try:
                observer(event)
            except Exception:  # recover: a faulty observer mustn't stop the crawl
                logger.exception('observer failed', observer=repr(observer), kind=kind)

    def wanted(link):
        return scope(link) and (settings.max_depth is None or link.depth <= settings.max_depth)

    async with AsyncExitStack() as stack:
        store = await stack.enter_async_context(SqliteStore(settings.state)) if settings.state else None
        if store:
            frontier.restore(*await store.load())
        if fetch is None:
            session = await stack.enter_async_context(new_session(config.http))
            fetch = aiohttp_fetcher(session, config.http.max_body)
        if config.http.cache:
            storage = open_storage(config.http.cache)
            stack.push_async_callback(storage.close)
            fetch = cached(fetch, storage)

        async def enqueue(requests, parent=None):
            new = frontier.add(requests)
            if new:
                if store:
                    await store.add(new)
                emit('queued', parent, count=len(new))
                wake.set()

        async def finish(request, outcome, reason=None):
            # Persist first: a crash after this point must not re-fetch, and the crawl
            # must not be seen as finished before the outcome is safe.
            if store:
                await store.complete(request.id, outcome)
            frontier.complete(request)
            outcomes[outcome] += 1
            emit('finished', request, outcome=outcome, stage=get_contextvars().get('stage'),
                 **({'reason': reason} if reason else {}))
            wake.set()

        async def retry_or_fail(request, reason, response=None):
            '''A transient failure: back to the frontier after a wait, or `failed` once retries run out.'''
            retries = request.meta.get('retries', 0)
            asked = parse_retry_after(response.headers.get('retry-after')) if response else None
            wait = asked if asked is not None else min(retry.backoff * 2 ** retries, retry.max_wait)
            # The host waits either way: whatever ailed it likely affects its other requests too
            frontier.hold(request.host, clock() + min(wait, retry.max_wait))
            if retries >= retry.max_retries or wait > retry.max_wait:
                logger.info('giving up', reason=reason, retries=retries, wait=wait)
                await finish(request, Outcome.FAILED, reason)
                return
            frontier.requeue(replace(request, meta={**request.meta, 'retries': retries + 1}))
            emit('retrying', request, reason=reason, wait=wait, attempt=retries + 1)
            wake.set()

        async def redirect(request, response):
            target = redirect_target(request, response)
            if target is None:
                await finish(request, Outcome.FAILED, 'redirect without usable location')
            elif target.meta['redirects'] > settings.max_redirects:
                await finish(request, Outcome.FAILED, f'too many redirects (to {target.url})')
            else:
                # Target first, then the original's outcome (same crash-safety order as links)
                logger.debug('redirected', target=target.url, in_scope=scope(target))
                await enqueue([target] if scope(target) else [], request)
                await finish(request, Outcome.REDIRECTED)

        robots = None
        if config.robots.obey:
            async def robots_loaded(robots_txt, rules, response):
                '''Once per origin: apply its Crawl-delay, and let plugins see robots.txt (for sitemaps).'''
                if (delay := site_delay(rules, config.http.user_agent)) is not None:
                    host, capped = host_of(robots_txt), min(delay, config.robots.max_crawl_delay)
                    frontier.set_delay(host, max(config.politeness.delay, capped))
                    logger.info('robots.txt delay', host=host, delay=capped)
                if response is not None and 200 <= response.status < 300:
                    try:
                        result = await interpret(response)
                    except Exception:  # recover: discovery from robots.txt is a bonus, not a requirement
                        logger.exception('interpret failed for robots.txt', url=robots_txt)
                        return
                    await enqueue([link for link in result.links if wanted(link)])

            robots = Robots(fetch, config.http.user_agent, on_load=robots_loaded)

        fetch_q = asyncio.Queue(settings.concurrency)
        interpret_q = asyncio.Queue(settings.concurrency)
        act_q = asyncio.Queue(settings.concurrency)

        async def fetch_worker():
            while True:
                request = await fetch_q.get()
                with bound_contextvars(request_id=request.id, url=request.url, stage='fetch'):
                    if robots:
                        try:
                            allowed = await robots.allowed(request)
                        except RobotsUnreachable as e:
                            frontier.resume(request.host, clock())
                            await retry_or_fail(request, str(e))
                            continue
                        frontier.resume(request.host, clock())  # if paused for robots.txt, its delay now applies
                        if not allowed:
                            await finish(request, Outcome.DISALLOWED)
                            continue
                    began = clock()
                    try:
                        response = await fetch(request)
                    except TRANSIENT_ERRORS as e:
                        await retry_or_fail(request, repr(e))
                        continue
                    except Exception as e:  # recover: record the failure, keep crawling
                        logger.exception('fetch failed')
                        await finish(request, Outcome.FAILED, repr(e))
                        continue
                    status = response.status
                    emit('fetched', request, status=status, fetcher=response.fetcher, from_cache=response.from_cache,
                         revalidated=response.revalidated, bytes=len(response.body), seconds=clock() - began)
                    if status in REDIRECT_STATUSES:
                        await redirect(request, response)
                    elif status in RETRY_STATUSES:
                        await retry_or_fail(request, f'status {status}', response)
                    elif status in (404, 410):
                        await finish(request, Outcome.GONE)
                    elif status >= 300:
                        await finish(request, Outcome.FAILED, f'unhandled status {status}')
                    elif response.from_cache and settings.skip_unchanged:
                        await finish(request, Outcome.UNCHANGED)
                    else:
                        await interpret_q.put(response)

        async def interpret_worker():
            while True:
                response = await interpret_q.get()
                request = response.request
                with bound_contextvars(request_id=request.id, url=request.url, stage='interpret'):
                    began = clock()
                    try:
                        result = await interpret(response)
                    except Exception as e:
                        logger.exception('interpret failed')
                        await finish(request, Outcome.FAILED, repr(e))
                        continue
                    emit('interpreted', request, items=len(result.items), links=len(result.links),
                         seconds=clock() - began)
                    # Children are persisted before the parent's outcome, so a crash in between
                    # re-fetches the parent rather than losing its links.
                    await enqueue([link for link in result.links if wanted(link)], request)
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
                    except Exception as e:
                        logger.exception('act failed')
                        await finish(request, Outcome.FAILED, repr(e))
                        continue
                    await finish(request, Outcome.DONE)

        emit('started', pending=frontier.pending)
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
                    emit('released', request)
                    if robots and not robots.known(request.url):
                        # Nothing more to this host until its robots.txt (and any Crawl-delay) is known
                        frontier.pause(request.host)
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
    emit('ended', outcomes=dict(outcomes))
    logger.info('crawl finished', **{str(k): v for k, v in outcomes.items()})
    return outcomes
