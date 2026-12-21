'''Crawl loop tests over an in-memory site: a real fetch function, no network, no mocks.'''

import time
from collections import Counter
from dataclasses import replace

from caroler.config import Config, CrawlSettings
from caroler.crawl import crawl, same_hosts
from caroler.frontier import Politeness
from caroler.model import Outcome, Request, Response, Result
from caroler.store import SqliteStore

FAST = Config(crawl=CrawlSettings(concurrency=2, state=None), politeness=Politeness(delay=0, concurrency=2))


def cfg(**crawl_settings):
    return replace(FAST, crawl=replace(FAST.crawl, **crawl_settings))


def html(*hrefs):
    return ''.join(f'<a href="{h}">x</a>' for h in hrefs).encode()


SITE = {
    'http://a.test/': (200, html('/one', '/two', '/missing', 'http://elsewhere.test/', '/boom')),
    'http://a.test/one': (200, html('/two', '/')),
    'http://a.test/two': (200, html()),
    'http://a.test/boom': (500, b''),
}


def site_fetcher(site, log):
    '''Serves `site`: {url: (status, body)}; for 3xx, body is the Location. Unknown URLs are 404.'''
    async def fetch(request):
        log.append(request.url)
        if request.url == 'http://a.test/explode':
            raise ConnectionError('reset')
        status, body = site.get(request.url, (404, b''))
        headers = {'content-type': 'text/html'}
        if 300 <= status < 400:
            headers['location'], body = body, b''
        return Response(request, status, headers, body, request.url, 'site')
    return fetch


async def test_crawl_follows_scope_and_records_outcomes():
    fetched = []
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(SITE, fetched), config=FAST)
    assert sorted(fetched) == ['http://a.test/', 'http://a.test/boom', 'http://a.test/missing',
                               'http://a.test/one', 'http://a.test/two']  # each once, elsewhere.test out of scope
    assert outcomes == {Outcome.DONE: 3, Outcome.GONE: 1, Outcome.FAILED: 1}


async def test_fetch_exception_is_a_failed_outcome():
    site = {'http://a.test/': (200, html('/explode', '/two')), 'http://a.test/two': (200, b'')}
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(site, []), config=FAST)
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
                           interpret=interpret, act=act, config=FAST)
    assert {i['url'] for i in seen} == {'http://a.test/one', 'http://a.test/two'}  # no links followed
    assert outcomes == {Outcome.DONE: 1, Outcome.FAILED: 1}


async def test_resume_fetches_only_unfinished(tmp_path):
    config = cfg(state=str(tmp_path / 'frontier.sqlite3'))
    root = Request('http://a.test/')
    one = Request('http://a.test/one', depth=1, parent=root.id)
    # A previous run fetched the root and queued /one, then died
    async with SqliteStore(config.crawl.state) as store:
        await store.add([root, one])
        await store.complete(root.id, Outcome.DONE)

    fetched = []
    outcomes = await crawl([root], fetch=site_fetcher(SITE, fetched), config=config)
    assert sorted(fetched) == ['http://a.test/one', 'http://a.test/two']
    assert outcomes == {Outcome.DONE: 2}

    fetched.clear()
    assert await crawl([root], fetch=site_fetcher(SITE, fetched), config=config) == {}
    assert fetched == []


async def test_politeness_delay_is_honored():
    '''Real waiting, kept short: three requests to one host at 0.05s spacing.'''
    starts = []

    async def fetch(request):
        starts.append(time.monotonic())
        return Response(request, 200, {}, b'', request.url, 'site')

    await crawl(['http://a.test/1', 'http://a.test/2', 'http://a.test/3'], fetch=fetch,
                config=replace(FAST, politeness=Politeness(delay=0.05)))
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(gaps) == 2 and min(gaps) >= 0.045


# Limits

async def test_max_requests_leaves_the_rest_for_the_next_run(tmp_path):
    config = cfg(max_requests=2, concurrency=1, state=str(tmp_path / 'f.sqlite3'))
    fetched = []
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(SITE, fetched), config=config)
    assert len(fetched) == 2
    # Released: / then /one. Left pending: /two, /missing, /boom (elsewhere.test is out of scope)
    assert outcomes == {Outcome.DONE: 2, Outcome.LIMIT: 3}
    # Next runs carry on from the state file, two requests at a time, without re-fetching
    while outcomes.get(Outcome.LIMIT):
        outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(SITE, fetched), config=config)
    assert sorted(fetched) == ['http://a.test/', 'http://a.test/boom', 'http://a.test/missing',
                               'http://a.test/one', 'http://a.test/two']


async def test_max_depth():
    fetched = []
    site = {'http://a.test/': (200, html('/d1')), 'http://a.test/d1': (200, html('/d2')),
            'http://a.test/d2': (200, html('/d3'))}
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(site, fetched), config=cfg(max_depth=1))
    assert sorted(fetched) == ['http://a.test/', 'http://a.test/d1']
    assert outcomes == {Outcome.DONE: 2}


# Redirects

