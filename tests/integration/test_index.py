import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import psycopg
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pgvector import Vector
from procrastinate import PsycopgConnector
from procrastinate.exceptions import ConnectorException

from news_search.config import load_config
from news_search.model import Article
from news_search.process.dedup import content_hash
from news_search.storage.migrate import migrate
from news_search.telemetry import Telemetry
from news_search.wiring.admin import open_admin
from news_search.wiring.embedding import build_index
from news_search.wiring.rebuild import prepare_embedding_rebuild
from news_search.wiring.worker import open_worker
from tests.contract.index_suite import check_index, check_ranked_lists
from tests.storage_support import storing


def test_new_and_replacement_pool_connections_adapt_vectors(database: str) -> None:
    migrate(database)
    config = replace(load_config({}), database_url=database, feed_urls=())

    async def roundtrip(
        connection: psycopg.AsyncConnection[tuple[object, ...]],
    ) -> None:
        row = await (
            await connection.execute(
                "SELECT %s::vector::text", (Vector([1.0, 0.0, 0.0]),)
            )
        ).fetchone()
        assert row == ("[1,0,0]",)

    async def scenario() -> None:
        async with open_admin(config) as app:
            connector = app.connector
            assert isinstance(connector, PsycopgConnector)
            async with (
                connector.pool.connection() as first,
                connector.pool.connection() as second,
            ):
                await roundtrip(first)
                await roundtrip(second)
                await first.close()
                await second.close()
            async with connector.pool.connection() as replacement:
                await roundtrip(replacement)

    asyncio.run(scenario())


def test_word_search_is_generated_and_vector_writes_are_conditional(
    database: str,
) -> None:
    migrate(database)

    async def scenario() -> None:
        async with storing(database) as store:
            article = Article(
                "Running satellites",
                "The satellites orbit Earth.",
                "https://example.test/a",
                "a" * 64,
                "https://example.test/feed",
                datetime.now(UTC),
            )
            assert await store.save_article(article, None)
            index = build_index(store.pool)
            ids = await index.search_words("RUNNING satellite", limit=10)
            assert len(ids) == 1
            await check_index(index, ids[0], article.content_hash)
            vector = (1.0,) + (0.0,) * 383
            assert not await index.write_embedding(ids[0], article.content_hash, vector)
            assert await index.search_vectors(vector, limit=10) == ids
            assert await store.save_article(
                replace(
                    article,
                    title="Ocean tides",
                    text="Water rises.",
                    content_hash="b" * 64,
                ),
                None,
            )
            assert await index.search_words("satellite", limit=10) == ()
            assert await index.search_words("ocean", limit=10) == ids
            assert await index.search_vectors(vector, limit=10) == ()
            assert not await index.write_embedding(ids[0], article.content_hash, vector)
            assert await index.write_embedding(ids[0], "b" * 64, vector)
            with psycopg.connect(database) as connection:
                connection.execute(
                    "UPDATE articles SET title = NULL, text = 'Forests are growing.'"
                )
            assert await index.search_words("forest", limit=10) == ids
            async with store.pool.connection() as connection:
                await connection.execute("SET LOCAL enable_seqscan = off")
                plan = await (
                    await connection.execute(
                        "EXPLAIN SELECT id FROM articles WHERE word_index @@ plainto_tsquery('english', 'forest')"
                    )
                ).fetchall()
                assert "articles_words" in str(plan)

    asyncio.run(scenario())


