import gzip

from caroler.dispatch import dispatch
from caroler.model import Request
from caroler.plugins import sitemaps
from caroler.plugins.sitemaps import gunzip, parse_xml_sitemap

URLSET = b'''<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
  <url><loc> https://a.test/one </loc><lastmod>2024-05-01</lastmod><changefreq>weekly</changefreq>
       <priority>0.8</priority><image:image><image:loc>https://a.test/i.png</image:loc></image:image></url>
  <url><loc>https://a.test/two</loc><changefreq>sometimes</changefreq><priority>high</priority></url>
  <url><loc>mailto:x@a.test</loc></url>
  <url><lastmod>2024-01-01</lastmod></url>
</urlset>'''

INDEX = b'''<?xml version="1.0"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://a.test/sitemap-posts.xml.gz</loc></sitemap>
  <sitemap><loc>https://a.test/sitemap-pages.xml</loc></sitemap>
</sitemapindex>'''


def test_parse_urlset_ignores_extension_tags():
    urls, children = parse_xml_sitemap(URLSET)
    assert children == []
    assert urls[0] == {'loc': 'https://a.test/one', 'lastmod': '2024-05-01', 'changefreq': 'weekly', 'priority': 0.8}
    assert urls[1] == {'loc': 'https://a.test/two'}  # invalid changefreq / priority dropped
    assert len(urls) == 3  # the <url> without <loc> is skipped


def test_parse_prefixed_namespace():
    body = (b'<ns0:urlset xmlns:ns0="http://www.sitemaps.org/schemas/sitemap/0.9">'
            b'<ns0:url><ns0:loc>https://a.test/p</ns0:loc></ns0:url></ns0:urlset>')
    assert parse_xml_sitemap(body) == ([{'loc': 'https://a.test/p'}], [])


def test_entity_declarations_rejected():
    bomb = (b'<?xml version="1.0"?><!DOCTYPE u [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://a.test/&b;</loc></url>'
            b'</urlset>')
    assert parse_xml_sitemap(bomb) == ([], [])


def test_malformed_keeps_what_parsed():
    body = URLSET.replace(b'</urlset>', b'<url><loc>https://a.test/late</loc></url><broken')
    urls, _ = parse_xml_sitemap(body)
    assert [u['loc'] for u in urls][-1] == 'https://a.test/late'


def test_gunzip_limit():
    assert gunzip(gzip.compress(b'x' * 10_000), limit=100) == b'x' * 100


async def test_read_urlset_through_dispatch(resp):
    request = Request('https://a.test/sitemap.xml', depth=1, meta={'sitemap': True})
    result = await dispatch(sitemaps.plugin)(resp(request.url, URLSET, 'application/xml', request=request))
    assert [link.url for link in result.links] == ['https://a.test/one', 'https://a.test/two']
    assert {link.depth for link in result.links} == {2}
    assert result.items[0] == {'kind': 'sitemap_url', 'sitemap': request.url, 'url': 'https://a.test/one',
                               'lastmod': '2024-05-01', 'changefreq': 'weekly', 'priority': 0.8}


async def test_index_queues_child_sitemaps_at_same_depth(resp):
    request = Request('https://a.test/sitemap_index.xml', depth=1)
    result = await dispatch(sitemaps.plugin)(resp(request.url, INDEX, 'text/xml', request=request))  # sniffed
    assert [(link.url, link.depth, link.priority, link.meta) for link in result.links] == [
        ('https://a.test/sitemap-posts.xml.gz', 1, sitemaps.SITEMAP_PRIORITY, {'sitemap': True}),
        ('https://a.test/sitemap-pages.xml', 1, sitemaps.SITEMAP_PRIORITY, {'sitemap': True})]
    assert result.items == ()


async def test_gzipped_and_plain_text(resp):
    gz = Request('https://a.test/s.xml.gz', meta={'sitemap': True})
    result = await dispatch(sitemaps.plugin)(resp(gz.url, gzip.compress(URLSET), 'application/gzip', request=gz))
    assert len(result.links) == 2
    txt = Request('https://a.test/s.txt', meta={'sitemap': True})
    result = await dispatch(sitemaps.plugin)(resp(txt.url, 'https://a.test/a\n\n  https://a.test/b \nnot a url\n',
                                                  'text/plain', request=txt))
    assert [link.url for link in result.links] == ['https://a.test/a', 'https://a.test/b']


async def test_queued_sitemap_that_is_html_yields_nothing(resp):
    request = Request('https://a.test/sitemap.xml', meta={'sitemap': True})
    result = await dispatch(sitemaps.plugin)(resp(request.url, '<html>Not found</html>', request=request))
    assert result.items == () and result.links == ()


async def test_sitemaps_from_robots(resp):
    body = 'User-agent: *\nDisallow: /x\nSitemap: https://a.test/sitemap.xml\nsitemap:https://a.test/news.xml\n'
    result = await dispatch(sitemaps.plugin)(resp('https://a.test/robots.txt', body, 'text/plain'))
    assert [(link.url, link.meta, link.depth) for link in result.links] == [
        ('https://a.test/sitemap.xml', {'sitemap': True}, 0), ('https://a.test/news.xml', {'sitemap': True}, 0)]
