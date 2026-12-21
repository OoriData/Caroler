# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
RSS and Atom feeds: find them from HTML pages, and read them when fetched.

- discover: <link rel="alternate" type="application/rss+xml|atom+xml" href=…> on an HTML page queues the feed,
  ahead of ordinary links (priority FEED_PRIORITY), since a feed lists a site's content directly.
- parse: a feed response yields a 'feed' item, a 'feed_entry' item per entry, and each entry's link
  as a request. Feeds are recognized by media type, or by sniffing generic XML for an rss/feed/RDF root.

JSON Feed isn't handled: feedparser 6.0 doesn't parse it.
'''

import asyncio
from urllib.parse import urljoin

import feedparser

from caroler.dispatch import Plugin, Rule
from caroler.match import Match, content_type, css
from caroler.model import Request, Result

FEED_PRIORITY = 10
FEED_TYPES = ('application/rss+xml', 'application/atom+xml', 'application/rdf+xml')
DISCOVERY = ', '.join(f'link[rel~="alternate" i][type="{t}" i][href]' for t in FEED_TYPES)
_ROOTS = (b'<rss', b'<feed', b'<rdf:RDF')


def looks_like_feed(response) -> bool:
    '''Sniff the start of a generic-XML body for a feed root element.'''
    head = response.body[:1024]
    return any(root in head for root in _ROOTS)


async def discover_feeds(response):
    request = response.request
    links = []
    for node in response.tree.css(DISCOVERY):
        try:
            links.append(Request(urljoin(response.final_url, node.attributes['href'] or ''),
                                 priority=FEED_PRIORITY, depth=request.depth + 1, parent=request.id))
        except ValueError:
            continue  # untrusted page content
    return Result(request, links=tuple(links))


async def parse_feed(response):
    request = response.request
    # Always bytes: feedparser treats a str as a URL or file name to open
    parsed = await asyncio.to_thread(feedparser.parse, bytes(response.body),
                                     response_headers={'content-type': response.headers.get('content-type', '')})
    if not parsed.version:  # not a feed after all
        return Result(request)
    # Plain dict.get: feedparser's own .get() maps legacy key aliases, with deprecation warnings
    feed = parsed.feed
    items = [{'kind': 'feed', 'url': request.url, 'format': parsed.version, 'title': dict.get(feed, 'title'),
              'link': dict.get(feed, 'link'), 'updated': dict.get(feed, 'updated')}]
    links = []
    for entry in parsed.entries:
        item = {'kind': 'feed_entry', 'feed': request.url,
                **{key: dict.get(entry, key) for key in ('id', 'title', 'link', 'published', 'updated', 'summary')}}
        items.append(item)
        # Only absolute links: feedparser resolves Atom's xml:base itself, and takes an RSS <guid> as the
        # permalink by default, so a relative "link" is usually a non-URL guid rather than a page
        if item['link']:
            try:
                links.append(Request(item['link'], depth=request.depth + 1, parent=request.id))
            except ValueError:
                continue
    return Result(request, items=tuple(items), links=tuple(links))


is_feed = content_type(*FEED_TYPES) | (content_type('application/xml', 'text/xml') & Match(looks_like_feed))

plugin = Plugin('feeds', [Rule(css(DISCOVERY), discover_feeds, name='discover'),
                          Rule(is_feed, parse_feed, name='parse')],
                description='Discover RSS/Atom feeds from HTML pages, and read their entries')
