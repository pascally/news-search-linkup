import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx
import psycopg
import pytest
from procrastinate.worker import Worker
from psycopg.rows import dict_row

from news_search.config import load_config
from news_search.model import Article, FeedItem, FetchResponse
from news_search.storage.migrate import migrate
from news_search.wiring.worker import open_worker
from scripts.bench_discovery import discover
from tests.extraction_support import NASA_TEXT, NASA_URL, PAGES
from tests.storage_support import storing

FEEDS = Path(__file__).parents[1] / "fixtures/feeds"


def test_recovery_and_index_jobs_are_claimed_ahead_of_fetches(database: str) -> None:
    migrate(database)
    config = replace(load_config({}), database_url=database, feed_urls=())
    feed = "https://example.test/feed"
    first_seen = datetime.now(UTC)

    async def claim_order() -> list[str]:
        async with storing(database) as store:
            await store.record_discoveries(
                feed,
                FetchResponse(feed, b"", 200, None, None),
                (FeedItem("https://example.test/pending", feed, first_seen),),
                None,
            )
            await store.save_article(
                Article("Title", "Text", NASA_URL, "a" * 64, feed, first_seen), None
            )
            assert await store.prepare_embedding_rebuild(None) == 1
        async with open_worker(config) as app:
            await app.configure_task("recover_stalled_jobs").defer_async(timestamp=0)
            manager = app.job_manager
            worker_id = await manager.register_worker()
            try:
                claimed: list[str] = []
                for _ in range(4):
                    job = await manager.fetch_job(
                        queues=[
                            "feed_poll",
                            "article_ingestion",
                            "article_indexing",
                            "maintenance",
                        ],
                        worker_id=worker_id,
                    )
                    assert job is not None
                    claimed.append(job.task_name)
                return claimed
            finally:
                await manager.unregister_worker(worker_id)

    assert asyncio.run(claim_order()) == [
        "recover_stalled_jobs",
        "index_article",
        "index_article",
        "ingest_article",
    ]


