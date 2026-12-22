# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The `caroler` command (needs the `cli` extra: fire and rich).

    caroler crawl https://example.com/ --config=config.toml --plugins=links,feeds > items.jsonl

Items go to stdout as JSON lines; logs, the closing stats and the dashboard go to stderr.
'''

import asyncio
import json
import logging
import sys

import structlog

from caroler.config import Config, load_config
from caroler.crawl import crawl as run_crawl
from caroler.dispatch import dispatch, load_plugins
from caroler.events import Stats

logger = structlog.get_logger('caroler')


async def run(seeds, *, config: Config, plugins=(), dashboard=False, out=sys.stdout) -> Stats:
    '''The crawl behind `caroler crawl`: plugins by entry-point name (all installed if none), items to `out`.'''
    interpret = dispatch(*load_plugins(*plugins))

    async def act(result):
        for item in result.items:
            out.write(json.dumps(item, default=str, ensure_ascii=False) + '\n')

    if dashboard:
        from rich.console import Console

        from caroler.dashboard import Dashboard
        with Dashboard(console=Console(stderr=True)) as board:
            await run_crawl(seeds, interpret=interpret, act=act, config=config, observe=[board])
        return board.stats
    stats = Stats()
    await run_crawl(seeds, interpret=interpret, act=act, config=config, observe=[stats])
    logger.info('crawl stats', **stats.summary())
    return stats


def crawl(*seeds, config=None, plugins=None, dashboard=False):
    '''
    Crawl from SEEDS, writing each item as a JSON line to stdout.

    Args:
      seeds: start URLs
      config: a TOML config file (see config.example.toml); defaults otherwise
      plugins: comma-separated plugin names, e.g. links,feeds; default all installed
      dashboard: show a live summary on stderr (logs drop to warnings)
    '''
    if not seeds:
        raise SystemExit('caroler crawl: give at least one seed URL')
    if isinstance(plugins, str):
        plugins = plugins.split(',')
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr),
                        wrapper_class=structlog.make_filtering_bound_logger(
                            logging.WARNING if dashboard else logging.INFO))
    asyncio.run(run(seeds, config=load_config(config) if config else Config(), plugins=tuple(plugins or ()),
                    dashboard=dashboard))


def main():
    import fire
    fire.Fire({'crawl': crawl})
