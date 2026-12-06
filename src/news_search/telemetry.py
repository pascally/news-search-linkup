import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Link, SpanKind, get_current_span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        span = get_current_span().get_span_context()
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": f"{span.trace_id:032x}",
            "span_id": f"{span.span_id:016x}",
        }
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

    @contextmanager
    def consume(
        self, task: str, source: str, traceparent: str | None
    ) -> Iterator[None]:
        links = []
        if traceparent is not None:
            parent = TraceContextTextMapPropagator().extract(
                {"traceparent": traceparent}
            )
            context = get_current_span(parent).get_span_context()
            if context.is_valid:
                links.append(Link(context))
        with self.tracer.start_as_current_span(
            task,
            kind=SpanKind.CONSUMER,
            context=Context(),
            links=links,
            attributes={"source": source, "task": task},
        ):
            yield

    @contextmanager
    def stage(self, name: str, source: str) -> Iterator[None]:
        with self.tracer.start_as_current_span(name, attributes={"source": source}):
            yield

    def traceparent(self) -> str | None:
        carrier: dict[str, str] = {}
        TraceContextTextMapPropagator().inject(carrier)
        return carrier.get("traceparent")

    def article_outcome(self, outcome: str) -> None:
        self.articles.add(1, {"outcome": outcome})

    def failure(
        self, task: str, source: str, *, will_retry: bool, job_id: int | None
    ) -> None:
        outcome = "retry" if will_retry else "dead_letter"
        if will_retry:
            self.retries.add(1, {"task": task})
        else:
            self.dead_letters.add(1, {"task": task})
            if task == "fetch":
                self.article_outcome("failed")
        logging.getLogger("news_search.ingest").log(
            logging.WARNING if will_retry else logging.ERROR,
            "Job %s: %s %s",
            outcome,
            task,
            source,
            extra={
                "source": source,
                "task": task,
                "job_id": job_id,
                "outcome": outcome,
            },
            exc_info=sys.exception() is not None,
        )


@contextmanager
def open_telemetry(endpoint: str | None) -> Iterator[Telemetry]:
    resource = Resource.create({"service.name": "news-worker"})
    traces = TracerProvider(resource=resource)
    logs = LoggerProvider(resource=resource)
    readers = []
    handler = None
    if endpoint is not None:
        traces.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=endpoint + "/v1/traces", timeout=1),
                schedule_delay_millis=1000,
            )
        )
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint + "/v1/metrics", timeout=1),
                export_interval_millis=1000,
                export_timeout_millis=2000,
            )
        )
        logs.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=endpoint + "/v1/logs", timeout=1),
                schedule_delay_millis=1000,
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
