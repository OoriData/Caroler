# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
OpenTelemetry spans from the crawl's event stream. Needs the `otel` extra (opentelemetry-api); the
SDK, exporters and tracer provider are the application's to set up.

    await caroler.crawl(seeds, observe=[otel_observer()])

Each attempt at a request is a span ('caroler.request', from its release by the frontier to its
outcome or retry), with a child span per stage it reached: 'caroler.fetch', 'caroler.interpret',
'caroler.act'. Spans are built from events with explicit timestamps, so the stages need no tracing
code; the cost is that they aren't the current span while a stage runs, so spans made by your own
fetch, interpret or act code (or by HTTP client instrumentation) aren't nested under them.
'''

import time

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from caroler.__about__ import __version__


def otel_observer(tracer: trace.Tracer | None = None):
    '''An observer (`(Event) -> None`) turning crawl events into spans; tracer defaults to the global provider's.'''
    tracer = tracer or trace.get_tracer('caroler', __version__)
    open_requests = {}  # request id → [request span, end of the last stage (ns)]

    def child(name, parent, start, end, attributes=None):
        span = tracer.start_span(name, context=trace.set_span_in_context(parent), start_time=start,
                                 attributes=attributes)
        span.end(end_time=end)

    def observe(event):
        now = time.time_ns()
        request, data = event.request, event.data
        if event.kind == 'released':
            span = tracer.start_span('caroler.request', start_time=now, attributes={
                'url.full': request.url, 'http.request.method': request.method, 'server.address': request.host,
                'caroler.request_id': request.id, 'caroler.depth': request.depth,
                'caroler.attempt': request.meta.get('retries', 0) + 1,
                **({'caroler.parent_id': request.parent} if request.parent else {})})
            open_requests[request.id] = [span, now]
            return
        if request is None or (state := open_requests.get(request.id)) is None:
            return
        span, stage_start = state
        if event.kind == 'fetched':
            started = now - int(data['seconds'] * 1e9)
            child('caroler.fetch', span, started, now, {
                'http.response.status_code': data['status'], 'http.response.body.size': data['bytes'],
                'caroler.fetcher': data['fetcher'], 'caroler.from_cache': data['from_cache'],
                'caroler.revalidated': data['revalidated']})
            span.set_attribute('http.response.status_code', data['status'])
            state[1] = now
        elif event.kind == 'interpreted':
            child('caroler.interpret', span, stage_start, now,
                  {'caroler.items': data['items'], 'caroler.links': data['links']})
            state[1] = now
        elif event.kind in ('retrying', 'finished'):
            if event.kind == 'finished' and data['stage'] == 'act':
                child('caroler.act', span, stage_start, now)
            outcome = 'retry' if event.kind == 'retrying' else str(data['outcome'])
            span.set_attribute('caroler.outcome', outcome)
            if outcome == 'failed':
                span.set_status(Status(StatusCode.ERROR, data.get('reason')))
            elif event.kind == 'retrying':
                span.add_event('retrying', {'reason': data['reason'], 'wait': data['wait']}, timestamp=now)
            span.end(end_time=now)
            del open_requests[request.id]

    return observe