def test_bulk_discovery_queues_fetch_jobs_for_later(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    original_client = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        assert request.url.path == "/feed"
        return httpx.Response(
            200,
            headers={"Content-Type": "application/rss+xml"},
            content=(FEEDS / "two-entries.xml").read_bytes(),
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_: original_client(transport=httpx.MockTransport(respond)),
    )
    config = replace(
        load_config({}), database_url=database, feed_urls=("https://example.test/feed",)
    )
    asyncio.run(discover(config))
    with psycopg.connect(database) as connection:
        assert connection.execute(
            "SELECT status, count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' GROUP BY status"
        ).fetchall() == [("todo", 2)]
        assert connection.execute("SELECT count(*) FROM articles").fetchone() == (0,)


def test_worker_replays_saved_inputs_and_keeps_conditional_state(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    calls: list[httpx.Request] = []
    original_client = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/broken":
            return httpx.Response(503)
        if request.url.path == "/feed":
            if request.headers.get("If-None-Match") in {"v1", "v2"}:
                assert request.headers["If-Modified-Since"] == "yesterday"
                return httpx.Response(304, headers={"ETag": "v2"})
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/rss+xml",
                    "ETag": "v1",
                    "Last-Modified": "yesterday",
                },
                content=(FEEDS / "two-entries.xml").read_bytes(),
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=(PAGES / "nasa.html").read_bytes(),
        )

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    config = replace(
        load_config({}),
        database_url=database,
        feed_urls=("https://broken.test/broken", "https://healthy.test/feed"),
        retry_attempts=1,
        fetch_limits=replace(load_config({}).fetch_limits, min_delay_seconds=0.001),
    )

    async def drain() -> None:
        async with open_worker(config) as app:
            worker = Worker(
                app=app,
                queues=["feed_poll", "article_ingestion"],
                concurrency=2,
                install_signal_handlers=False,
            )
            run = cast(Callable[[], Coroutine[object, object, None]], worker.run)
            stop = cast(Callable[[], None], worker.stop)
            running = asyncio.create_task(run())
            try:
                async with asyncio.timeout(5):
                    while True:
                        async with await psycopg.AsyncConnection.connect(
                            database
                        ) as connection:
                            row = await (
                                await connection.execute(
                                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name IN ('feed_poll', 'article_ingestion') AND (status = 'doing' OR (status = 'todo' AND (scheduled_at IS NULL OR scheduled_at <= now())))"
                                )
                            ).fetchone()
                        if row == (0,):
                            break
                        await asyncio.sleep(0.01)
            finally:
                stop()
                await running

    asyncio.run(drain())
    with psycopg.connect(database, row_factory=dict_row) as connection:
        articles = connection.execute("SELECT * FROM articles").fetchall()
        assert len(articles) == 1
        assert (articles[0]["canonical_url"], articles[0]["text"]) == (
            NASA_URL,
            NASA_TEXT,
        )
        first_seen = articles[0]["first_seen_at"]
        assert connection.execute(
            "SELECT count(*) AS n FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone() == {"n": 1}
        assert connection.execute(
            "SELECT count(*) AS n FROM procrastinate_jobs WHERE status = 'failed'"
        ).fetchone() == {"n": 1}
        assert connection.execute(
            "SELECT count(*) AS n FROM procrastinate_jobs WHERE queue_name = 'feed_poll' AND status = 'todo' AND scheduled_at > now()"
        ).fetchone() == {"n": 2}
        # Bring the next durable polls forward, as though five minutes had elapsed.
        connection.execute(
            "UPDATE procrastinate_jobs SET scheduled_at = now() WHERE queue_name = 'feed_poll' AND status = 'todo'"
        )
    asyncio.run(drain())
    with psycopg.connect(database, row_factory=dict_row) as connection:
        assert connection.execute("SELECT first_seen_at FROM articles").fetchone() == {
            "first_seen_at": first_seen
        }
        assert connection.execute(
            "SELECT count(*) AS n FROM discoveries"
        ).fetchone() == {"n": 2}
        assert connection.execute(
            "SELECT count(*) AS n FROM procrastinate_jobs WHERE queue_name = 'article_ingestion'"
        ).fetchone() == {"n": 2}
        assert connection.execute(
            "SELECT count(*) AS n FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone() == {"n": 1}
        connection.execute(
            "UPDATE procrastinate_jobs SET scheduled_at = now() WHERE queue_name = 'feed_poll' AND status = 'todo'"
        )
    asyncio.run(drain())
    feeds = [request for request in calls if request.url.path == "/feed"]
    assert len(feeds) == 3 and feeds[-1].headers["If-None-Match"] == "v2"
    assert (
        len(
            [
                r
                for r in calls
                if r.url.host == "healthy.test" and r.url.path == "/robots.txt"
            ]
        )
        == 3
    )


def test_worker_refuses_an_unmigrated_database(database: str) -> None:
    config = replace(load_config({}), database_url=database)

    async def run() -> None:
        with pytest.raises(RuntimeError, match="news migrate"):
            async with open_worker(config):
                pytest.fail("Worker started without a schema")

    asyncio.run(run())


def test_one_waiting_site_leaves_job_capacity_for_a_healthy_feed(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from news_search.model import FeedItem, FetchResponse

    migrate(database)
    original_client = httpx.AsyncClient

    async def run() -> None:
        healthy = asyncio.Event()
        bad = asyncio.Event()
        release = asyncio.Event()

        async def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            if request.url.host == "waiting.test":
                bad.set()
                await release.wait()
                return httpx.Response(
                    200, headers={"Content-Type": "text/html"}, content=b""
                )
            healthy.set()
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=(FEEDS / "empty.xml").read_bytes(),
            )

        def client(**kwargs: object) -> httpx.AsyncClient:
            return original_client(transport=httpx.MockTransport(respond))

        monkeypatch.setattr(httpx, "AsyncClient", client)
        async with storing(database) as store:
            await store.record_discoveries(
                "https://waiting.test/feed",
                FetchResponse("https://waiting.test/feed", b"", 200, None, None),
                tuple(
                    FeedItem(
                        f"https://waiting.test/{number}",
                        "https://waiting.test/feed",
                        datetime.now(UTC),
                    )
                    for number in range(8)
                ),
                None,
            )
        config = replace(
            load_config({}),
            database_url=database,
            feed_urls=("https://healthy.test/feed",),
            fetch_limits=replace(load_config({}).fetch_limits, min_delay_seconds=0.001),
        )
        async with open_worker(config) as app:
            worker = Worker(
                app=app,
                queues=["feed_poll", "article_ingestion"],
                concurrency=2,
                install_signal_handlers=False,
                shutdown_graceful_timeout=0.01,
            )
            run_worker = cast(Callable[[], Coroutine[object, object, None]], worker.run)
            stop = cast(Callable[[], None], worker.stop)
            running = asyncio.create_task(run_worker())
            try:
                async with asyncio.timeout(2):
                    await bad.wait()
                    await healthy.wait()
                assert not release.is_set()
            finally:
                stop()
                await running

    asyncio.run(run())
