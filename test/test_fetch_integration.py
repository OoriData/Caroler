'''The aiohttp fetcher against a local aiohttp.web server (unowned code, so integration).'''

from dataclasses import replace

import pytest
from aiohttp import web

from caroler.config import Config, CrawlSettings
from caroler.crawl import crawl
from caroler.fetch import BodyTooLarge, aiohttp_fetcher, new_session
from caroler.frontier import Politeness
from caroler.model import Outcome, Request

pytestmark = pytest.mark.integration


async def page(request):
    resp = web.Response(text='<a href="/big">big</a><a href="/moved">moved</a>', content_type='text/html')
    resp.headers.add('X-Multi', 'a')
    resp.headers.add('X-Multi', 'b')
    return resp


async def big(request):
    return web.Response(body=b'x' * 5000)


async def moved(request):
    raise web.HTTPFound('/')


@pytest.fixture
async def server():
    app = web.Application()
    app.add_routes([web.get('/', page), web.get('/big', big), web.get('/moved', moved)])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = runner.addresses[0][1]
    yield f'http://127.0.0.1:{port}'
    await runner.cleanup()


async def test_fetch(server):
    async with new_session() as session:
        fetch = aiohttp_fetcher(session, max_body=1000)
        resp = await fetch(Request(server + '/'))
        assert resp.status == 200
        assert resp.headers['x-multi'] == 'a, b'
        assert b'href="/big"' in resp.body
        moved = await fetch(Request(server + '/moved'))  # returned, not followed
        assert (moved.status, moved.headers['location'], moved.final_url) == (302, '/', server + '/moved')
        with pytest.raises(BodyTooLarge):
            await fetch(Request(server + '/big'))


async def test_crawl_with_default_fetcher(server, tmp_path):
    config = replace(Config(), crawl=CrawlSettings(state=str(tmp_path / 'f.sqlite3')), politeness=Politeness(delay=0))
    outcomes = await crawl([server + '/'], config=config)
    assert outcomes == {Outcome.DONE: 2, Outcome.REDIRECTED: 1}  # /moved points back at /, already done
