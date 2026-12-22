'''The aiohttp fetcher against a local aiohttp.web server (unowned code, so integration).'''

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web

from caroler.config import Config, CrawlSettings, HttpSettings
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


async def tagged(request):
    if request.headers.get('If-None-Match') == '"v1"':
        return web.Response(status=304, headers={'ETag': '"v1"'})
    return web.Response(text='<p>tagged</p>', content_type='text/html',
                        headers={'ETag': '"v1"', 'Cache-Control': 'no-cache'})


async def article(request):
    return web.Response(text='<script type="application/ld+json">{"@type": "Article", "headline": "Hi"}</script>',
                        content_type='text/html')


async def robots(request):
    return web.Response(text='User-agent: *\nDisallow: /big\n')


@pytest.fixture
async def server():
    app = web.Application()
    app.add_routes([web.get('/', page), web.get('/big', big), web.get('/moved', moved), web.get('/tagged', tagged),
                    web.get('/article', article)])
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
    config = replace(Config(), crawl=CrawlSettings(state=str(tmp_path / 'f.sqlite3')), politeness=Politeness(delay=0),
                     http=HttpSettings(cache=str(tmp_path / 'cache.sqlite3')))
    outcomes = await crawl([server + '/'], config=config)
    assert outcomes == {Outcome.DONE: 2, Outcome.REDIRECTED: 1}  # /moved points back at /, already done


async def test_recrawl_revalidates_over_http(server, tmp_path):
    cache = HttpSettings(cache=str(tmp_path / 'cache.sqlite3'))
    config = replace(Config(), crawl=CrawlSettings(state=None), politeness=Politeness(delay=0), http=cache)
    assert await crawl([server + '/tagged'], config=config) == {Outcome.DONE: 1}
    assert await crawl([server + '/tagged'], config=config) == {Outcome.UNCHANGED: 1}  # 304 from the server


async def test_robots_over_http(tmp_path):
    app = web.Application()
    app.add_routes([web.get('/', page), web.get('/big', big), web.get('/moved', moved), web.get('/robots.txt', robots)])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    base = f'http://127.0.0.1:{runner.addresses[0][1]}'
    try:
        config = replace(Config(), crawl=CrawlSettings(state=None), politeness=Politeness(delay=0),
                         http=HttpSettings(cache=None))
        outcomes = await crawl([base + '/'], config=config)
    finally:
        await runner.cleanup()
    assert outcomes == {Outcome.DONE: 1, Outcome.DISALLOWED: 1, Outcome.REDIRECTED: 1}


@pytest.mark.parametrize('dashboard', [False, True])
async def test_cli_writes_items_as_json_lines(server, tmp_path, dashboard):
    caroler = Path(sys.executable).parent / 'caroler'
    args = ['crawl', server + '/article', '--plugins=links,jsonld'] + (['--dashboard'] if dashboard else [])
    proc = await asyncio.create_subprocess_exec(caroler, *args, cwd=tmp_path, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    assert proc.returncode == 0, err.decode()
    assert [json.loads(line) for line in out.decode().splitlines()] == [
        {'kind': 'jsonld', 'url': server + '/article', 'type': 'Article',
         'data': {'@type': 'Article', 'headline': 'Hi'}}]
    assert ('1 finished' if dashboard else 'crawl stats') in err.decode()
    assert (tmp_path / '.caroler' / 'frontier.sqlite3').exists()  # resumable by default, from the working dir
