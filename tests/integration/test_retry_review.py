import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import psycopg
import pytest

from news_search.config import load_config
from news_search.model import Article, FeedItem, FetchResponse
from news_search.storage.migrate import migrate
from news_search.wiring.worker import open_worker
from tests.extraction_support import PAGES
from tests.reliability_support import consume_until
from tests.storage_support import storing

FEED = "https://healthy.test/feed"
BAD = "https://broken.test/article"
GOOD = "https://healthy.test/article"
NOW = datetime(2026, 12, 6, tzinfo=UTC)
EMPTY_FEED = PAGES.parent / "feeds/empty.xml"


@pytest.mark.parametrize(
    ("failure", "expected_attempts", "expected_requests"),
    [
        ("400", 1, 1),
        ("403", 1, 1),
        ("404", 1, 1),
        ("410", 1, 1),
        ("robots", 1, 0),
        ("content", 1, 1),
        ("size", 1, 1),
        ("empty", 1, 1),
        ("408", 3, 3),
        ("429", 3, 3),
        ("500", 3, 3),
        ("503", 3, 3),
        ("599", 3, 3),
        ("timeout", 3, 3),
        ("connection", 3, 3),
        ("robots-timeout", 3, 0),
    ],
)
def test_only_transient_fetch_failures_retry_and_healthy_work_succeeds(
    database: str,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    expected_attempts: int,
    expected_requests: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    migrate(database)
    caplog.set_level(logging.WARNING)
    original_client = httpx.AsyncClient
    requests: list[httpx.Request] = []
    page = (PAGES / "nasa.html").read_bytes()

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            if request.url.host == "broken.test":
                if failure == "robots":
                    return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
                if failure == "robots-timeout":
                    raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if str(request.url) == FEED:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=EMPTY_FEED.read_bytes(),
            )
        if str(request.url) == BAD:
            if failure == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if failure == "connection":
                raise httpx.ConnectError("connection lost", request=request)
            if failure.isdigit():
                return httpx.Response(int(failure), headers={"Retry-After": "0"})
            if failure == "content":
                return httpx.Response(200, headers={"Content-Type": "application/pdf"})
            if failure == "size":
                return httpx.Response(
                    200, headers={"Content-Type": "text/html"}, content=page + page
                )
            if failure == "empty":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html"},
                    content=(PAGES.parent / "http/empty.html").read_bytes(),
                )
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=page)

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    defaults = load_config({})
    config = replace(
        defaults,
        database_url=database,
        feed_urls=(FEED,),
        retry_attempts=3,
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
        fetch_limits=replace(
            defaults.fetch_limits, min_delay_seconds=0.001, max_bytes=len(page) + 1
        ),
    )

    def finished() -> bool:
        with psycopg.connect(database) as connection:
            return connection.execute(
                "SELECT (SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'failed') = 1 AND (SELECT count(*) FROM articles) = 1"
            ).fetchone() == (True,)

    async def run() -> None:
        async with storing(database) as store:
            await store.record_discoveries(
                FEED,
                FetchResponse(FEED, b"", 200, None, None),
                (FeedItem(BAD, FEED, NOW), FeedItem(GOOD, FEED, NOW)),
                None,
            )
        async with open_worker(config) as app:
            await consume_until(app, finished)
            failed = list(
                await app.job_manager.list_jobs_async(
                    queue="article_ingestion", status="failed"
                )
            )
            assert len(failed) == 1 and failed[0].attempts == expected_attempts
            assert failed[0].task_kwargs["url"] == BAD

    asyncio.run(run())
    assert len([r for r in requests if str(r.url) == BAD]) == expected_requests
    if failure == "robots-timeout":
        assert len([r for r in requests if r.url.host == "broken.test"]) == 3
    with psycopg.connect(database) as connection:
        failed_row = connection.execute(
            "SELECT id FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'failed'"
        ).fetchone()
        assert failed_row is not None
        outcomes = [
            record
            for record in caplog.records
            if record.name == "news_search.ingest"
            and getattr(record, "job_id", None) == failed_row[0]
        ]
        assert [
            (getattr(record, "attempt", None), getattr(record, "outcome", None))
            for record in outcomes
        ] == [
            (attempt, "retry" if attempt < expected_attempts else "dead_letter")
            for attempt in range(1, expected_attempts + 1)
        ]
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone() == (1,)


