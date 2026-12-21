# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
#
# The XML handler and entity-rejecting parser are adapted from crawlee-python,
# src/crawlee/_utils/sitemap.py (Apache-2.0, Copyright Apify Technologies s.r.o.).
# Changes: items are plain dicts with lastmod kept as the original string; the parser runs over a complete
# body rather than a stream of chunks. Gzip and plain-text sitemap handling here are Caroler's own.
'''
Sitemaps (https://www.sitemaps.org/protocol.html): read them, and find them in robots.txt.

- robots: `Sitemap:` lines in robots.txt (which the crawl passes through interpret) are queued as
  sitemaps, ahead of ordinary pages (priority SITEMAP_PRIORITY).
- parse: anything queued as a sitemap (meta['sitemap']), or XML with a <urlset>/<sitemapindex> root,
  is read as one. Each <url> yields a 'sitemap_url' item and a request for the page; each child
  sitemap of an index is queued as a sitemap. XML, gzip (by magic bytes) and plain-text sitemaps
  (one URL per line) are handled.

Depth: sitemaps are navigation, not content, so a sitemap keeps the depth of what pointed to it
(robots.txt counts as depth 0); the pages it lists are one deeper.
'''

import io
import zlib
from contextlib import suppress
from xml.sax import SAXException
from xml.sax.expatreader import ExpatParser
from xml.sax.handler import ContentHandler

import structlog

from caroler.dispatch import Plugin, Rule
from caroler.match import Match, content_type, path
from caroler.model import Request, Result

logger = structlog.get_logger('caroler')

SITEMAP_PRIORITY = 10
MAX_SITEMAP_SIZE = 50 * 1024 * 1024  # bytes after decompression, per the protocol; beyond that is cut off
VALID_CHANGE_FREQS = {'always', 'hourly', 'daily', 'weekly', 'monthly', 'yearly', 'never'}
SITEMAP_NAMESPACES = frozenset({
    'http://www.sitemaps.org/schemas/sitemap/0.9',
    'https://www.sitemaps.org/schemas/sitemap/0.9',
    'http://www.google.com/schemas/sitemap/0.9',
    'http://www.google.com/schemas/sitemap/0.84',
})
_ROOTS = (b'<urlset', b'<sitemapindex', b':urlset', b':sitemapindex')


class _SitemapHandler(ContentHandler):
    '''Collects <url> entries and child <sitemap> locations, ignoring tags of other namespaces (extensions).'''

    def __init__(self):
        super().__init__()
        self.root = None
        self._sitemap_prefixes = set()  # prefixes bound to a sitemap namespace, e.g. ns0 in <ns0:urlset xmlns:ns0=…>
        self._unprefixed_are_sitemap = True
        self._tag = None
        self._buffer = []
        self._url = {}
        self.urls = []
        self.sitemaps = []

    def _sitemap_tag(self, name):
        '''The local name of a sitemap-protocol tag, or None for another namespace's tag.'''
        prefix, _, local = name.rpartition(':')
        if not prefix:
            return local if self._unprefixed_are_sitemap else None
        return local if prefix in self._sitemap_prefixes else None

    def startElement(self, name, attrs):
        for attribute, value in attrs.items():
            if attribute.startswith('xmlns:') and value.strip() in SITEMAP_NAMESPACES:
                self._sitemap_prefixes.add(attribute.removeprefix('xmlns:'))
        tag = self._sitemap_tag(name)
        if self.root is None and tag in ('urlset', 'sitemapindex'):
            self.root = tag
            # Under a prefixed root, unprefixed tags are in the default namespace, which may be an extension's
            default = attrs.get('xmlns')
            if ':' in name and default:
                self._unprefixed_are_sitemap = default.strip() in SITEMAP_NAMESPACES
        if tag in ('loc', 'lastmod', 'changefreq', 'priority'):
            self._tag = tag
            self._buffer = []

    def characters(self, content):
        if self._tag:  # expat splits text into many callbacks; joined at the end tag
            self._buffer.append(content)

    def endElement(self, name):
        tag = self._sitemap_tag(name)
        if tag is not None and tag == self._tag:
            text = ''.join(self._buffer).strip()
            if tag == 'loc' and text:
                if self.root == 'sitemapindex':
                    self.sitemaps.append(text)
                else:
                    self._url['loc'] = text
            elif tag == 'lastmod' and text:
                self._url['lastmod'] = text
            elif tag == 'priority' and text:
                with suppress(ValueError):
                    self._url['priority'] = float(text)
            elif tag == 'changefreq' and text in VALID_CHANGE_FREQS:
                self._url['changefreq'] = text
            self._tag = None
        if tag == 'url':
            if 'loc' in self._url:
                self.urls.append(self._url)
            self._url = {}


