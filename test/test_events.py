'''The event stream and what's built on it: Stats, the OTel observer, the dashboard.'''

import io

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from rich.console import Console

from caroler.config import RetrySettings
from caroler.crawl import crawl
from caroler.dashboard import Dashboard
from caroler.events import Histogram, Stats
from caroler.model import Outcome
from caroler.otel import otel_observer
from test_crawl import FAST, html, routes_fetcher, with_

ROUTES = {
    'http://a.test/': [(200, html('/b', '/gone', '/flaky'), {})],
    'http://a.test/b': [(200, '', {})],
    'http://a.test/flaky': [(503, '', {}), (200, '', {'x-ok': '1'})],
}
CONFIG = with_(retry=RetrySettings(max_retries=1, backoff=0))


async def items_act(result):
    pass


async def test_event_sequence_for_a_request():
    events = []
    await crawl(['http://a.test/b'], fetch=routes_fetcher(ROUTES, []), act=items_act, config=FAST,
                observe=[events.append])
    assert [e.kind for e in events] == ['started', 'queued', 'released', 'fetched', 'interpreted', 'finished',
                                        'ended']
    fetched, finished = events[3], events[5]
    assert fetched.request.url == 'http://a.test/b'
    assert {k: fetched.data[k] for k in ('status', 'fetcher', 'from_cache', 'bytes')} == {
        'status': 200, 'fetcher': 'site', 'from_cache': False, 'bytes': 0}
    assert finished.data == {'outcome': Outcome.DONE, 'stage': 'act'}
    assert events[-1].data == {'outcomes': {Outcome.DONE: 1}}


async def test_stats_from_a_crawl():
    stats = Stats()
    outcomes = await crawl(['http://a.test/'], fetch=routes_fetcher(ROUTES, []), config=CONFIG, observe=[stats])
    assert stats.outcomes == outcomes == {Outcome.DONE: 3, Outcome.GONE: 1}
    assert (stats.pending, stats.in_flight, stats.retries) == (0, 0, 1)
    assert stats.statuses == {200: 3, 404: 1, 503: 1}
    assert stats.hosts == {'a.test': 5} and stats.cache == {'miss': 5}
    assert stats.fetch_time.count == 5 and stats.request_time.count == 5  # the retried attempt counts too
    summary = stats.summary()
    assert summary['finished'] == 4 and summary['outcomes'] == {'done': 3, 'gone': 1}


async def test_faulty_observer_does_not_stop_the_crawl():
    def broken(event):
        raise RuntimeError('observer bug')
    outcomes = await crawl(['http://a.test/b'], fetch=routes_fetcher(ROUTES, []), config=FAST, observe=[broken])
    assert outcomes == {Outcome.DONE: 1}


def test_histogram_quantiles():
    h = Histogram()
    assert h.quantile(0.5) is None
    for value in (0.004, 0.02, 0.3, 0.3, 7.0):
        h.add(value)
    assert (h.count, h.max) == (5, 7.0)
    assert h.quantile(0.2) == 0.01  # bucket upper bounds
    assert h.quantile(0.6) == 0.5
    assert h.quantile(1.0) == 7.0  # capped at the largest value seen
    h.add(500.0)  # past the last bound
    assert h.quantile(1.0) == 500.0


async def test_otel_spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    observer = otel_observer(provider.get_tracer('test'))
    await crawl(['http://a.test/'], fetch=routes_fetcher(ROUTES, []), act=items_act, config=CONFIG,
                observe=[observer])
    spans = exporter.get_finished_spans()
    requests = [s for s in spans if s.name == 'caroler.request']
    assert sorted((s.attributes['url.full'], s.attributes['caroler.attempt'], s.attributes['caroler.outcome'])
                  for s in requests) == [
        ('http://a.test/', 1, 'done'), ('http://a.test/b', 1, 'done'), ('http://a.test/flaky', 1, 'retry'),
        ('http://a.test/flaky', 2, 'done'), ('http://a.test/gone', 1, 'gone')]
    root = next(s for s in requests if s.attributes['url.full'] == 'http://a.test/')
    children = [s for s in spans if s.parent and s.parent.span_id == root.context.span_id]
    assert [s.name for s in children] == ['caroler.fetch', 'caroler.interpret', 'caroler.act']
    assert children[0].attributes['http.response.status_code'] == 200
    assert all(root.start_time <= c.start_time <= c.end_time <= root.end_time for c in children)
    assert all(s.context.trace_id != root.context.trace_id for s in requests if s is not root)  # a trace per request


async def test_otel_marks_failures():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    routes = {'http://a.test/': [(418, '', {})]}
    await crawl(['http://a.test/'], fetch=routes_fetcher(routes, []), config=FAST,
                observe=[otel_observer(provider.get_tracer('test'))])
    (request,) = [s for s in exporter.get_finished_spans() if s.name == 'caroler.request']
    assert request.status.status_code == StatusCode.ERROR
    assert request.status.description == 'unhandled status 418'


async def test_dashboard_renders():
    out = io.StringIO()
    with Dashboard(console=Console(file=out, width=120, force_terminal=False)) as board:
        await crawl(['http://a.test/'], fetch=routes_fetcher(ROUTES, []), config=CONFIG, observe=[board])
    text = out.getvalue()
    assert board.stats.outcomes == {Outcome.DONE: 3, Outcome.GONE: 1}
    assert '4 finished' in text and 'a.test' in text and 'gone' in text and 'p90' in text
