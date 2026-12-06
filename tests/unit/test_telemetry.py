import json
import logging

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, Sum
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from news_search.telemetry import JsonFormatter, Telemetry


@pytest.mark.parametrize("exception_info", [None, False, (None, None, None)])
def test_native_success_logs_without_an_exception_are_safe(
    exception_info: object,
) -> None:
    record = logging.LogRecord(
        "procrastinate", logging.INFO, "", 1, "Job succeeded", (), None
    )
    record.__dict__["exc_info"] = exception_info
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "Job succeeded" and "exception" not in payload


def test_queued_consumers_start_new_traces_linked_to_the_producer() -> None:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(exporter))
    metrics = MeterProvider()
    telemetry = Telemetry(traces, metrics)
    with telemetry.stage("discover", "https://example.test/feed"):
        carrier = telemetry.traceparent()
    with (
        telemetry.consume("fetch", "https://example.test/article", carrier),
        telemetry.stage("extract", "https://example.test/article"),
    ):
        pass
    spans = {span.name: span for span in exporter.get_finished_spans()}
    producer, consumer = spans["discover"], spans["fetch"]
    assert producer.context is not None and consumer.context is not None
    assert producer.context.trace_id != consumer.context.trace_id
    assert consumer.parent is None
    assert consumer.links[0].context.trace_id == producer.context.trace_id
    assert spans["extract"].parent == consumer.context
    traces.shutdown()
    metrics.shutdown()


def test_logs_are_json_with_source_trace_id_and_exception() -> None:
    traces = TracerProvider()
    metrics = MeterProvider()
    telemetry = Telemetry(traces, metrics)
    with telemetry.consume("fetch", "https://example.test/a", None):
        record = logging.LogRecord(
            "news_search", logging.WARNING, "", 1, "Failed %s", ("article",), None
        )
        record.__dict__["source"] = "https://example.test/a"
        payload = json.loads(JsonFormatter().format(record))
        assert payload["message"] == "Failed article"
        assert payload["source"] == "https://example.test/a"
        assert len(payload["trace_id"]) == 32 and int(payload["trace_id"], 16) != 0
        assert len(payload["span_id"]) == 16
    traces.shutdown()
    metrics.shutdown()


def test_metrics_distinguish_storage_duplicates_retries_and_dead_letters() -> None:
    reader = InMemoryMetricReader()
    traces = TracerProvider()
    metrics = MeterProvider(metric_readers=[reader])
    telemetry = Telemetry(traces, metrics)
    telemetry.article_outcome("stored")
    telemetry.article_outcome("duplicate")
    telemetry.failure("fetch", "https://example.test/a", will_retry=True, job_id=1)
    telemetry.failure("fetch", "https://example.test/a", will_retry=False, job_id=1)
    data = reader.get_metrics_data()
    assert data is not None
    values = {
        (metric.name, tuple(sorted((point.attributes or {}).items()))): point.value
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if isinstance(metric.data, Sum)
        for point in metric.data.data_points
    }
    assert values == {
        ("news_articles", (("outcome", "stored"),)): 1,
        ("news_articles", (("outcome", "duplicate"),)): 1,
        ("news_articles", (("outcome", "failed"),)): 1,
        ("news_retries", (("task", "fetch"),)): 1,
        ("news_dead_letters", (("task", "fetch"),)): 1,
    }
    traces.shutdown()
    metrics.shutdown()