def test_interrupted_rebuild_recovers_pages_and_links_consumers(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    with psycopg.connect(database) as connection:
        connection.execute(
            "INSERT INTO articles(canonical_url,title,text,content_hash,feed_url,first_seen_at) SELECT 'https://example.test/' || n, 'Forests', 'Trees grow', repeat('a',64), 'https://example.test/feed', now() FROM generate_series(1,260) n"
        )
        connection.execute(
            "CREATE FUNCTION stop_rebuild() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF (NEW.args->>'article_id')::bigint > 256 THEN RAISE EXCEPTION 'injected rebuild interruption'; END IF; RETURN NEW; END $$"
        )
        connection.execute(
            "CREATE TRIGGER stop_rebuild BEFORE INSERT ON procrastinate_jobs FOR EACH ROW EXECUTE FUNCTION stop_rebuild()"
        )
        before = connection.execute(
            "SELECT id,canonical_url,title,text,content_hash,first_seen_at FROM articles ORDER BY id"
        ).fetchall()
    spans = InMemorySpanExporter()
    traces, metrics = TracerProvider(), MeterProvider()
    traces.add_span_processor(SimpleSpanProcessor(spans))
    telemetry = Telemetry(traces, metrics)

    @contextmanager
    def observe(endpoint: str | None, *, export_seconds: float) -> Iterator[Telemetry]:
        yield telemetry

    monkeypatch.setattr("news_search.wiring.rebuild.open_telemetry", observe)
    monkeypatch.setattr("news_search.wiring.worker.open_telemetry", observe)
    config = replace(load_config({}), database_url=database, feed_urls=())

    async def scenario() -> None:
        with pytest.raises(ConnectorException):
            await prepare_embedding_rebuild(config)
        with psycopg.connect(database) as connection:
            assert connection.execute(
                "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_indexing'"
            ).fetchone() == (256,)
            connection.execute("DROP TRIGGER stop_rebuild ON procrastinate_jobs")
        assert await prepare_embedding_rebuild(config) == 260
        with psycopg.connect(database) as connection:
            assert connection.execute(
                """
                SELECT reltuples = (SELECT count(*) FROM procrastinate_jobs),
                       reloptions @> ARRAY['autovacuum_analyze_threshold=25',
                                            'autovacuum_analyze_scale_factor=0.01']
                FROM pg_class WHERE oid = 'procrastinate_jobs'::regclass
                """
            ).fetchone() == (True, True)
            assert connection.execute(
                "SELECT last_analyze IS NOT NULL FROM pg_stat_user_tables WHERE relid = 'procrastinate_jobs'::regclass"
            ).fetchone() == (True,)
            parents = connection.execute(
                "SELECT args->>'traceparent' FROM procrastinate_jobs WHERE queue_name='article_indexing' AND (args->>'article_id')::bigint=260"
            ).fetchall()
            assert len(parents) == 1 and parents[0][0] is not None
        async with open_worker(config) as app:
            await app.run_worker_async(
                queues=["article_indexing"], wait=False, install_signal_handlers=False
            )
        with psycopg.connect(database) as connection:
            assert (
                connection.execute(
                    "SELECT id,canonical_url,title,text,content_hash,first_seen_at FROM articles ORDER BY id"
                ).fetchall()
                == before
            )
            assert connection.execute(
                "SELECT count(*) FROM articles WHERE embedding IS NOT NULL"
            ).fetchone() == (260,)
            assert connection.execute(
                "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_ingestion' OR status='failed'"
            ).fetchone() == (0,)
        async with storing(database) as store:
            assert (
                len(await build_index(store.pool).search_words("forest", limit=300))
                == 260
            )

    try:
        asyncio.run(scenario())
        producers = [
            span for span in spans.get_finished_spans() if span.name == "index.rebuild"
        ]
        producer = producers[-1].context
        assert producer is not None
        assert any(
            link.context.trace_id == producer.trace_id
            and link.context.span_id == producer.span_id
            for span in spans.get_finished_spans()
            if span.name == "job.index_article"
            for link in span.links
        )
    finally:
        traces.shutdown()
        metrics.shutdown()


@pytest.mark.parametrize(
    ("title", "text"),
    [
        ("An ocean storm reaches the coast.", "A spacecraft explores Jupiter."),
        ("Space mission", "An ocean storm reaches the coast."),
    ],
)
def test_title_or_body_change_reembeds_once(
    database: str, title: str, text: str
) -> None:
    migrate(database)
    config = replace(load_config({}), database_url=database, feed_urls=())

    async def scenario() -> None:
        async with storing(database) as store, open_worker(config) as app:
            article = Article(
                "Space mission",
                "A spacecraft explores Jupiter.",
                "https://example.test/a",
                content_hash("Space mission", "A spacecraft explores Jupiter."),
                "https://example.test/feed",
                datetime.now(UTC),
            )
            assert await store.save_article(article, None)
            await app.run_worker_async(
                queues=["article_indexing"], wait=False, install_signal_handlers=False
            )
            with psycopg.connect(database) as connection:
                before = connection.execute(
                    "SELECT embedding::text FROM articles"
                ).fetchone()
                assert before is not None and before[0] is not None
            changed = replace(article, title=title, text=text)
            changed = replace(
                changed, content_hash=content_hash(changed.title, changed.text)
            )
            assert await store.save_article(changed, None)
            assert not await store.save_article(changed, None)
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT embedding FROM articles"
                ).fetchone() == (None,)
            await app.run_worker_async(
                queues=["article_indexing"], wait=False, install_signal_handlers=False
            )
            with psycopg.connect(database) as connection:
                after = connection.execute(
                    "SELECT embedding::text FROM articles"
                ).fetchone()
                assert after is not None and after[0] is not None and after != before
                assert connection.execute(
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_indexing' AND status='succeeded'"
                ).fetchone() == (2,)

    asyncio.run(scenario())


