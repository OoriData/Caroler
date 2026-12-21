# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''Link discovery from HTML, and the default interpret stage built on it.'''

from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from caroler.model import Request, Response, Result
from caroler.url import normalize


def extract_links(html: bytes | str, base_url: str) -> list[str]:
    '''
    Absolute, normalized http(s) URLs from <a>/<area> hrefs, in document order, without duplicates.
    Honors <base href>. Hrefs that don't resolve to http(s) (mailto:, javascript:, junk) are dropped.
    '''
    tree = LexborHTMLParser(html, encoding=True)  # bytes: detect charset from BOM / <meta>
    base = tree.css_first('base[href]')
    if base:
        base_url = urljoin(base_url, base.attributes['href'] or '')
    found = {}
    for node in tree.css('a[href], area[href]'):
        try:
            found[normalize(urljoin(base_url, node.attributes['href'] or ''))] = None
        except ValueError:
            continue  # untrusted page content; skip what isn't a usable URL
    return list(found)


async def interpret_links(response: Response) -> Result:
    '''Default interpret stage: an HTML page's links become requests one level deeper.'''
    request = response.request
    if 'html' not in response.headers.get('content-type', ''):
        return Result(request)
    links = tuple(Request(url, depth=request.depth + 1, parent=request.id)
                  for url in extract_links(response.body, response.final_url))
    return Result(request, links=links)
