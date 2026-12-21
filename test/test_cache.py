'''RFC 9111 caching over a fake origin: real hishel storage in tmp_path, a plain function as the network.'''

import pytest

from caroler.cache import cached, open_storage
from caroler.model import Request, Response


class Origin:
    '''A tiny origin server: one resource per URL, with an ETag, honoring If-None-Match.'''

    def __init__(self, cache_control='no-cache'):
        self.cache_control = cache_control
        self.version = 1
        self.sent = []  # the requests that reached the origin

    async def fetch(self, request):
        self.sent.append(request)
        etag = f'"v{self.version}"'
        headers = {'etag': etag, 'cache-control': self.cache_control, 'content-type': 'text/html'}
        if request.headers.get('if-none-match') == etag:
            return Response(request, 304, headers, b'', request.url, 'origin')
        return Response(request, 200, headers, f'version {self.version}'.encode(), request.url, 'origin')


@pytest.fixture
async def storage(tmp_path):
    store = open_storage(tmp_path / 'cache.sqlite3')
    yield store
    await store.close()


async def test_revalidates_with_etag(storage):
    origin = Origin('no-cache')  # may store, must revalidate every time
    fetch = cached(origin.fetch, storage)

    first = await fetch(Request('http://a.test/'))
    assert (first.status, first.body, first.from_cache, first.revalidated) == (200, b'version 1', False, False)
    assert first.fetcher == 'origin'

    second = await fetch(Request('http://a.test/'))
    assert origin.sent[-1].headers.get('if-none-match') == '"v1"'  # a conditional request went out
    assert (second.status, second.body, second.from_cache, second.revalidated) == (200, b'version 1', True, True)

    origin.version = 2
    third = await fetch(Request('http://a.test/'))
    assert (third.status, third.body, third.from_cache) == (200, b'version 2', False)


async def test_fresh_response_needs_no_request(storage):
    origin = Origin('max-age=3600')
    fetch = cached(origin.fetch, storage)
    await fetch(Request('http://a.test/'))
    again = await fetch(Request('http://a.test/'))
    assert len(origin.sent) == 1
    assert (again.body, again.from_cache, again.revalidated, again.fetcher) == (b'version 1', True, False, 'cache')


async def test_no_store_is_never_cached(storage):
    origin = Origin('no-store')
    fetch = cached(origin.fetch, storage)
    await fetch(Request('http://a.test/'))
    again = await fetch(Request('http://a.test/'))
    assert len(origin.sent) == 2 and not again.from_cache
    assert 'if-none-match' not in origin.sent[-1].headers


async def test_cache_survives_reopening(tmp_path):
    origin = Origin('no-cache')
    path = tmp_path / 'cache.sqlite3'
    store = open_storage(path)
    await cached(origin.fetch, store)(Request('http://a.test/'))
    await store.close()
    store = open_storage(path)
    again = await cached(origin.fetch, store)(Request('http://a.test/'))
    await store.close()
    assert again.from_cache and again.revalidated  # a later crawl revalidates instead of refetching