def test_recovered_completed_discovery_succeeds_without_fetch_or_extraction(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    original_client = httpx.AsyncClient
    requests: list[httpx.Request] = []
    extractions: list[object] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "broken.test":
            raise AssertionError("A completed discovery contacted its publisher")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(
            200,
            headers={"Content-Type": "application/rss+xml"},
            content=EMPTY_FEED.read_bytes(),
        )

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    def extract(page: object) -> None:
        extractions.append(page)
        raise AssertionError("A completed discovery repeated extraction")

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr("news_search.wiring.ingest.extract", extract)
    config = replace(
        load_config({}),
        database_url=database,
        feed_urls=(FEED,),
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
    )

    async def run() -> None:
        async with storing(database) as store:
            await store.record_discoveries(
                FEED,
                FetchResponse(FEED, b"", 200, None, None),
                (FeedItem(BAD, FEED, NOW),),
                None,
            )
        async with open_worker(config) as app:
            dead = await app.job_manager.register_worker()
            job = await app.job_manager.fetch_job(
                queues=["article_ingestion"], worker_id=dead
            )
            assert job is not None and job.id is not None
            job_id = job.id
            async with storing(database) as store:
                await store.save_article(
                    Article(
                        "Saved",
                        "Saved text",
                        "https://canonical.test/a",
                        "a" * 64,
                        FEED,
                        NOW,
                    ),
                    None,
                    discovered_url=BAD,
                )
            with psycopg.connect(database) as connection:
                connection.execute(
                    "UPDATE procrastinate_workers SET last_heartbeat = now() - interval '120 seconds' WHERE id = %s",
                    (dead,),
                )
        async with open_worker(config) as app:

            def finished() -> bool:
                with psycopg.connect(database) as connection:
                    return connection.execute(
                        "SELECT status IN ('succeeded', 'failed') FROM procrastinate_jobs WHERE id = %s",
                        (job_id,),
                    ).fetchone() == (True,)

            await consume_until(app, finished)
            recovered = next(iter(await app.job_manager.list_jobs_async(id=job_id)))
            assert recovered.status == "succeeded"

    asyncio.run(run())
    assert not [r for r in requests if r.url.host == "broken.test"]
    assert extractions == []
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM articles").fetchone() == (1,)
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT first_seen_at FROM discoveries WHERE url = %s", (BAD,)
        ).fetchone() == (NOW,)


@pytest.mark.parametrize("status", [404, 503])
def test_terminal_poll_failure_still_schedules_one_regular_cycle(
    database: str, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    migrate(database)
    original_client = httpx.AsyncClient
    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests += 1
        return httpx.Response(status)

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    defaults = load_config({})
    config = replace(
        defaults,
        database_url=database,
        feed_urls=(FEED,),
        retry_attempts=3,
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
        fetch_limits=replace(defaults.fetch_limits, min_delay_seconds=0.001),
    )

    async def run() -> None:
        async with open_worker(config) as app:

            def failed() -> bool:
                with psycopg.connect(database) as connection:
                    return connection.execute(
                        "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'feed_poll' AND status = 'failed'"
                    ).fetchone() == (1,)

            await consume_until(app, failed)
            pending = list(
                await app.job_manager.list_jobs_async(queue="feed_poll", status="todo")
            )
            assert len(pending) == 1 and pending[0].scheduled_at is not None
            assert pending[0].scheduled_at > datetime.now(UTC)

    asyncio.run(run())
    assert requests == (1 if status == 404 else 3)
