import pytest

from caroler.frontier import Frontier, Politeness
from caroler.model import Request


def urls(*paths, host='a.test'):
    return [Request(f'http://{host}{p}') for p in paths]


def drain(frontier, now):
    '''Release everything ready at `now`, without completing it.'''
    out = []
    while (r := frontier.next_ready(now)[0]):
        out.append(r.url)
    return out


def test_dedup():
    f = Frontier()
    assert len(f.add(urls('/x', '/x', '/y'))) == 2
    assert f.add(urls('/x')) == []
    assert f.pending == 2


def test_per_host_delay_and_interleave():
    f = Frontier(Politeness(delay=2.0, concurrency=5))
    f.add(urls('/1', '/2') + urls('/1', '/2', host='b.test'))
    # One request per host may start now, then each host waits out its delay
    assert drain(f, 0.0) == ['http://a.test/1', 'http://b.test/1']
    assert f.next_ready(1.0) == (None, 1.0)
    assert drain(f, 2.0) == ['http://a.test/2', 'http://b.test/2']


def test_longest_waiting_host_goes_first():
    f = Frontier(Politeness(delay=1.0, concurrency=5))
    f.add(urls('/1', '/2'))
    f.next_ready(0.0)  # a.test next allowed at 1.0
    f.add(urls('/1', host='b.test'))  # b.test never used: waited longest
    assert drain(f, 5.0) == ['http://b.test/1', 'http://a.test/2']


def test_concurrency_cap_waits_for_completion():
    f = Frontier(Politeness(delay=0, concurrency=1))
    f.add(urls('/1', '/2'))
    first, _ = f.next_ready(0.0)
    assert f.next_ready(0.0) == (None, None)  # only a completion frees the host
    f.complete(first)
    assert f.next_ready(0.0)[0].url == 'http://a.test/2'


def test_priority_within_host():
    f = Frontier(Politeness(delay=0, concurrency=5))
    f.add([Request('http://a.test/low'), Request('http://a.test/high', priority=5)])
    assert drain(f, 0.0) == ['http://a.test/high', 'http://a.test/low']


def test_finished_and_restore():
    f = Frontier(Politeness(delay=0))
    assert f.finished
    (r,) = urls('/1')
    f.restore({'some-id', r.id}, [r])
    assert not f.finished
    assert f.add(urls('/1')) == []  # restored requests count as seen
    got, _ = f.next_ready(0.0)
    f.complete(got)
    assert f.finished


def test_bad_politeness():
    with pytest.raises(ValueError):
        Politeness(concurrency=0)


def test_requeue_hold_and_host_delay():
    f = Frontier(Politeness(delay=1.0, concurrency=1))
    (r,) = urls('/1')
    f.add([r])
    got, _ = f.next_ready(0.0)
    f.requeue(got)  # back to pending, host slot freed
    assert (f.pending, f.in_flight) == (1, 0)
    f.hold('a.test', 10.0)
    assert f.next_ready(5.0) == (None, 5.0)
    f.set_delay('a.test', 3.0)
    f.add(urls('/2'))
    assert drain(f, 10.0) == ['http://a.test/1']  # concurrency 1: one at a time
    f.complete(r)
    assert f.next_ready(12.0) == (None, 1.0)  # host's own 3s delay, not the default 1s
    assert drain(f, 13.0) == ['http://a.test/2']
