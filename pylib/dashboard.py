# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
A live terminal view of a crawl, with rich (the `cli` extra).

    with Dashboard() as dashboard:
        await caroler.crawl(seeds, observe=[dashboard])
    print(dashboard.stats.summary())

It redraws as events arrive (at most every `refresh` seconds), on the event loop: no thread.
'''

import time

from rich.console import Console, Group
from rich.live import Live
from rich.table import Table
from rich.text import Text

from caroler.events import Stats


def _seconds(value):
    return '-' if value is None else f'{value:.3g}s'


def _size(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


def render(stats: Stats, top: int = 5):
    '''A rich renderable summarizing `stats`.'''
    s = stats.summary(top)
    head = Text.from_markup('   '.join((
        f'[bold]{s["finished"]}[/] finished', f'{s["per_second"] or 0}/s', f'{s["pending"]} pending',
        f'{s["in_flight"]} in flight', f'{s["retries"]} retries', _size(s['bytes']), f'{s["items"]} items',
        f'{s["elapsed"]:.1f}s')), overflow='ellipsis')
    head.no_wrap = True
    tables = []
    for title, counts in (('outcome', s['outcomes']), ('status', s['statuses']), ('host', s['hosts']),
                          ('cache', s['cache'])):
        if counts:
            table = Table(title, 'count', box=None, pad_edge=False)
            for key, n in counts.items():
                table.add_row(str(key), str(n))
            tables.append(table)
    timing = Table(box=None, pad_edge=False)
    for column in ('seconds', 'p50', 'p90', 'max'):
        timing.add_column(column, justify='right' if column != 'seconds' else 'left')
    for name in ('fetch', 'request'):
        t = s[f'{name}_seconds']
        timing.add_row(name, _seconds(t['p50']), _seconds(t['p90']), _seconds(t['max']))
    counts = Table.grid(padding=(0, 4))
    counts.add_row(*tables)
    return Group(head, counts, timing)


class Dashboard:
    '''An observer drawing a live summary; keeps its own Stats unless given one.'''

    def __init__(self, stats: Stats | None = None, console: Console | None = None, refresh: float = 0.25):
        self.stats = stats or Stats()
        self.refresh = refresh
        self._live = Live(render(self.stats), console=console, auto_refresh=False)
        self._drawn = float('-inf')

    def __call__(self, event):
        self.stats(event)
        if (now := time.monotonic()) - self._drawn >= self.refresh or event.kind == 'ended':
            self._drawn = now
            self._live.update(render(self.stats), refresh=True)

    def __enter__(self):
        self._live.start()
        return self

    def __exit__(self, *exc):
        self._live.update(render(self.stats), refresh=True)
        self._live.stop()
