# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''Caroler: asyncio-native web crawling framework.'''

from caroler.__about__ import __version__  # noqa: F401
from caroler.config import Config, CrawlSettings, HttpSettings, RetrySettings, RobotsSettings, load_config  # noqa: F401
from caroler.crawl import crawl, same_hosts  # noqa: F401
from caroler.events import Event, Stats  # noqa: F401
from caroler.dispatch import Plugin, Rule, dispatch, load_plugins  # noqa: F401
from caroler.fetch import aiohttp_fetcher, new_session  # noqa: F401
from caroler.frontier import Frontier, Politeness  # noqa: F401
from caroler.links import extract_links, interpret_links  # noqa: F401
from caroler.model import Outcome, Request, Response, Result  # noqa: F401
from caroler.store import SqliteStore  # noqa: F401
