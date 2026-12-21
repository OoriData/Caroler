# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
JSON-LD: structured data that pages embed in <script type="application/ld+json">.

Each top-level object becomes an item; so does each member of an @graph, which is how most CMSes
and SEO plugins publish several entities at once. Malformed blocks are skipped (it's page content).
'''

import json

import structlog

from caroler.dispatch import Plugin, Rule
from caroler.match import css
from caroler.model import Result

logger = structlog.get_logger('caroler')

SELECTOR = 'script[type="application/ld+json" i]'


def jsonld_objects(tree):
    '''The JSON-LD objects in a parsed page, flattening top-level arrays and @graph.'''
    for node in tree.css(SELECTOR):
        try:
            data = json.loads(node.text())
        except ValueError:
            logger.debug('skipping malformed JSON-LD block')
            continue
        for obj in data if isinstance(data, list) else [data]:
            if not isinstance(obj, dict):
                continue
            graph = obj.get('@graph')
            if isinstance(graph, list):
                yield from (member for member in graph if isinstance(member, dict))
            else:
                yield obj


async def extract_jsonld(response):
    items = tuple({'kind': 'jsonld', 'url': response.request.url, 'type': obj.get('@type'), 'data': obj}
                  for obj in jsonld_objects(response.tree))
    return Result(response.request, items=items)


plugin = Plugin('jsonld', [Rule(css(SELECTOR), extract_jsonld, name='extract')],
                description='Items from embedded JSON-LD (schema.org and the like)')
