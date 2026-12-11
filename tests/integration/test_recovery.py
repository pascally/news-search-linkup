import asyncio
import logging
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from procrastinate import App, PsycopgConnector

from news_search.config import load_config
from news_search.model import FeedItem, FetchResponse
from news_search.storage.migrate import migrate
from news_search.storage.queue import JobQueue
from news_search.wiring.worker import open_worker
from tests.extraction_support import PAGES
from tests.reliability_support import consume_until
from tests.storage_support import storing

FEED = "https://healthy.test/feed"
BAD = "https://broken.test/article"
NOW = datetime(2026, 12, 6, tzinfo=UTC)
TRACE = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"


def test_failed_jobs_retry_natively_with_context_and_healthy_progress(
    database: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migrate(database)
    caplog.set_level(logging.WARNING)
    original_client = httpx.AsyncClient
    fixed = False
    broken_requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal broken_requests
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if str(request.url) == BAD:
            broken_requests += 1
            if not fixed:
                return httpx.Response(503, headers={"Retry-After": "0"})
        if request.url.path == "/feed":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=b'<rss version="2.0"><channel><title>Healthy</title><link>https://healthy.test/</link><description>Test</description><item><link>https://healthy.test/article</link></item></channel></rss>',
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
        feed_urls=(FEED,),
        retry_attempts=3,
        retry_base_seconds=0.02,
        retry_max_seconds=0.04,
        fetch_limits=replace(load_config({}).fetch_limits, min_delay_seconds=0.001),
    )

    def finished() -> bool:
        with psycopg.connect(database) as connection:
            return connection.execute(
                "SELECT (SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion' AND status = 'failed') = 1 AND (SELECT count(*) FROM articles) = 1"
            ).fetchone() == (True,)

    async def run() -> int:
        async with storing(database) as store:
            await store.record_discoveries(
                FEED,
                FetchResponse(FEED, b"", 200, None, None),
                (FeedItem(BAD, FEED, NOW),),
                TRACE,
            )
        async with open_worker(config) as app:
            await consume_until(app, finished)
            failed = list(await app.job_manager.list_jobs_async(status="failed"))
            assert len(failed) == 1
            job = failed[0]
            assert job.attempts == 3 and job.task_kwargs == {
                "url": BAD,
                "feed_url": FEED,
                "first_seen_at": NOW.isoformat(),
                "traceparent": TRACE,
            }
            assert job.id is not None
            return job.id

    job_id = asyncio.run(run())
    assert broken_requests == 3
    assert any(
        BAD in record.getMessage() and record.exc_info is not None
        for record in caplog.records
    )
    env = os.environ.copy()
    from sqlalchemy import URL

    details = psycopg.conninfo.conninfo_to_dict(database)
    env["NEWS_DATABASE_URL"] = URL.create(
        "postgresql",
        username=str(details["user"]),
        password=str(details["password"]),
        host=str(details["host"]),
        port=int(str(details["port"])),
        database=str(details["dbname"]),
    ).render_as_string(hide_password=False)
    listed = subprocess.run(
        [
            sys.executable,
            "scripts/procrastinate_shell.py",
            "list_jobs",
            "status=failed",
            "details",
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert (
        BAD in listed.stdout
        and "attempts=3" in listed.stdout
        and TRACE in listed.stdout
    )
    retried = subprocess.run(
        [sys.executable, "scripts/procrastinate_shell.py", "retry", str(job_id)],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert "[todo]" in retried.stdout
    fixed = True

    async def retry() -> None:
        async with open_worker(config) as app:

            def succeeded() -> bool:
                with psycopg.connect(database) as connection:
                    return connection.execute(
                        "SELECT status FROM procrastinate_jobs WHERE id = %s", (job_id,)
                    ).fetchone() == ("succeeded",)

            await consume_until(app, succeeded)
            jobs = list(await app.job_manager.list_jobs_async(id=job_id))
            assert jobs[0].task_kwargs["first_seen_at"] == NOW.isoformat()
            assert jobs[0].attempts == 5

    asyncio.run(retry())
    with psycopg.connect(database) as connection:
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_events WHERE job_id = %s AND type = 'retried'",
            (job_id,),
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_events WHERE job_id = %s AND type = 'deferred_for_retry'",
            (job_id,),
        ).fetchone() == (2,)
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
        ).fetchone() == (1,)


def test_startup_recovers_stalled_jobs_and_coalesces_the_next_poll(
    database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migrate(database)

    async def run() -> None:
        app = App(connector=PsycopgConnector(conninfo=database))
        async with app.open_async():
            queue = JobQueue(app)
            # The worker clock can be ahead of the database clock.
            with monkeypatch.context() as clock:
                clock.setattr(
                    "procrastinate.utils.utcnow",
                    lambda: datetime.now(UTC) + timedelta(seconds=5),
                )
                await queue.enqueue_feed_poll(FEED)
            dead_worker = await app.job_manager.register_worker()
            stalled = await app.job_manager.fetch_job(
                queues=["feed_poll"], worker_id=dead_worker
            )
            assert stalled is not None
            await queue.enqueue_feed_poll(FEED, delay=300)
            await app.configure_task(
                "ingest_article", queue="article_ingestion"
            ).defer_async(
                url=BAD, feed_url=FEED, first_seen_at=NOW.isoformat(), traceparent=TRACE
            )
            live_worker = await app.job_manager.register_worker()
            live = await app.job_manager.fetch_job(
                queues=["article_ingestion"], worker_id=live_worker
            )
            assert live is not None
            with psycopg.connect(database) as connection:
                connection.execute(
                    "UPDATE procrastinate_workers SET last_heartbeat = now() - interval '120 seconds' WHERE id = %s",
                    (dead_worker,),
                )
        config = replace(load_config({}), database_url=database, feed_urls=(FEED,))
        async with open_worker(config) as current:
            jobs = list(await current.job_manager.list_jobs_async(id=stalled.id))
            assert jobs[0].status == "failed" and jobs[0].attempts == 1
            pending = list(
                await current.job_manager.list_jobs_async(
                    queue="feed_poll", status="todo"
                )
            )
            assert len(pending) == 1 and pending[0].id != stalled.id
            assert (
                next(iter(await current.job_manager.list_jobs_async(id=live.id))).status
                == "doing"
            )
            cancelled = list(
                await current.job_manager.list_jobs_async(
                    queue="feed_poll", status="cancelled"
                )
            )
            assert len(cancelled) == 0

    asyncio.run(run())


def test_saved_input_replay_survives_kill_and_graceful_stop(
    tmp_path: Path, database: str
) -> None:
    import json

    output = tmp_path / "replay.json"
    env = os.environ.copy()
    env["NEWS_TEST_DATABASE_URL"] = database
    subprocess.run(
        [
            sys.executable,
            "scripts/replay_ingestion.py",
            "--verify-restart",
            "--runs",
            "1",
            "--output",
            str(output),
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    report = json.loads(output.read_text())
    assert {case["mode"] for case in report["cases"]} == {
        "baseline",
        "crash",
        "graceful",
    }
    for case in report["cases"]:
        assert case["articles"] == case["fetch_jobs"] == case["index_jobs"] == 16
        assert case["rerun_identical"] is True
    crash = next(case for case in report["cases"] if case["mode"] == "crash")
    assert crash["committed_before_ack"] == 8
    assert crash["recovery_seconds"] >= 0


@pytest.mark.parametrize(
    ("attempt_limit", "expected_status"), [(1, "failed"), (5, "todo")]
)
def test_maintenance_task_recovers_stalls_and_applies_the_attempt_limit(
    database: str, attempt_limit: int, expected_status: str
) -> None:
    migrate(database)

    async def run() -> None:
        config = replace(
            load_config({}),
            database_url=database,
            feed_urls=(FEED,),
            retry_attempts=attempt_limit,
        )
        async with open_worker(config) as app:
            job_id = await app.configure_task(
                "ingest_article", queue="article_ingestion"
            ).defer_async(
                url=BAD, feed_url=FEED, first_seen_at=NOW.isoformat(), traceparent=TRACE
            )
            dead = await app.job_manager.register_worker()
            assert (
                await app.job_manager.fetch_job(
                    queues=["article_ingestion"], worker_id=dead
                )
                is not None
            )
            with psycopg.connect(database) as connection:
                connection.execute(
                    "UPDATE procrastinate_workers SET last_heartbeat = now() - interval '120 seconds' WHERE id = %s",
                    (dead,),
                )
            recovery_id = await app.configure_task("recover_stalled_jobs").defer_async(
                timestamp=0
            )
            await app.run_worker_async(
                queues=["maintenance"],
                concurrency=1,
                wait=False,
                install_signal_handlers=False,
            )
            recovered = next(iter(await app.job_manager.list_jobs_async(id=job_id)))
            assert recovered.status == expected_status and recovered.attempts == 1
            assert recovered.task_kwargs == {
                "url": BAD,
                "feed_url": FEED,
                "first_seen_at": NOW.isoformat(),
                "traceparent": TRACE,
            }
            assert (
                next(iter(await app.job_manager.list_jobs_async(id=recovery_id))).status
                == "succeeded"
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    ("attempt_limit", "expected_status"), [(1, "failed"), (5, "todo")]
)
def test_grace_timeout_requeues_an_unfinished_job(
    database: str, attempt_limit: int, expected_status: str
) -> None:
    from collections.abc import Callable, Coroutine
    from typing import cast

    from procrastinate.worker import Worker

    migrate(database)

    async def run() -> None:
        config = replace(
            load_config({}),
            database_url=database,
            feed_urls=(FEED,),
            retry_attempts=attempt_limit,
        )
        async with open_worker(config) as app:
            started = asyncio.Event()
            retry = app.tasks["ingest_article"].retry_strategy
            assert retry is not None

            @app.task(name="held", queue="held", retry=retry)
            async def held() -> None:
                started.set()
                await asyncio.Event().wait()

            job_id = await held.defer_async()
            worker = Worker(
                app=app,
                queues=["held"],
                shutdown_graceful_timeout=0.01,
                worker_middleware=app.worker_defaults.get("worker_middleware", []),
                install_signal_handlers=False,
            )
            execute = cast(Callable[[], Coroutine[object, object, None]], worker.run)
            stop = cast(Callable[[], None], worker.stop)
            running = asyncio.create_task(execute())
            await asyncio.wait_for(started.wait(), 3)
            stop()
            await running
            job = next(iter(await app.job_manager.list_jobs_async(id=job_id)))
            assert job.status == expected_status and job.attempts == 1

    asyncio.run(run())


def test_failed_poll_retries_before_scheduling_its_next_cycle(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(database)
    original_client = httpx.AsyncClient
    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests += 1
        return httpx.Response(503)

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    config = replace(
        load_config({}),
        database_url=database,
        feed_urls=(FEED,),
        retry_attempts=3,
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
        fetch_limits=replace(load_config({}).fetch_limits, min_delay_seconds=0.001),
    )

    async def run() -> None:
        async with open_worker(config) as app:

            def failed() -> bool:
                with psycopg.connect(database) as connection:
                    return connection.execute(
                        "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'feed_poll' AND status = 'failed'"
                    ).fetchone() == (1,)

            await consume_until(app, failed)
            failed_jobs = list(
                await app.job_manager.list_jobs_async(
                    queue="feed_poll", status="failed"
                )
            )
            assert len(failed_jobs) == 1 and failed_jobs[0].attempts == 3
            pending = list(
                await app.job_manager.list_jobs_async(queue="feed_poll", status="todo")
            )
            assert (
                len(pending) == 1
                and pending[0].scheduled_at is not None
                and pending[0].scheduled_at > datetime.now(UTC)
            )

    asyncio.run(run())
    assert requests == 3


def test_replay_rejects_a_worker_that_fails_during_shutdown(
    database: str, tmp_path: Path
) -> None:
    import json
    from typing import cast

    from scripts.replay_ingestion import FIXTURES, Manifest, replay

    migrate(database)
    with psycopg.connect(database) as connection:
        connection.execute(
            "CREATE FUNCTION reject_worker_stop() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected shutdown failure'; END $$"
        )
        connection.execute(
            "CREATE TRIGGER reject_worker_stop BEFORE DELETE ON procrastinate_workers FOR EACH ROW EXECUTE FUNCTION reject_worker_stop()"
        )
    manifest = cast(
        Manifest, json.loads((FIXTURES / "replay/expected.json").read_text())
    )
    with pytest.raises(RuntimeError, match=r"worker.*exit"):
        asyncio.run(replay(database, "baseline", tmp_path, manifest))


def test_maintenance_is_claimed_before_an_older_article_backlog(database: str) -> None:
    migrate(database)

    async def run() -> None:
        config = replace(load_config({}), database_url=database, feed_urls=(FEED,))
        async with open_worker(config) as app:
            for number in range(8):
                await app.configure_task(
                    "ingest_article", queue="article_ingestion"
                ).defer_async(
                    url=f"https://site{number}.test/article",
                    feed_url=FEED,
                    first_seen_at=NOW.isoformat(),
                    traceparent=TRACE,
                )
            recovery_id = await app.configure_task("recover_stalled_jobs").defer_async(
                timestamp=0
            )
            worker_id = await app.job_manager.register_worker()
            claimed = await app.job_manager.fetch_job(
                queues=["article_ingestion", "maintenance"], worker_id=worker_id
            )
            assert claimed is not None and claimed.id == recovery_id

    asyncio.run(run())
