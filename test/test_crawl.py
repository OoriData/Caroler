'''Crawl loop tests over an in-memory site: a real fetch function, no network, no mocks.'''

import pytest

from caroler.crawl import crawl
from caroler.frontier import Politeness
from caroler.model import Outcome, Request, Response, Result
from caroler.store import SqliteStore

FAST = Politeness(delay=0, concurrency=2)


def html(*hrefs):
    return ''.join(f'<a href="{h}">x</a>' for h in hrefs).encode()


SITE = {
    'http://a.test/': (200, html('/one', '/two', '/missing', 'http://elsewhere.test/', '/boom')),
    'http://a.test/one': (200, html('/two', '/')),
    'http://a.test/two': (200, html()),
    'http://a.test/boom': (500, b''),
}


def site_fetcher(site, log):
    async def fetch(request):
        log.append(request.url)
        if request.url == 'http://a.test/explode':
            raise ConnectionError('reset')
        status, body = site.get(request.url, (404, b''))
        return Response(request, status, {'content-type': 'text/html'}, body, request.url, 'site')
    return fetch


async def test_crawl_follows_scope_and_records_outcomes():
    fetched = []
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(SITE, fetched), politeness=FAST, state=None)
    assert sorted(fetched) == ['http://a.test/', 'http://a.test/boom', 'http://a.test/missing',
                               'http://a.test/one', 'http://a.test/two']  # each once, elsewhere.test out of scope
    assert outcomes == {Outcome.DONE: 3, Outcome.GONE: 1, Outcome.FAILED: 1}


async def test_fetch_exception_is_a_failed_outcome():
    site = {'http://a.test/': (200, html('/explode', '/two')), 'http://a.test/two': (200, b'')}
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(site, []), politeness=FAST, state=None)
    assert outcomes == {Outcome.DONE: 2, Outcome.FAILED: 1}


async def test_act_and_custom_interpret():
    seen = []

    async def interpret(response):
        return Result(response.request, items=({'url': response.request.url, 'size': len(response.body)},))

    async def act(result):
        seen.extend(result.items)
        if result.request.url.endswith('/two'):
            raise RuntimeError('sink down')

    outcomes = await crawl(['http://a.test/one', 'http://a.test/two'], fetch=site_fetcher(SITE, []),
                           interpret=interpret, act=act, politeness=FAST, state=None)
    assert {i['url'] for i in seen} == {'http://a.test/one', 'http://a.test/two'}  # no links followed
    assert outcomes == {Outcome.DONE: 1, Outcome.FAILED: 1}


async def test_resume_fetches_only_unfinished(tmp_path):
    state = tmp_path / 'frontier.sqlite3'
    root = Request('http://a.test/')
    one = Request('http://a.test/one', depth=1, parent=root.id)
    # A previous run fetched the root and queued /one, then died
    async with SqliteStore(state) as store:
        await store.add([root, one])
        await store.complete(root.id, Outcome.DONE)

    fetched = []
    outcomes = await crawl([root], fetch=site_fetcher(SITE, fetched), politeness=FAST, state=state)
    assert sorted(fetched) == ['http://a.test/one', 'http://a.test/two']
    assert outcomes == {Outcome.DONE: 2}

    fetched.clear()
    assert await crawl([root], fetch=site_fetcher(SITE, fetched), politeness=FAST, state=state) == {}
    assert fetched == []


async def test_politeness_delay_is_honored():
    '''Real waiting, kept short: three requests to one host at 0.05s spacing take at least 0.1s.'''
    import time
    starts = []

    async def fetch(request):
        starts.append(time.monotonic())
        return Response(request, 200, {}, b'', request.url, 'site')

    await crawl(['http://a.test/1', 'http://a.test/2', 'http://a.test/3'], fetch=fetch,
                politeness=Politeness(delay=0.05), state=None)
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(gaps) == 2 and min(gaps) >= 0.045


async def test_rejects_bad_concurrency():
    with pytest.raises(ValueError):
        await crawl(['http://a.test/'], concurrency=0, state=None)
