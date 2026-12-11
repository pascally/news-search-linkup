import json
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, Sum
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from news_search.telemetry import JsonFormatter, Telemetry, open_telemetry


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
    assert "trace_id" not in payload and "span_id" not in payload


def test_queued_consumers_start_new_traces_linked_to_the_producer() -> None:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(exporter))
    metrics = MeterProvider()
    telemetry = Telemetry(traces, metrics)
    with telemetry.stage("discover", "https://example.test/feed"):
        carrier = telemetry.traceparent()
    with (
        telemetry.job_span(
            "ingest_article",
            "https://example.test/article",
            carrier,
            job_id=7,
            attempt=1,
        ),
        telemetry.stage("extract", "https://example.test/article"),
    ):
        pass
    spans = {span.name: span for span in exporter.get_finished_spans()}
    producer, consumer = spans["discover"], spans["ingest_article"]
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
    with telemetry.job_span(
        "ingest_article", "https://example.test/a", None, job_id=7, attempt=1
    ):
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
    telemetry.record_article_outcome("stored")
    telemetry.record_article_outcome("duplicate")
    telemetry.record_job_failure(
        "ingest_article", "https://example.test/a", will_retry=True, job_id=1, attempt=1
    )
    telemetry.record_job_failure(
        "ingest_article",
        "https://example.test/a",
        will_retry=False,
        job_id=1,
        attempt=2,
    )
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
        ("news_retries", (("task", "ingest_article"),)): 1,
        ("news_dead_letters", (("task", "ingest_article"),)): 1,
    }
    traces.shutdown()
    metrics.shutdown()


def test_consumers_expose_job_attempts_and_maintenance_has_no_source_url() -> None:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(exporter))
    metrics = MeterProvider()
    telemetry = Telemetry(traces, metrics)
    for attempt in (1, 2):
        with telemetry.job_span(
            "job.ingest_article",
            "https://example.test/a",
            None,
            job_id=7,
            attempt=attempt,
        ):
            pass
    with telemetry.job_span(
        "job.recover_stalled_jobs", None, None, job_id=8, attempt=1
    ):
        pass
    spans = exporter.get_finished_spans()
    assert [dict(span.attributes or {}) for span in spans] == [
        {
            "source": "https://example.test/a",
            "task": "job.ingest_article",
            "job_id": 7,
            "attempt": 1,
        },
        {
            "source": "https://example.test/a",
            "task": "job.ingest_article",
            "job_id": 7,
            "attempt": 2,
        },
        {"task": "job.recover_stalled_jobs", "job_id": 8, "attempt": 1},
    ]
    assert spans[0].context is not None and spans[1].context is not None
    assert spans[0].context.trace_id != spans[1].context.trace_id
    traces.shutdown()
    metrics.shutdown()


def test_all_signals_export_automatically_at_the_configured_interval(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    exported = {path: Event() for path in ("/v1/traces", "/v1/metrics", "/v1/logs")}

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            exported[self.path].set()

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        receiver = Thread(target=server.serve_forever, daemon=True)
        receiver.start()
        try:
            with open_telemetry(
                f"http://127.0.0.1:{server.server_port}", export_seconds=1
            ) as telemetry:
                with telemetry.stage("store", "https://example.test/a"):
                    telemetry.record_article_outcome("stored")
                    logging.getLogger("news_search.ingest").info("Article stored")
                for path, event in exported.items():
                    assert event.wait(5), f"{path} did not export before shutdown"
        finally:
            server.shutdown()
            receiver.join()