async def test_redirect_to_seen_page_is_not_refetched():
    for seeds in (['http://a.test/', 'http://a.test/moved'], ['http://a.test/moved', 'http://a.test/']):
        fetched = []
        site = {'http://a.test/': (200, b''), 'http://a.test/moved': (301, '/')}
        outcomes = await crawl(seeds, fetch=site_fetcher(site, fetched), config=cfg(concurrency=1))
        assert sorted(fetched) == ['http://a.test/', 'http://a.test/moved'], seeds
        assert outcomes == {Outcome.DONE: 1, Outcome.REDIRECTED: 1}


async def test_redirect_target_follows_scope():
    fetched = []
    site = {'http://a.test/': (200, html('/out', '/in')),
            'http://a.test/out': (302, 'http://elsewhere.test/'),
            'http://a.test/in': (307, 'http://www.a.test/landing'),  # www. counts as the same site
            'http://www.a.test/landing': (200, b'')}
    outcomes = await crawl(['http://a.test/'], fetch=site_fetcher(site, fetched), config=FAST)
    assert 'http://elsewhere.test/' not in fetched
    assert 'http://www.a.test/landing' in fetched
    assert outcomes == {Outcome.DONE: 2, Outcome.REDIRECTED: 2}


async def test_redirect_loops_and_chains_end():
    site = {'http://a.test/a': (302, '/b'), 'http://a.test/b': (302, '/a')}  # loop: dedup ends it
    outcomes = await crawl(['http://a.test/a'], fetch=site_fetcher(site, []), config=FAST)
    assert outcomes == {Outcome.REDIRECTED: 2}

    site = {f'http://a.test/{i}': (302, f'/{i + 1}') for i in range(10)}  # endless fresh URLs: hop cap ends it
    outcomes = await crawl(['http://a.test/0'], fetch=site_fetcher(site, []), config=cfg(max_redirects=3))
    assert outcomes == {Outcome.REDIRECTED: 3, Outcome.FAILED: 1}


async def test_redirect_without_usable_location_fails():
    site = {'http://a.test/': (302, ''), 'http://a.test/x': (302, 'mailto:a@b.c')}
    outcomes = await crawl(['http://a.test/', 'http://a.test/x'], fetch=site_fetcher(site, []), config=FAST)
    assert outcomes == {Outcome.FAILED: 2}


async def test_redirect_switches_to_get_except_307_308():
    methods = {}

    async def fetch(request):
        methods[request.url] = request.method
        location = {'http://a.test/303': '/after303', 'http://a.test/308': '/after308'}.get(request.url)
        status = int(request.url.rsplit('/', 1)[1]) if location else 200
        return Response(request, status, {'location': location} if location else {}, b'', request.url, 'site')

    await crawl([Request('http://a.test/303', method='POST'), Request('http://a.test/308', method='POST')],
                fetch=fetch, config=FAST)
    assert methods['http://a.test/after303'] == 'GET'
    assert methods['http://a.test/after308'] == 'POST'


def test_same_hosts_ignores_www():
    in_scope = same_hosts([Request('http://www.a.test/')])
    assert in_scope(Request('http://a.test/x')) and in_scope(Request('https://www.a.test/'))
    assert not in_scope(Request('http://b.a.test/'))


# Plugins through a crawl

async def test_crawl_with_plugins():
    from caroler.dispatch import dispatch, load_plugins
    head = ('<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
            '<link rel="https://api.w.org/" href="http://a.test/wp-json/">'
            '<script type="application/ld+json">{"@type": "BlogPosting"}</script>')
    api = 'http://a.test/wp-json/wp/v2/posts?per_page=100'
    site = {
        'http://a.test/': ('text/html', f'<head>{head}</head><a href="/p1">1</a><a href="/p2">2</a>'),
        'http://a.test/p1': ('text/html', f'<head>{head}</head>'),
        'http://a.test/p2': ('text/html', f'<head>{head}</head>'),
        'http://a.test/feed.xml': ('application/rss+xml', '<rss version="2.0"><channel><title>F</title>'
                                   '<item><link>http://a.test/p3</link></item></channel></rss>'),
        'http://a.test/p3': ('text/html', ''),
        api: ('application/json', '[{"id": 7, "link": "http://a.test/p1"}]'),
    }
    fetched, items = [], []

    async def fetch(request):
        fetched.append(request.url)
        media_type, body = site[request.url]
        return Response(request, 200, {'content-type': media_type}, body.encode(), request.url, 'site')

    async def act(result):
        items.extend(result.items)

    interpret = dispatch(*load_plugins('links', 'jsonld', 'feeds', 'wordpress'))
    outcomes = await crawl(['http://a.test/'], fetch=fetch, interpret=interpret, act=act,
                           config=replace(FAST, politeness=Politeness(delay=0, concurrency=1)))
    assert outcomes == {Outcome.DONE: 6}
    assert sorted(fetched) == sorted(site)  # each fetched once, though every page points at the feed and API
    assert set(fetched[1:3]) == {'http://a.test/feed.xml', api}  # shortcuts jump the queue
    kinds = Counter(i['kind'] for i in items)
    assert kinds == {'jsonld': 3, 'feed': 1, 'feed_entry': 1, 'wp_post': 1}
