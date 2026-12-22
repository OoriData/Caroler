# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
Declarative dispatch: rules pair a matcher with a handler; plugins are named bundles of rules.

    interpret = dispatch(*load_plugins('links', 'jsonld', 'feeds'))
    await crawl(seeds, interpret=interpret, act=store_items)

For each response, matching rules run highest priority first, and their results merge (items
concatenate, links deduplicate). A matching rule with `final=True` stops the rules below it, which is
how a specialized plugin replaces generic handling instead of adding to it.

Plugins are found through the 'caroler.plugins' entry-point group. Caroler's own plugins are
registered the same way as any separately installed package's would be.
'''

from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import entry_points

import structlog
from structlog.contextvars import bound_contextvars

from caroler.match import Match
from caroler.model import Result

logger = structlog.get_logger('caroler')

ENTRY_POINT_GROUP = 'caroler.plugins'


@dataclass(frozen=True)
class Rule:
    '''When `match(response)` holds, `handler(response)` (async, returns a Result) contributes to the result.'''
    match: Callable  # Match, or any (Response) -> bool
    handler: Callable  # async (Response) -> Result
    priority: int = 0  # higher runs first
    final: bool = False  # if it matched, no lower-priority rule runs
    name: str = ''

    def __post_init__(self):
        if not callable(self.match) or not callable(self.handler):
            raise ValueError(f'Rule {self.name!r} needs a callable match and handler')
        if not isinstance(self.match, Match):
            object.__setattr__(self, 'match', Match(self.match))


@dataclass(frozen=True)
class Plugin:
    name: str
    rules: tuple
    description: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'rules', tuple(self.rules))
        if not all(isinstance(r, Rule) for r in self.rules):
            raise ValueError(f'Plugin {self.name!r}: rules must be Rule instances')


def dispatch(*plugins):
    '''An interpret stage (`async (Response) -> Result`) that runs the plugins' matching rules.'''
    # Stable sort: equal priorities keep plugin order, then rule order
    rules = sorted(((f'{p.name}:{r.name}' if r.name else p.name, r) for p in plugins for r in p.rules),
                   key=lambda pair: -pair[1].priority)

    async def interpret(response):
        items, links = [], {}
        for label, rule in rules:
            if not rule.match(response):
                continue
            with bound_contextvars(rule=label):  # so the handler's own log lines say which rule ran
                logger.debug('rule matched')
                result = await rule.handler(response)
            items.extend(result.items)
            for link in result.links:
                links.setdefault(link.id, link)  # first (highest-priority) wins
            if rule.final:
                break
        return Result(response.request, tuple(items), tuple(links.values()))

    return interpret


def load_plugins(*names) -> list[Plugin]:
    '''
    Installed plugins by entry-point name, in the order given; with no names, all of them, sorted by name.
    Raises ValueError for an unknown name or an entry point that isn't a Plugin.
    '''
    found = {ep.name: ep for ep in entry_points(group=ENTRY_POINT_GROUP)}
    if unknown := [n for n in names if n not in found]:
        raise ValueError(f'Unknown plugin(s) {unknown}; installed: {sorted(found)}')
    plugins = []
    for name in names or sorted(found):
        plugin = found[name].load()
        if not isinstance(plugin, Plugin):
            raise ValueError(f'Entry point {name!r} in {ENTRY_POINT_GROUP!r} is not a caroler Plugin')
        plugins.append(plugin)
    return plugins
