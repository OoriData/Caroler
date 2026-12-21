# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
The frontier: deduplicated pending requests, released under per-host politeness.

Pure logic with no I/O and no clock of its own: callers pass `now`, so tests drive time directly.
Persistence lives in caroler.store; the crawl loop keeps the two in step.
'''

import heapq
import itertools
from dataclasses import dataclass, field

from caroler.model import Request


@dataclass(frozen=True)
class Politeness:
    '''How hard to press any one host.'''
    delay: float = 1.0  # seconds between starting consecutive requests to the host
    concurrency: int = 1  # requests to the host in flight at once

    def __post_init__(self):
        if not (isinstance(self.delay, (int, float)) and self.delay >= 0):
            raise ValueError('politeness.delay must be a number >= 0')
        if not (isinstance(self.concurrency, int) and self.concurrency >= 1):
            raise ValueError('politeness.concurrency must be an int >= 1')


@dataclass
class _Host:
    queue: list = field(default_factory=list)  # heap of (-priority, seq, request)
    next_at: float = float('-inf')  # earliest time the next request may start
    in_flight: int = 0


class Frontier:
    '''
    Hosts interleave naturally: of the hosts free to go, the one that has waited longest goes first,
    so a fast-cycling host can't starve the rest.
    '''

    def __init__(self, politeness: Politeness = Politeness()):
        self.politeness = politeness
        self._hosts: dict[str, _Host] = {}
        self._seen: set[str] = set()
        self._seq = itertools.count()  # FIFO tie-break among equal priorities
        self.pending = 0
        self.in_flight = 0

    @property
    def finished(self) -> bool:
        return self.pending == 0 and self.in_flight == 0

    def add(self, requests) -> list[Request]:
        '''Queue requests not seen before. Returns those that were new.'''
        new = []
        for r in requests:
            if r.id not in self._seen:
                self._seen.add(r.id)
                self._push(r)
                new.append(r)
        return new

    def restore(self, seen_ids, pending) -> None:
        '''Load persisted state: ids already known, and requests still without an outcome.'''
        self._seen.update(seen_ids)
        for r in pending:
            self._seen.add(r.id)
            self._push(r)

    def next_ready(self, now: float) -> tuple[Request | None, float | None]:
        '''
        Release the next request whose host is free to go, as (request, None).
        Otherwise (None, wait): seconds until a host's delay runs out, or None if only
        completions can free a host (or nothing is pending).
        '''
        best = None
        soonest = None
        for host in self._hosts.values():
            if not host.queue or host.in_flight >= self.politeness.concurrency:
                continue
            if host.next_at <= now:
                if best is None or host.next_at < best.next_at:
                    best = host
            elif soonest is None or host.next_at < soonest:
                soonest = host.next_at
        if best is None:
            return None, (None if soonest is None else soonest - now)
        _, _, request = heapq.heappop(best.queue)
        best.next_at = now + self.politeness.delay
        best.in_flight += 1
        self.pending -= 1
        self.in_flight += 1
        return request, None

    def complete(self, request: Request) -> None:
        '''Mark a released request as finished, freeing its host's slot.'''
        self._hosts[request.host].in_flight -= 1
        self.in_flight -= 1

    def _push(self, r: Request) -> None:
        host = self._hosts.setdefault(r.host, _Host())
        heapq.heappush(host.queue, (-r.priority, next(self._seq), r))
        self.pending += 1
