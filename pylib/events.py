# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The crawl's event stream, and run statistics derived from it.

The crawl calls each observer (`crawl(..., observe=[...])`) with every Event, synchronously and in
order, from inside the stage that emitted it. Observers are plain callables `(Event) -> None`; keep
them quick, since they run on the crawl's event loop. Logs, Stats, the rich dashboard and the
OpenTelemetry spans are all observers.

Event kinds, with their `data`:
- started: pending (requests restored from the state file)
- queued: count (new requests); request is the page that linked them, or None for seeds
- released: the frontier handed the request to the fetch stage
- fetched: status, fetcher, from_cache, revalidated, bytes, seconds (the fetch call itself)
- interpreted: items, links (counts, before scope filtering), seconds
- retrying: reason, wait, attempt; the request is back in the frontier
- finished: outcome, stage, and reason when there is one
- ended: outcomes (the crawl's return value, as a dict)
'''

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field

import structlog

from caroler.model import Request

logger = structlog.get_logger('caroler')


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    at: float  # the crawl's clock (monotonic seconds)
    request: Request | None = None
    data: dict = field(default_factory=dict)


def log_event(event):
    '''The crawl's own observer: lifecycle events as structlog lines (retries and failures at info, the rest debug).'''
    failed = event.kind == 'finished' and event.data['outcome'] == 'failed'
    log = logger.info if failed or event.kind == 'retrying' else logger.debug
    log(event.kind, **({'url': event.request.url} if event.request else {}), **event.data)


# Seconds; one bucket per bound plus one for anything slower
BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


class Histogram:
    '''Counts by fixed buckets, so memory stays flat however long the crawl runs.'''

    def __init__(self, bounds=BUCKETS):
        self.bounds = bounds
        self.counts = [0] * (len(bounds) + 1)
        self.count = 0
        self.total = 0.0
        self.max = 0.0

    def add(self, value: float):
        self.counts[bisect_left(self.bounds, value)] += 1
        self.count += 1
        self.total += value
        self.max = max(self.max, value)

    def summary(self) -> dict:
        def r(v):
            return None if v is None else round(v, 4)
        return {'p50': r(self.quantile(0.5)), 'p90': r(self.quantile(0.9)), 'max': r(self.max) if self.count else None}

    def quantile(self, q: float) -> float | None:
        '''Upper bound of the bucket holding the q-th value (the max, past the last bound); None if empty.'''
        if not self.count:
            return None
        rank, seen = q * self.count, 0
        for bound, n in zip(self.bounds, self.counts):
            seen += n
            if seen >= rank:
                return min(bound, self.max)
        return self.max


class Stats:
    '''
    Run statistics, as an observer: pass it in `observe` and read it during or after the crawl.

    pending and in_flight track the frontier from events alone. Latencies: `fetch_time` is the
    fetch call; `request_time` runs from release to outcome (or to a retry), so it includes
    interpretation and acting.
    '''

    def __init__(self):
        self.outcomes = Counter()
        self.statuses = Counter()
        self.hosts = Counter()  # requests fetched, by host
        self.fetchers = Counter()
        self.cache = Counter()  # hit (fresh), revalidated (304), miss
        self.fetch_time = Histogram()
        self.request_time = Histogram()
        self.bytes = 0
        self.items = 0
        self.retries = 0
        self.pending = 0
        self.in_flight = 0
        self.started_at = self.ended_at = self.last_at = None
        self._released = {}  # request id → release time

    def __call__(self, event: Event):
        self.last_at = event.at
        if handler := getattr(self, f'_on_{event.kind}', None):
            handler(event)

    def _on_started(self, event):
        self.started_at = event.at
        self.pending = event.data['pending']

    def _on_queued(self, event):
        self.pending += event.data['count']

    def _on_released(self, event):
        self.pending -= 1
        self.in_flight += 1
        self._released[event.request.id] = event.at

    def _on_fetched(self, event):
        data = event.data
        self.statuses[data['status']] += 1
        self.hosts[event.request.host] += 1
        self.fetchers[data['fetcher']] += 1
        self.cache['revalidated' if data['revalidated'] and data['from_cache']
                   else 'hit' if data['from_cache'] else 'miss'] += 1
        self.bytes += data['bytes']
        self.fetch_time.add(data['seconds'])

    def _on_interpreted(self, event):
        self.items += event.data['items']

    def _on_retrying(self, event):
        self.retries += 1
        self.pending += 1
        self._done(event)

    def _on_finished(self, event):
        self.outcomes[event.data['outcome']] += 1
        self._done(event)

    def _on_ended(self, event):
        self.ended_at = event.at

    def _done(self, event):
        self.in_flight -= 1
        if (released := self._released.pop(event.request.id, None)) is not None:
            self.request_time.add(event.at - released)

    @property
    def elapsed(self) -> float:
        return 0.0 if self.started_at is None else (self.ended_at or self.last_at) - self.started_at

    def summary(self, top: int = 5) -> dict:
        '''A plain dict of the headline numbers, for logs and JSON.'''
        finished = self.outcomes.total()
        return {
            'elapsed': round(self.elapsed, 3), 'finished': finished,
            'per_second': round(finished / self.elapsed, 2) if self.elapsed else None,
            'pending': self.pending, 'in_flight': self.in_flight,
            'outcomes': {str(k): v for k, v in self.outcomes.most_common()},
            'statuses': dict(self.statuses.most_common()), 'hosts': dict(self.hosts.most_common(top)),
            'fetchers': dict(self.fetchers), 'cache': dict(self.cache), 'retries': self.retries,
            'bytes': self.bytes, 'items': self.items,
            'fetch_seconds': self.fetch_time.summary(), 'request_seconds': self.request_time.summary(),
        }
