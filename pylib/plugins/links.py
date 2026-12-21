# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''Follow <a>/<area> links on HTML pages: the crawl's default behavior, as a plugin.'''

from caroler.dispatch import Plugin, Rule
from caroler.links import interpret_links
from caroler.match import is_html

plugin = Plugin('links', [Rule(is_html, interpret_links, name='html')],
                description="Follow an HTML page's <a> and <area> links")
