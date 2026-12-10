from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from procrastinate.exceptions import ConnectorException
from procrastinate.jobs import Job
from procrastinate.types import JSONDict

from news_search.collect.contract import FetchError
from news_search.process.extract import ExtractionError
from news_search.wiring.reliability import RetryPolicy, job_source

NOW = datetime(2026, 12, 6, tzinfo=UTC)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (
            {"url": "https://example.test/a", "feed_url": "https://example.test/feed"},
            "https://example.test/a",
        ),
        ({"feed_url": "https://example.test/feed"}, "https://example.test/feed"),
        ({"timestamp": 123}, None),
    ],
)
def test_job_source_is_a_url_or_absent(kwargs: JSONDict, expected: str | None) -> None:
    job = Job(
        task_name="recover_stalled_jobs",
        queue="maintenance",
        lock=None,
        queueing_lock=None,
        task_kwargs=kwargs,
    )
    assert job_source(job) == expected


def policy(*, jitter: float = 1, pause: float = 0) -> RetryPolicy:
    return RetryPolicy(
        max_attempts=5,
        base=5,
        cap=12,
        random=lambda: jitter,
        utcnow=lambda: NOW,
        retry_after=lambda url: pause,
    )


@pytest.mark.parametrize(("attempt", "seconds"), [(0, 5), (1, 10), (2, 12), (3, 12)])
def test_backoff_grows_and_is_capped(attempt: int, seconds: int) -> None:
    decision = policy().get_retry_decision(
        exception=ConnectionError("temporary"),
        job=Job(
            task_name="ingest_article",
            queue="article_ingestion",
            lock=None,
            queueing_lock=None,
            attempts=attempt,
        ),
    )
    assert decision is not None and decision.retry_at == NOW + timedelta(
        seconds=seconds
    )


def test_five_attempts_include_the_first_and_jitter_changes_the_delay() -> None:
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
        attempts=4,
    )
    assert policy().get_retry_decision(exception=ConnectionError(), job=job) is None
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    decision = policy(jitter=0).get_retry_decision(exception=ConnectionError(), job=job)
    assert decision is not None and decision.retry_at == NOW + timedelta(seconds=2.5)


def test_retry_after_is_a_lower_bound_on_a_429_retry() -> None:
    decision = policy(pause=30).get_retry_decision(
        exception=FetchError("https://example.test/a", "HTTP 429", status_code=429),
        job=Job(
            task_name="ingest_article",
            queue="article_ingestion",
            lock=None,
            queueing_lock=None,
        ),
    )
    assert decision is not None and decision.retry_at == NOW + timedelta(seconds=30)


def test_fetcher_exposes_only_the_remaining_capped_site_pause() -> None:
    import asyncio

    import httpx

    from news_search.collect.http_fetcher import HttpFetcher
    from news_search.model import FetchLimits
    from tests.fetch_support import fetching

    async def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(429, headers={"Retry-After": "99999"})

    async def run() -> None:
        async with fetching(
            respond, limits=FetchLimits(max_retry_after_seconds=30)
        ) as (fetcher, clock, _calls):
            assert isinstance(fetcher, HttpFetcher)
            with pytest.raises(FetchError):
                await fetcher.fetch_page("https://example.test/a")
            assert fetcher.remaining_site_pause_seconds("https://example.test/a") == 30
            assert fetcher.remaining_site_pause_seconds("https://other.test/a") == 0
            clock.advance(10)
            assert fetcher.remaining_site_pause_seconds("https://example.test/a") == 20
            clock.advance(25)
            assert fetcher.remaining_site_pause_seconds("https://example.test/a") == 0

    asyncio.run(run())


def test_shutdown_cancellation_can_be_rescheduled() -> None:
    import asyncio

    decision = policy().get_retry_decision(
        exception=asyncio.CancelledError(),
        job=Job(
            task_name="ingest_article",
            queue="article_ingestion",
            lock=None,
            queueing_lock=None,
        ),
    )
    assert decision is not None


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_permanent_http_failures_stop_after_the_first_attempt(status: int) -> None:
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    assert (
        policy().get_retry_decision(
            exception=FetchError(
                "https://example.test/a", "HTTP failure", status_code=status
            ),
            job=job,
        )
        is None
    )


@pytest.mark.parametrize("status", [408, 429, 500, 503, 599])
def test_transient_http_failures_can_retry(status: int) -> None:
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    assert (
        policy().get_retry_decision(
            exception=FetchError(
                "https://example.test/a", "HTTP failure", status_code=status
            ),
            job=job,
        )
        is not None
    )


@pytest.mark.parametrize(
    "error",
    [
        FetchError("https://example.test/a", "robots rules deny access"),
        FetchError("https://example.test/a", "unsupported content"),
        FetchError("https://example.test/a", "oversized response"),
        ExtractionError("https://example.test/a", "no article text"),
        ValueError("bad input"),
        RuntimeError("unexpected bug"),
        psycopg.errors.InvalidPassword(),
        psycopg.errors.NotNullViolation(),
        SystemExit(),
    ],
)
def test_non_transient_failures_are_retained_without_retry(
    error: BaseException,
) -> None:
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    assert policy().get_retry_decision(exception=error, job=job) is None


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        ConnectionError(),
        httpx.ConnectError("connection lost"),
        httpx.ReadTimeout("timed out"),
        httpx.RemoteProtocolError("peer disconnected"),
        psycopg.OperationalError("connection lost"),
        psycopg.errors.ConnectionFailure(),
        psycopg.errors.TransactionRollback(),
        psycopg.errors.DeadlockDetected(),
        psycopg.errors.SerializationFailure(),
        psycopg.errors.TooManyConnections(),
        psycopg.errors.LockNotAvailable(),
        psycopg.errors.QueryCanceled(),
        psycopg.errors.AdminShutdown(),
        psycopg.errors.CrashShutdown(),
        psycopg.errors.CannotConnectNow(),
    ],
)
def test_transient_transport_and_database_failures_can_retry(error: Exception) -> None:
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    assert policy().get_retry_decision(exception=error, job=job) is not None


@pytest.mark.parametrize(
    ("cause", "retryable"),
    [
        (psycopg.errors.DeadlockDetected(), True),
        (psycopg.errors.NotNullViolation(), False),
    ],
)
def test_native_connector_wrapper_preserves_the_database_retry_decision(
    cause: Exception, retryable: bool
) -> None:
    error = ConnectorException()
    error.__cause__ = cause
    job = Job(
        task_name="ingest_article",
        queue="article_ingestion",
        lock=None,
        queueing_lock=None,
    )
    decision = policy().get_retry_decision(exception=error, job=job)
    assert (decision is not None) is retryable
