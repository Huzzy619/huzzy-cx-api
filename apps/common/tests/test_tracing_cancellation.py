"""A client that disconnects must not leave its request span open.

Django cancels the request when the client goes away. `CancelledError` skips the
tracing middleware's `process_response`, so the span stayed open until garbage
collection closed it from another request, logging "Failed to detach context".
"""

import asyncio

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from opentelemetry import trace
from opentelemetry.instrumentation.django import DjangoInstrumentor
from opentelemetry.instrumentation.django.middleware.otel_middleware import (
    _DjangoMiddleware,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from config.tracing_fixes import close_spans_for_cancelled_requests


@pytest.fixture
def traced():
    spans, metrics = InMemorySpanExporter(), InMemoryMetricReader()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
    instrumentor = DjangoInstrumentor()
    instrumentor.instrument(
        tracer_provider=tracer_provider,
        meter_provider=MeterProvider(metric_readers=[metrics]),
    )
    close_spans_for_cancelled_requests()
    yield spans, metrics
    instrumentor.uninstrument()


def _active_requests(reader) -> int:
    data = reader.get_metrics_data()
    return sum(
        point.value
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "http.server.active_requests"
        for point in metric.data.data_points
    )


def _cancelled(request):
    raise asyncio.CancelledError


def test_cancelled_request_ends_its_span_and_restores_the_context(traced):
    spans, metrics = traced
    before = trace.get_current_span()
    middleware = _DjangoMiddleware(_cancelled)
    # Held, as the server holds it: dropping the request would let garbage
    # collection close the span here and hide the leak.
    request = RequestFactory().get("/healthz")

    with pytest.raises(asyncio.CancelledError):
        middleware(request)

    assert trace.get_current_span() is before, "context still holds the span"
    (span,) = spans.get_finished_spans()
    assert span.attributes is not None
    assert 499 in span.attributes.values()  # client closed the request
    assert _active_requests(metrics) == 0


def test_completed_request_is_unchanged(traced):
    spans, metrics = traced
    middleware = _DjangoMiddleware(lambda request: HttpResponse(status=201))

    response = middleware(RequestFactory().get("/healthz"))

    assert response.status_code == 201
    (span,) = spans.get_finished_spans()
    assert span.attributes is not None
    assert 201 in span.attributes.values()
    assert _active_requests(metrics) == 0


def test_applying_the_fix_twice_traces_a_request_once(traced):
    spans, _metrics = traced
    close_spans_for_cancelled_requests()
    middleware = _DjangoMiddleware(lambda request: HttpResponse())

    middleware(RequestFactory().get("/healthz"))

    assert len(spans.get_finished_spans()) == 1
