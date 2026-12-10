import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg
import pytest
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from news_search.api.app import create_app
from news_search.cli import main
from news_search.config import load_config
from news_search.model import Article
from news_search.process.dedup import content_hash
from news_search.storage.migrate import migrate
from news_search.wiring.search import open_search, open_search_index
from news_search.wiring.worker import open_worker
from tests.storage_support import storing

SEEN = datetime(2026, 12, 5, 15, 54, tzinfo=UTC)


def database_url(database: str) -> str:
    params = conninfo_to_dict(database)
    user, password, name = (
        quote(str(params[key]), safe="") for key in ("user", "password", "dbname")
    )
    return f"postgresql://{user}:{password}@{params['host']}:{params['port']}/{name}"


def run_news(database: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["news", *args],
        env={
            **os.environ,
            "NEWS_SEARCH_DATABASE_URL": database_url(database),
            "NEWS_DATABASE_URL": "postgresql://news:news@127.0.0.1:1/wrong",
            "NEWS_OTLP_ENDPOINT": "",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


async def ingest(database: str, articles: list[dict[str, str]]) -> None:
    config = replace(load_config({}), database_url=database, feed_urls=())
    async with storing(database) as store:
        for article in articles:
            title, text, url = article["title"], article["text"], article["url"]
            await store.save_article(
                Article(title, text, url, content_hash(title, text), url, SEEN), None
            )
    async with open_worker(config) as worker:
        await worker.run_worker_async(
            queues=["article_indexing"], wait=False, install_signal_handlers=False
        )


def test_api_and_cli_return_same_results_from_search_database(database: str) -> None:
    migrate(database)
    url = "https://example.test/space"
    text = "A spacecraft reached Jupiter to investigate an icy moon."
    config = replace(
        load_config({}),
        search_database_url=database,
        database_url="postgresql://news:news@127.0.0.1:1/wrong",
        otlp_endpoint="http://127.0.0.1:1",
        telemetry_export_seconds=0.01,
    )
    app = create_app(
        partial(open_search, config), concurrency=config.search_concurrency
    )

    async def scenario() -> list[dict[str, str]]:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            assert (await client.get("/search", params={"q": "space"})).json() == []
            for params in ({}, {"q": " "}, {"q": "x" * 501}):
                assert (await client.get("/search", params=params)).status_code == 422
            await ingest(database, [{"title": "Europa", "text": text, "url": url}])
            response = await client.get("/search", params={"q": "  Jupiter  "})
            assert response.status_code == 200
            return [
                {
                    "title": hit["title"],
                    "url": hit["url"],
                    "first_seen_at": hit["first_seen_at"],
                }
                for hit in response.json()
            ]

    expected = [{"title": "Europa", "url": url, "first_seen_at": SEEN.isoformat()}]
    assert asyncio.run(scenario()) == expected
    cli = run_news(database, "search", "  Jupiter  ")
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout) == expected
    assert run_news(database, "doctor", "--search").returncode == 0
    assert run_news(database, "search", " ").returncode == 2

    with psycopg.connect(database) as connection:
        connection.execute("UPDATE articles SET embedding_model = 'incompatible'")

    async def start_api() -> None:
        async with app.router.lifespan_context(app):
            pytest.fail("API must refuse incompatible stored vectors")

    with pytest.raises(RuntimeError, match="mismatch"):
        asyncio.run(start_api())
    doctor = run_news(database, "doctor", "--search")
    assert doctor.returncode == 1
    assert "rebuild" in doctor.stdout


def test_open_api_replaces_connections_terminated_by_postgres(database: str) -> None:
    migrate(database)
    config = replace(load_config({}), search_database_url=database)
    app = create_app(
        partial(open_search, config), concurrency=config.search_concurrency
    )

    async def scenario() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            assert (
                await client.get("/search", params={"q": "space"})
            ).status_code == 200
            with psycopg.connect(database) as connection:
                killed = connection.execute(
                    "SELECT pg_terminate_backend(pid, 1000) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                ).fetchall()
                assert killed == [(True,)]
            response = await client.get("/search", params={"q": "space"})
            assert response.status_code == 200
            assert response.json() == []

    asyncio.run(scenario())


def test_known_item_evaluation_uses_committed_baseline(database: str) -> None:
    migrate(database)
    articles = json.loads(Path("eval/articles.json").read_text(encoding="utf-8"))
    asyncio.run(ingest(database, articles))
    result = run_news(database, "eval")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "matched": 20,
        "total": 20,
        "missed": [],
        "passed": True,
    }

    with psycopg.connect(database) as connection:
        connection.execute("DELETE FROM articles")
    result = run_news(database, "eval")
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads(result.stdout)["matched"] == 0


def test_search_pool_uses_wider_hnsw_search_for_fifty_candidates(database: str) -> None:
    migrate(database)
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute(
            sql.SQL("ALTER DATABASE {} SET enable_seqscan TO off").format(
                sql.Identifier(str(conninfo_to_dict(database)["dbname"]))
            )
        )
        connection.execute(
            """
            INSERT INTO articles (canonical_url, text, content_hash, feed_url, first_seen_at,
                                  embedding, embedding_model, embedding_dimension)
            SELECT 'https://example.test/' || n, 'test', 'hash', 'https://example.test', now(),
                   (ARRAY[1.0, n / 100.0] || array_fill(0.0, ARRAY[382]))::vector,
                   'sentence-transformers/all-MiniLM-L6-v2', 384
            FROM generate_series(1, 60) AS n
            """
        )
    config = replace(load_config({}), search_database_url=database)

    async def scenario() -> None:
        async with open_search_index(config) as index:
            async with index.pool.connection() as connection:
                cursor = await connection.execute("SHOW hnsw.ef_search")
                assert await cursor.fetchone() == ("800",)
            assert (
                len(await index.search_vectors((1.0,) + (0.0,) * 383, limit=50)) == 50
            )

    asyncio.run(scenario())


def test_cli_search_exports_under_its_own_service(
    database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migrate(database)
    monkeypatch.setattr(sys, "argv", ["news", "search", "Europa"])
    monkeypatch.setenv("NEWS_SEARCH_DATABASE_URL", database_url(database))
    monkeypatch.setenv("NEWS_OTLP_ENDPOINT", "http://127.0.0.1:1")
    services: list[object] = []

    def export(
        exporter: OTLPSpanExporter, spans: Sequence[ReadableSpan]
    ) -> SpanExportResult:
        services.extend(
            span.resource.attributes["service.name"]
            for span in spans
            if span.name == "search" and span.resource is not None
        )
        return SpanExportResult.SUCCESS

    monkeypatch.setattr(OTLPSpanExporter, "export", export)
    assert main() == 0
    assert services == ["news-cli"]
