import asyncio
import base64
import json
import logging
import os
from dataclasses import replace
from functools import partial
from uuid import uuid4

import httpx
import psycopg
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

from news_search.config import load_config
from news_search.storage.migrate import migrate
from news_search.wiring.doctor import services
from news_search.wiring.worker import open_worker
from tests.extraction_support import PAGES
from tests.reliability_support import consume_until


def test_telemetry_backend_has_metrics_linked_traces_and_source_logs(
    database: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migrate(database)
    caplog.set_level(logging.INFO)
    key = uuid4().hex
    feed = f"https://{key}.test/feed"
    original_client = httpx.AsyncClient

    class LeadingZeroIds(RandomIdGenerator):
        def generate_trace_id(self) -> int:
            return (super().generate_trace_id() >> 8) | 1

    monkeypatch.setattr(
        "opentelemetry.sdk.trace.TracerProvider",
        partial(TracerProvider, id_generator=LeadingZeroIds()),
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/feed":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=f'<rss version="2.0"><channel><title>Offline</title><link>{feed}</link><description>Test</description><item><link>https://{key}.test/good</link></item><item><link>https://{key}.test/bad</link></item></channel></rss>'.encode(),
            )
        if request.url.path == "/bad":
            return httpx.Response(503)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=(PAGES / "nasa.html").read_bytes(),
        )

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    defaults = load_config({})
    config = replace(
        defaults,
        database_url=database,
        feed_urls=(feed,),
        retry_attempts=2,
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
        fetch_limits=replace(defaults.fetch_limits, min_delay_seconds=0.001),
        telemetry_export_seconds=1,
        otlp_endpoint=os.environ.get(
            "NEWS_TEST_OTLP_ENDPOINT", "http://localhost:4318"
        ),
    )

    def done() -> bool:
        with psycopg.connect(database) as connection:
            return connection.execute(
                "SELECT (SELECT count(*) FROM articles) = 1 AND (SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'failed') = 1"
            ).fetchone() == (True,)

    async def run() -> None:
        assert (await services(config))["database"]["ok"] is True
        async with open_worker(config) as app:
            await consume_until(app, done)
            await app.run_worker_async(
                queues=["article_indexing"], wait=False, install_signal_handlers=False
            )
            good = next(
                job
                for job in await app.job_manager.list_jobs_async(
                    queue="article_ingestion"
                )
                if str(job.task_kwargs["url"]).endswith("/good")
            )
            repeated = await app.configure_task(
                "ingest_article", queue="article_ingestion"
            ).defer_async(**good.task_kwargs)
            await app.run_worker_async(
                queues=["article_ingestion"], wait=False, install_signal_handlers=False
            )
            assert (
                next(iter(await app.job_manager.list_jobs_async(id=repeated))).status
                == "succeeded"
            )

    asyncio.run(run())
    with psycopg.connect(database) as connection:
        index_parent = connection.execute(
            "SELECT args->>'traceparent' FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone()
        fetch_parent = connection.execute(
            "SELECT args->>'traceparent' FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND args->>'url' LIKE '%/good'"
        ).fetchone()
        failed_row = connection.execute(
            "SELECT id FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'failed'"
        ).fetchone()
        index_row = connection.execute(
            "SELECT id FROM procrastinate_jobs WHERE queue_name='article_indexing'"
        ).fetchone()
    assert (
        index_parent is not None
        and fetch_parent is not None
        and failed_row is not None
        and index_row is not None
    )
    failed_id = failed_row[0]
    article_trace = str(index_parent[0]).split("-")[1]
    feed_trace = str(fetch_parent[0]).split("-")[1]
    assert article_trace != feed_trace
    base = os.environ.get("NEWS_TEST_GRAFANA_URL", "http://localhost:3000")

    async def exported() -> None:
        async with original_client(base_url=base, timeout=3) as api:
            async with asyncio.timeout(30):
                while True:
                    trace = await api.get(
                        f"/api/datasources/proxy/uid/news-traces/api/traces/{article_trace}"
                    )
                    logs = await api.get(
                        "/api/datasources/proxy/uid/news-logs/loki/api/v1/query_range",
                        params={
                            "query": f'{{service_name="news-worker"}} |= "{key}"',
                            "limit": 100,
                        },
                    )
                    if trace.status_code == 200 and key in logs.text:
                        payload = trace.json()
                        spans = [
                            span
                            for batch in payload["batches"]
                            for scope in batch["scopeSpans"]
                            for span in scope["spans"]
                        ]
                        # The trace can be visible before every span has arrived.
                        if not {"job.ingest_article", "fetch", "extract", "store"} <= {
                            span["name"] for span in spans
                        } or not (
                            "trace_id" in logs.text and "dead_letter" in logs.text
                        ):
                            await asyncio.sleep(0.5)
                            continue
                        consumer = next(
                            span
                            for span in spans
                            if span["name"] == "job.ingest_article"
                        )
                        assert not consumer.get("parentSpanId")
                        assert (
                            base64.b64decode(consumer["links"][0]["traceId"]).hex()
                            == feed_trace
                        )
                        assert (
                            base64.b64decode(consumer["links"][0]["spanId"]).hex()
                            == str(fetch_parent[0]).split("-")[2]
                        )
                        assert "trace_id" in logs.text and "dead_letter" in logs.text
                        instance = next(
                            attribute["value"]["stringValue"]
                            for batch in payload["batches"]
                            for attribute in batch["resource"]["attributes"]
                            if attribute["key"] == "service.instance.id"
                        )
                        selector = "service_instance_id=" + json.dumps(instance)
                        queries = [
                            f"sum({name}{{{selector}}})"
                            for name in (
                                "news_retries_total",
                                "news_dead_letters_total",
                            )
                        ]
                        queries += [
                            f'sum(news_articles_total{{{selector},outcome="{outcome}"}})'
                            for outcome in ("stored", "duplicate", "failed", "indexed")
                        ]
                        queries.append(
                            f"sum(news_feed_to_searchable_seconds_count{{{selector}}})"
                        )
                        values = []
                        for query in queries:
                            result = await api.get(
                                "/api/datasources/proxy/uid/news-metrics/api/v1/query",
                                params={"query": query},
                            )
                            result.raise_for_status()
                            series = result.json()["data"]["result"]
                            if series:
                                values.append(float(series[0]["value"][1]))
                        if len(values) == len(queries):
                            assert values == [1, 1, 1, 1, 1, 1, 1]
                            index_search = await api.get(
                                "/api/datasources/proxy/uid/news-traces/api/search",
                                params={
                                    "q": "{ span.job_id = "
                                    + str(index_row[0])
                                    + " && resource.service.instance.id = "
                                    + json.dumps(instance)
                                    + " }"
                                },
                            )
                            index_search.raise_for_status()
                            indexed_traces = index_search.json()["traces"]
                            if len(indexed_traces) == 0:
                                await asyncio.sleep(0.5)
                                continue
                            assert len(indexed_traces) == 1
                            indexed_trace = await api.get(
                                "/api/datasources/proxy/uid/news-traces/api/traces/"
                                + indexed_traces[0]["traceID"]
                            )
                            if indexed_trace.status_code == 404:
                                await asyncio.sleep(0.5)
                                continue
                            indexed_trace.raise_for_status()
                            indexed_spans = [
                                span
                                for batch in indexed_trace.json()["batches"]
                                for scope in batch["scopeSpans"]
                                for span in scope["spans"]
                            ]
                            if not {"job.index_article", "embed", "index"} <= {
                                span["name"] for span in indexed_spans
                            }:
                                await asyncio.sleep(0.5)
                                continue
                            indexed_root = next(
                                span
                                for span in indexed_spans
                                if span["name"] == "job.index_article"
                            )
                            assert (
                                base64.b64decode(
                                    indexed_root["links"][0]["traceId"]
                                ).hex()
                                == article_trace
                            )
                            assert (
                                base64.b64decode(
                                    indexed_root["links"][0]["spanId"]
                                ).hex()
                                == str(index_parent[0]).split("-")[2]
                            )
                            indexed_attributes = {
                                a["key"]: a["value"] for a in indexed_root["attributes"]
                            }
                            assert (
                                int(indexed_attributes["job_id"]["intValue"])
                                == index_row[0]
                            )
                            assert int(indexed_attributes["attempt"]["intValue"]) == 1
                            attempts = await api.get(
                                "/api/datasources/proxy/uid/news-traces/api/search",
                                params={
                                    "q": f'{{ span.job_id = {failed_id} && span.source = "https://{key}.test/bad" }}'
                                },
                            )
                            attempts.raise_for_status()
                            found = attempts.json()["traces"]
                            if len(found) < 2:
                                await asyncio.sleep(0.5)
                                continue
                            assert len(found) == 2
                            numbers = []
                            attempt_trace_ids = set()
                            for summary in found:
                                attempt_trace_ids.add(int(summary["traceID"], 16))
                                response = await api.get(
                                    f"/api/datasources/proxy/uid/news-traces/api/traces/{summary['traceID']}"
                                )
                                if response.status_code == 404:
                                    break
                                response.raise_for_status()
                                root = next(
                                    (
                                        span
                                        for batch in response.json()["batches"]
                                        for scope in batch["scopeSpans"]
                                        for span in scope["spans"]
                                        if span["name"] == "job.ingest_article"
                                    ),
                                    None,
                                )
                                if root is None:
                                    break
                                attributes = {
                                    a["key"]: a["value"] for a in root["attributes"]
                                }
                                assert (
                                    int(attributes["job_id"]["intValue"]) == failed_id
                                )
                                numbers.append(int(attributes["attempt"]["intValue"]))
                                assert (
                                    base64.b64decode(root["links"][0]["traceId"]).hex()
                                    == feed_trace
                                )
                            if len(numbers) < 2:
                                await asyncio.sleep(0.5)
                                continue
                            assert sorted(numbers) == [1, 2]
                            failures = [
                                json.loads(line)
                                for stream in logs.json()["data"]["result"]
                                for _, line in stream["values"]
                                if json.loads(line).get("job_id") == failed_id
                                and json.loads(line).get("source")
                                == f"https://{key}.test/bad"
                            ]
                            if len(failures) < 2:
                                await asyncio.sleep(0.5)
                                continue
                            assert sorted(
                                (record["attempt"], record["outcome"])
                                for record in failures
                            ) == [(1, "retry"), (2, "dead_letter")]
                            assert {
                                int(record["trace_id"], 16) for record in failures
                            } == attempt_trace_ids
                            break
                    await asyncio.sleep(0.5)

    asyncio.run(exported())


def test_unavailable_exporter_does_not_stop_ingestion(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    original_client = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/feed":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=(PAGES.parent / "feeds/two-entries.xml").read_bytes(),
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=(PAGES / "nasa.html").read_bytes(),
        )

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    defaults = load_config({})
    config = replace(
        defaults,
        database_url=database,
        feed_urls=("https://example.test/feed",),
        otlp_endpoint="http://127.0.0.1:1",
        telemetry_export_seconds=1,
        fetch_limits=replace(defaults.fetch_limits, min_delay_seconds=0.001),
    )

    async def run() -> None:
        async with open_worker(config) as app:

            def done() -> bool:
                with psycopg.connect(database) as connection:
                    return connection.execute(
                        "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'succeeded'"
                    ).fetchone() == (2,)

            await consume_until(app, done)
            await app.run_worker_async(
                queues=["article_indexing"], wait=False, install_signal_handlers=False
            )
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT count(*) FROM articles WHERE embedding IS NOT NULL"
                ).fetchone() == (1,)
                assert connection.execute(
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_indexing' AND status='succeeded'"
                ).fetchone() == (1,)

    asyncio.run(run())