class _NoEntitiesParser(ExpatParser):
    '''Sitemaps never declare entities, and an internal entity can expand a few KB into many MB.'''

    def reset(self):
        super().reset()
        self._parser.EntityDeclHandler = self._reject_entity

    def _reject_entity(self, name, *_):
        raise SAXException(f'Entity declarations are not allowed in sitemaps (found {name!r})')


def parse_xml_sitemap(body: bytes) -> tuple[list[dict], list[str]]:
    '''(url entries, child sitemap URLs). On malformed XML, whatever parsed before the error, logged.'''
    handler = _SitemapHandler()
    parser = _NoEntitiesParser()
    parser.setContentHandler(handler)
    try:
        parser.feed(body)
        parser.close()
    except (SAXException, ValueError) as e:
        logger.info('sitemap XML error; keeping entries parsed so far', error=str(e))
    return handler.urls, handler.sitemaps


def gunzip(body: bytes, limit: int = MAX_SITEMAP_SIZE) -> bytes:
    '''Decompress gzip, stopping at `limit` bytes of output (guards against decompression bombs).'''
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    return inflater.decompress(body, limit)


def sitemap_body(response) -> bytes:
    body = response.body
    if body[:2] == b'\x1f\x8b':  # gzip magic: .xml.gz served as application/gzip, not decoded in transit
        try:
            body = gunzip(body)
        except zlib.error as e:
            logger.info('bad gzip sitemap', error=str(e))
            return b''
    return body[:MAX_SITEMAP_SIZE]


def looks_like_xml_sitemap(body: bytes) -> bool:
    return any(root in body[:2048] for root in _ROOTS)


async def queue_from_robots(response):
    '''Sitemap: lines in robots.txt (any group; they apply to every agent).'''
    request = response.request
    links = []
    for line in io.StringIO(response.body.decode('utf-8', errors='replace')):
        field, _, value = line.partition(':')
        if field.strip().lower() == 'sitemap' and value.strip():
            with suppress(ValueError):  # untrusted content
                links.append(Request(value.strip(), priority=SITEMAP_PRIORITY, depth=request.depth,
                                     parent=request.id, meta={'sitemap': True}))
    return Result(request, links=tuple(links))


async def read_sitemap(response):
    request = response.request
    body = sitemap_body(response)
    if looks_like_xml_sitemap(body):
        entries, children = parse_xml_sitemap(body)
    elif body.lstrip()[:1] != b'<':  # plain text: one URL per line
        entries = [{'loc': line.strip()} for line in body.decode('utf-8', errors='replace').splitlines()
                   if line.strip()]
        children = []
    else:
        return Result(request)  # some other markup (an HTML error page, a feed): not ours
    items, links = [], []
    for entry in entries:
        try:
            page = Request(entry['loc'], depth=request.depth + 1, parent=request.id)
        except ValueError:
            continue  # sitemap URLs must be absolute http(s)
        links.append(page)
        items.append({'kind': 'sitemap_url', 'sitemap': request.url, 'url': page.url,
                      **{k: entry.get(k) for k in ('lastmod', 'changefreq', 'priority')}})
    for child in children:
        with suppress(ValueError):
            links.append(Request(child, priority=SITEMAP_PRIORITY, depth=request.depth, parent=request.id,
                                 meta={'sitemap': True}))
    return Result(request, items=tuple(items), links=tuple(links))


def _queued_as_sitemap(response):
    return response.request.meta.get('sitemap', False)


def _xml_sitemap(response):
    return looks_like_xml_sitemap(sitemap_body(response))


is_sitemap = Match(_queued_as_sitemap) | (content_type('application/xml', 'text/xml') & Match(_xml_sitemap))

plugin = Plugin('sitemaps', [Rule(path('/robots.txt'), queue_from_robots, name='robots'),
                             Rule(is_sitemap, read_sitemap, name='parse')],
                description='Find sitemaps in robots.txt and queue the pages they list')