def test_model_mismatch_has_a_remedy_and_rebuild_can_clear_it(database: str) -> None:
    migrate(database)

    async def scenario() -> None:
        async with storing(database) as store:
            article = Article(
                "Title",
                "Body",
                "https://example.test/a",
                "a" * 64,
                "https://example.test/feed",
                datetime.now(UTC),
            )
            await store.save_article(article, None)
            index = build_index(store.pool)
            await index.require_model()
            ids = await index.search_words("body", limit=10)
            await index.write_embedding(
                ids[0], article.content_hash, (1.0,) + (0.0,) * 383
            )
            with psycopg.connect(database) as connection:
                connection.execute(
                    "UPDATE articles SET embedding_model = 'another-model'"
                )
            with pytest.raises(RuntimeError, match="rebuild"):
                await index.require_model()
            assert await store.prepare_embedding_rebuild(None) == 1
            await index.require_model()
            assert await index.search_vectors((1.0,) + (0.0,) * 383, limit=10) == ()
            assert await index.search_words("body", limit=10) == ids

    asyncio.run(scenario())


def test_native_index_task_retries_and_rebuilds_without_fetching(database: str) -> None:
    migrate(database)
    config = replace(load_config({}), database_url=database, feed_urls=())

    async def scenario() -> None:
        async with storing(database) as store:
            article = Article(
                "Space mission",
                "A spacecraft explores Jupiter.",
                "https://example.test/a",
                content_hash("Space mission", "A spacecraft explores Jupiter."),
                "https://example.test/feed",
                datetime.now(UTC),
            )
            await store.save_article(article, None)
            with psycopg.connect(database) as connection:
                connection.execute(
                    "CREATE FUNCTION reject_vector() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected vector failure'; END $$"
                )
                connection.execute(
                    "CREATE TRIGGER reject_vector BEFORE UPDATE OF embedding ON articles FOR EACH ROW EXECUTE FUNCTION reject_vector()"
                )
            async with open_worker(config) as app:
                await app.run_worker_async(
                    queues=["article_indexing"],
                    wait=False,
                    install_signal_handlers=False,
                )
                failed = list(
                    await app.job_manager.list_jobs_async(
                        queue="article_indexing", status="failed"
                    )
                )
                assert len(failed) == 1
                with psycopg.connect(database) as connection:
                    assert connection.execute(
                        "SELECT embedding FROM articles"
                    ).fetchone() == (None,)
                    connection.execute("DROP TRIGGER reject_vector ON articles")
                await app.job_manager.retry_job(failed[0])
                await app.run_worker_async(
                    queues=["article_indexing"],
                    wait=False,
                    install_signal_handlers=False,
                )
                with psycopg.connect(database) as connection:
                    before = connection.execute(
                        "SELECT embedding::text FROM articles"
                    ).fetchone()
                    assert before is not None and before[0] is not None
                index = build_index(store.pool)
                assert await index.search_words("space", limit=10)
                assert await store.prepare_embedding_rebuild(None) == 1
                await app.run_worker_async(
                    queues=["article_indexing"],
                    wait=False,
                    install_signal_handlers=False,
                )
                with psycopg.connect(database) as connection:
                    assert (
                        connection.execute(
                            "SELECT embedding::text FROM articles"
                        ).fetchone()
                        == before
                    )
                    assert connection.execute(
                        "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_ingestion'"
                    ).fetchone() == (0,)
                    assert connection.execute(
                        "SELECT count(*) FROM procrastinate_jobs WHERE queue_name='article_indexing' AND status='succeeded'"
                    ).fetchone() == (2,)

    asyncio.run(scenario())


def test_ranked_candidates_respect_order_and_limit(database: str) -> None:
    migrate(database)

    async def scenario() -> None:
        async with storing(database) as store:
            for number, (title, body) in enumerate(
                (
                    ("Space", "weather weather sky"),
                    ("Weather", "weather weather weather"),
                    ("Ocean", "weather clouds"),
                )
            ):
                await store.save_article(
                    Article(
                        title,
                        body,
                        f"https://example.test/{number}",
                        "a" * 64,
                        "https://example.test/feed",
                        datetime.now(UTC),
                    ),
                    None,
                )
            with psycopg.connect(database) as connection:
                ids = tuple(
                    row[0]
                    for row in connection.execute(
                        "SELECT id FROM articles ORDER BY id"
                    ).fetchall()
                )
            assert len(ids) == 3
            await check_ranked_lists(
                build_index(store.pool), (ids[0], ids[1], ids[2]), "a" * 64
            )

    asyncio.run(scenario())
