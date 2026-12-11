import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from opentelemetry.context import Context
from opentelemetry.trace import Link, SpanKind, get_current_span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

if TYPE_CHECKING:
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.trace import TracerProvider


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        span = get_current_span().get_span_context()
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if span.is_valid:
            payload["trace_id"] = f"{span.trace_id:032x}"
            payload["span_id"] = f"{span.span_id:016x}"
        for key in ("source", "stage", "outcome", "job_id", "task", "attempt"):
            value = record.__dict__.get(key)
            if isinstance(value, (str, int, float, bool)):
                payload[key] = value
        if isinstance(record.exc_info, tuple) and record.exc_info[0] is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)


class OtlpHandler(logging.Handler):
    def __init__(self, provider: LoggerProvider) -> None:
        super().__init__()
        self.otel_logger = provider.get_logger("news_search")
        self.setFormatter(JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.otel_logger.emit(
                timestamp=int(record.created * 1_000_000_000),
                severity_text=record.levelname,
                body=self.format(record),
            )
        except Exception:
            self.handleError(record)


class Telemetry:
    def __init__(self, traces: TracerProvider, metrics: MeterProvider) -> None:
        self.tracer = traces.get_tracer("news_search")
        meter = metrics.get_meter("news_search")
        self.articles = meter.create_counter("news_articles")
        self.retries = meter.create_counter("news_retries")
        self.dead_letters = meter.create_counter("news_dead_letters")
        self.search_duration = meter.create_histogram(
            "news_search_duration_seconds",
            unit="s",
            explicit_bucket_boundaries_advisory=(
                0.01,
                0.025,
                0.05,
                0.075,
                0.1,
                0.15,
                0.2,
                0.3,
                0.5,
                1,
                2,
                5,
            ),
        )
        self.freshness = meter.create_histogram(
            "news_feed_to_searchable_seconds", unit="s"
        )

    @contextmanager
    def job_span(
        self,
        task: str,
        source: str | None,
        traceparent: str | None,
        *,
        job_id: int | None,
        attempt: int,
    ) -> Iterator[None]:
        links = []
        if traceparent is not None:
            parent = TraceContextTextMapPropagator().extract(
                {"traceparent": traceparent}
            )
            context = get_current_span(parent).get_span_context()
            if context.is_valid:
                links.append(Link(context))
        attributes: dict[str, str | int] = {"task": task, "attempt": attempt}
        if source is not None:
            attributes["source"] = source
        if job_id is not None:
            attributes["job_id"] = job_id
        with self.tracer.start_as_current_span(
            task,
            kind=SpanKind.CONSUMER,
            context=Context(),
            links=links,
            attributes=attributes,
        ):
            yield

    @contextmanager
    def stage(self, name: str, source: str | None) -> Iterator[None]:
        attributes = {} if source is None else {"source": source}
        with self.tracer.start_as_current_span(name, attributes=attributes):
            yield

    def traceparent(self) -> str | None:
        carrier: dict[str, str] = {}
        TraceContextTextMapPropagator().inject(carrier)
        return carrier.get("traceparent")

    def record_article_outcome(self, outcome: str) -> None:
        self.articles.add(1, {"outcome": outcome})

    def record_article_indexed(self, first_seen: datetime, now: datetime) -> None:
        self.record_article_outcome("indexed")
        self.freshness.record(max(0, (now - first_seen).total_seconds()))

    def record_job_failure(
        self,
        task: str,
        source: str | None,
        *,
        will_retry: bool,
        job_id: int | None,
        attempt: int,
    ) -> None:
        outcome = "retry" if will_retry else "dead_letter"
        if will_retry:
            self.retries.add(1, {"task": task})
        else:
            self.dead_letters.add(1, {"task": task})
            if task in {"ingest_article", "index_article"}:
                self.record_article_outcome("failed")
        description = task if source is None else f"{task} {source}"
        logging.getLogger("news_search.ingest").log(
            logging.WARNING if will_retry else logging.ERROR,
            "Job %s: %s",
            outcome,
            description,
            extra={
                "source": source,
                "task": task,
                "job_id": job_id,
                "attempt": attempt,
                "outcome": outcome,
            },
            exc_info=sys.exception() is not None,
        )


@contextmanager
def capture_stage_durations() -> Iterator[
    tuple[Telemetry, Callable[[], dict[str, list[float]]]]
]:
    """Capture and drain span durations in milliseconds for a local benchmark."""
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    recorder = InMemorySpanExporter()
    traces, metrics = TracerProvider(), MeterProvider()
    traces.add_span_processor(SimpleSpanProcessor(recorder))

    def read() -> dict[str, list[float]]:
        spans = recorder.get_finished_spans()
        recorder.clear()
        durations: dict[str, list[float]] = {}
        for span in spans:
            if span.start_time is not None and span.end_time is not None:
                durations.setdefault(span.name, []).append(
                    (span.end_time - span.start_time) / 1_000_000
                )
        return durations

    try:
        yield Telemetry(traces, metrics), read
    finally:
        traces.shutdown()
        metrics.shutdown()


@contextmanager
def open_telemetry(
    endpoint: str | None, *, export_seconds: float, service_name: str = "news-worker"
) -> Iterator[Telemetry]:
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    resource = Resource.create({"service.name": service_name})
    traces = TracerProvider(resource=resource)
    logs = LoggerProvider(resource=resource)
    readers = []
    handler = None
    interval_millis = int(export_seconds * 1000)
    if endpoint is not None:
        from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        traces.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=endpoint + "/v1/traces", timeout=1),
                schedule_delay_millis=interval_millis,
            )
        )
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint + "/v1/metrics", timeout=1),
                export_interval_millis=interval_millis,
                export_timeout_millis=2000,
            )
        )
        logs.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=endpoint + "/v1/logs", timeout=1),
                schedule_delay_millis=interval_millis,
            )
        )
        handler = OtlpHandler(logs)
        handler.addFilter(
            lambda record: (
                not record.name.startswith(("opentelemetry", "urllib3", "requests"))
            )
        )
        logging.getLogger().addHandler(handler)
    metrics = MeterProvider(resource=resource, metric_readers=readers)
    try:
        yield Telemetry(traces, metrics)
    finally:
        if handler is not None:
            logging.getLogger().removeHandler(handler)
        traces.shutdown()
        metrics.shutdown()
        logs.shutdown()
