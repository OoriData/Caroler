# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
WordPress: an example of content-based specialization. Spot a WordPress site from any of its pages,
then read its posts from the REST API as structured items instead of scraping themed HTML.

- detect (content-based): an HTML page whose <link rel="https://api.w.org/"> names the API root, or
  whose <meta name="generator"> says WordPress, queues the posts endpoint. Every page of the site
  queues the same URL, and the frontier deduplicates it, so it's fetched once.
- posts (URL-based): a posts endpoint response yields a 'wp_post' item per post, and follows the
  `Link: <…>; rel="next"` header through the remaining pages (at the same depth: paging isn't a link hop).

Handles both API root forms: pretty permalinks (/wp-json/) and plain ones (/?rest_route=/).
'''

import json
import re
from urllib.parse import urljoin

from caroler.dispatch import Plugin, Rule
from caroler.match import content_type, generator, is_html, link_rel, url_re
from caroler.model import Request, Result

API_PRIORITY = 10
PAGE_SIZE = 100  # the API's maximum per_page
API_REL = 'https://api.w.org/'
_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


def posts_url(api_root: str) -> str:
    '''The first page of the posts endpoint, from the API root URL.'''
    if 'rest_route=' in api_root:  # plain permalinks: https://site/?rest_route=/
        return f'{api_root.rstrip("/")}/wp/v2/posts&per_page={PAGE_SIZE}'
    return urljoin(api_root if api_root.endswith('/') else api_root + '/', f'wp/v2/posts?per_page={PAGE_SIZE}')


async def queue_posts(response):
    request = response.request
    node = response.tree.css_first(f'link[rel~="{API_REL}" i][href]')
    href = (node.attributes['href'] or '') if node else '/wp-json/'  # generator-only: assume the usual root
    root = urljoin(response.final_url, href)
    try:
        api = Request(posts_url(root), priority=API_PRIORITY, depth=request.depth + 1, parent=request.id)
    except ValueError:  # untrusted href
        return Result(request)
    return Result(request, links=(api,))


async def read_posts(response):
    request = response.request
    posts = json.loads(response.body)
    if not isinstance(posts, list):  # an API error object, e.g. {"code": "rest_no_route", …}
        return Result(request)
    items = tuple({'kind': 'wp_post', 'id': p.get('id'), 'url': p.get('link'),
                   'title': (p.get('title') or {}).get('rendered'), 'date_gmt': p.get('date_gmt'),
                   'modified_gmt': p.get('modified_gmt'), 'excerpt': (p.get('excerpt') or {}).get('rendered'),
                   'content': (p.get('content') or {}).get('rendered')}
                  for p in posts if isinstance(p, dict))
    links = ()
    if match := _NEXT.search(response.headers.get('link', '')):
        try:
            links = (Request(urljoin(response.final_url, match[1]), priority=request.priority, depth=request.depth,
                             parent=request.id),)
        except ValueError:
            pass
    return Result(request, items=items, links=links)


is_wordpress = is_html & (link_rel(API_REL) | generator('WordPress'))
is_posts_endpoint = url_re(r'/wp-json/wp/v2/posts|[?&]rest_route=/wp/v2/posts') & content_type('application/json')

plugin = Plugin('wordpress', [Rule(is_wordpress, queue_posts, name='detect'),
                              Rule(is_posts_endpoint, read_posts, name='posts')],
                description='Read WordPress sites through their REST API')
