from datetime import UTC, datetime, timedelta

import pytest
from procrastinate.jobs import Job

from news_search.collect.contract import FetchError
from news_search.wiring.reliability import RetryPolicy

NOW = datetime(2026, 12, 6, tzinfo=UTC)


def policy(*, jitter: float = 1, pause: float = 0) -> RetryPolicy:
    return RetryPolicy(
        attempts=5,
        base=5,
        cap=12,
        random=lambda: jitter,
        utcnow=lambda: NOW,
        retry_after=lambda url: pause,
    )


@pytest.mark.parametrize(("attempt", "seconds"), [(0, 5), (1, 10), (2, 12), (3, 12)])
def test_backoff_grows_and_is_capped(attempt: int, seconds: int) -> None:
    decision = policy().get_retry_decision(
        exception=RuntimeError("temporary"),
        job=Job(
            task_name="fetch",
            queue="fetch",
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
        task_name="fetch", queue="fetch", lock=None, queueing_lock=None, attempts=4
    )
    assert policy().get_retry_decision(exception=RuntimeError(), job=job) is None
    job = Job(task_name="fetch", queue="fetch", lock=None, queueing_lock=None)
    decision = policy(jitter=0).get_retry_decision(exception=RuntimeError(), job=job)
    assert decision is not None and decision.retry_at == NOW + timedelta(seconds=2.5)


def test_retry_after_is_a_lower_bound_on_a_429_retry() -> None:
    decision = policy(pause=30).get_retry_decision(
        exception=FetchError("https://example.test/a", "HTTP 429", status_code=429),
        job=Job(task_name="fetch", queue="fetch", lock=None, queueing_lock=None),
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
                await fetcher.fetch("https://example.test/a")
            assert fetcher.retry_after_seconds("https://example.test/a") == 30
            assert fetcher.retry_after_seconds("https://other.test/a") == 0
            clock.advance(10)
            assert fetcher.retry_after_seconds("https://example.test/a") == 20
            clock.advance(25)
            assert fetcher.retry_after_seconds("https://example.test/a") == 0

    asyncio.run(run())


def test_shutdown_cancellation_can_be_rescheduled() -> None:
    import asyncio

    decision = policy().get_retry_decision(
        exception=asyncio.CancelledError(),
        job=Job(task_name="fetch", queue="fetch", lock=None, queueing_lock=None),
    )
    assert decision is not None
