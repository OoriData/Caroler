'''Built-in plugins, each driven through dispatch() the way a crawl uses them.'''

import json

from caroler.dispatch import dispatch
from caroler.model import Request
from caroler.plugins import feeds, jsonld, links, wordpress
from caroler.plugins.wordpress import posts_url

# JSON-LD

JSONLD_PAGE = '''<html><head>
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Article", "headline": "H"}</script>
<script type="application/LD+JSON">[{"@type": "Person", "name": "P"}, 7]</script>
<script type="application/ld+json">{"@context": "https://schema.org",
  "@graph": [{"@type": "WebSite", "name": "S"}, {"@type": "Organization", "name": "O"}]}</script>
<script type="application/ld+json">{not json</script>
<script>{"@type": "NotJsonLd"}</script>
</head></html>'''


async def test_jsonld(resp):
    result = await dispatch(jsonld.plugin)(resp('http://a.test/', JSONLD_PAGE))
    assert [(i['kind'], i['type']) for i in result.items] == [
        ('jsonld', 'Article'), ('jsonld', 'Person'), ('jsonld', 'WebSite'), ('jsonld', 'Organization')]
    assert result.items[0]['data']['headline'] == 'H'
    assert result.items[0]['url'] == 'http://a.test/'


async def test_jsonld_ignores_pages_without_it(resp):
    assert (await dispatch(jsonld.plugin)(resp('http://a.test/', '<p>hi</p>'))).items == ()

# Feeds

FEED_PAGE = '''<head>
<link rel="alternate" type="application/rss+xml" href="/feed.xml">
<link rel="alternate" type="application/atom+xml" href="https://a.test/atom">
<link rel="alternate" hreflang="de" href="/de/">
<link rel="alternate" type="application/rss+xml" href="javascript:alert(1)">
</head><body><a href="/about">about</a></body>'''

RSS = b'''<?xml version="1.0"?><rss version="2.0"><channel><title>Blog</title><link>http://a.test/</link>
<item><title>One</title><link>http://a.test/posts/1</link><guid>g1</guid>
<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item>
<item><title>No link</title><guid>g2</guid></item>
</channel></rss>'''

ATOM = b'''<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>
<entry><title>E</title><id>urn:e</id><link href="http://a.test/e"/><updated>2024-01-01T00:00:00Z</updated></entry>
</feed>'''


async def test_feed_discovery_queues_feeds_first(resp):
    page = resp('http://a.test/blog/', FEED_PAGE, request=Request('http://a.test/blog/', depth=2))
    result = await dispatch(links.plugin, feeds.plugin)(page)
    by_url = {link.url: link for link in result.links}
    assert set(by_url) == {'http://a.test/feed.xml', 'https://a.test/atom', 'http://a.test/about'}
    assert by_url['http://a.test/feed.xml'].priority == feeds.FEED_PRIORITY
    assert by_url['http://a.test/about'].priority == 0
    assert {link.depth for link in result.links} == {3}


async def test_rss_parse(resp):
    result = await dispatch(feeds.plugin)(resp('http://a.test/feed.xml', RSS, 'application/rss+xml'))
    feed, *entries = result.items
    assert (feed['kind'], feed['format'], feed['title']) == ('feed', 'rss20', 'Blog')
    assert [(e['kind'], e['id'], e['title']) for e in entries] == [('feed_entry', 'g1', 'One'),
                                                                   ('feed_entry', 'g2', 'No link')]
    assert [link.url for link in result.links] == ['http://a.test/posts/1']  # not the non-URL guid 'g2'


async def test_feed_sniffed_from_generic_xml(resp):
    result = await dispatch(feeds.plugin)(resp('http://a.test/atom', ATOM, 'application/xml'))
    assert [i['kind'] for i in result.items] == ['feed', 'feed_entry']
    assert result.items[0]['format'] == 'atom10'
    other_xml = await dispatch(feeds.plugin)(resp('http://a.test/x.xml', b'<?xml version="1.0"?><svg/>',
                                                  'application/xml'))
    assert other_xml.items == ()


async def test_mislabeled_non_feed_yields_nothing(resp):
    result = await dispatch(feeds.plugin)(resp('http://a.test/f', b'<html>oops</html>', 'application/rss+xml'))
    assert result.items == () and result.links == ()

# WordPress

def test_posts_url_forms():
    assert posts_url('https://a.test/wp-json/') == 'https://a.test/wp-json/wp/v2/posts?per_page=100'
    assert posts_url('https://a.test/blog/wp-json') == 'https://a.test/blog/wp-json/wp/v2/posts?per_page=100'
    assert posts_url('https://a.test/?rest_route=/') == 'https://a.test/?rest_route=/wp/v2/posts&per_page=100'


async def test_wordpress_detect(resp):
    wp = dispatch(wordpress.plugin)
    by_link = await wp(resp('https://a.test/p/', '<link rel="https://api.w.org/" href="https://a.test/?rest_route=/">'))
    assert [link.url for link in by_link.links] == ['https://a.test/?rest_route=/wp/v2/posts&per_page=100']
    assert by_link.links[0].priority == wordpress.API_PRIORITY
    by_generator = await wp(resp('https://a.test/p/', '<meta name="generator" content="WordPress 6.9.1">'))
    assert [link.url for link in by_generator.links] == ['https://a.test/wp-json/wp/v2/posts?per_page=100']
    assert (await wp(resp('https://a.test/p/', '<meta name="generator" content="Hugo">'))).links == ()


async def test_wordpress_posts_and_paging(resp):
    url = 'https://a.test/wp-json/wp/v2/posts?per_page=100'
    request = Request(url, priority=10, depth=1)
    posts = [{'id': 1, 'link': 'https://a.test/hello/', 'title': {'rendered': 'Hello'},
              'date_gmt': '2024-01-01T00:00:00', 'content': {'rendered': '<p>Hi</p>'}}, 'junk']
    page1 = resp(url, json.dumps(posts), 'application/json', request=request,
                 headers={'link': '<https://a.test/wp-json/wp/v2/posts?per_page=100&page=2>; rel="next"'})
    result = await dispatch(wordpress.plugin)(page1)
    assert [(i['kind'], i['id'], i['title'], i['content']) for i in result.items] == [
        ('wp_post', 1, 'Hello', '<p>Hi</p>')]
    (nxt,) = result.links
    assert (nxt.url, nxt.depth, nxt.priority) == ('https://a.test/wp-json/wp/v2/posts?per_page=100&page=2', 1, 10)

    last = resp(url, '[]', 'application/json; charset=UTF-8')
    assert (await dispatch(wordpress.plugin)(last)).links == ()
    error = resp(url, '{"code": "rest_no_route"}', 'application/json')
    assert (await dispatch(wordpress.plugin)(error)).items == ()
