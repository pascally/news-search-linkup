import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from logging import Logger
from math import ldexp, log2

import httpx
import psycopg
from procrastinate import App, BaseRetryStrategy, JobContext, RetryDecision
from procrastinate.exceptions import ConnectorException
from procrastinate.jobs import Job, Status
from procrastinate.worker import Worker
from psycopg import errors

from news_search.collect.contract import FetchError
from news_search.telemetry import Telemetry

_CONNECTION_ERROR_FAMILY = "08"
_TRANSACTION_ROLLBACK_FAMILY = "40"


class JobInterrupted(Exception):
    pass


def job_attempt(job: Job) -> int:
    # Procrastinate records the current execution after asking for its retry decision.
    return job.attempts + 1


def is_last_attempt(job: Job, max_attempts: int) -> bool:
    return job_attempt(job) >= max_attempts


def job_source(job: Job) -> str | None:
    for key in ("url", "feed_url"):
        value = job.task_kwargs.get(key)
        if isinstance(value, str):
            return value
    article_id = job.task_kwargs.get("article_id")
    if isinstance(article_id, int):
        return f"article:{article_id}"
    return None


def is_retryable(exception: BaseException) -> bool:
    if isinstance(exception, FetchError) and exception.status_code is not None:
        status = exception.status_code
        return status in {408, 429} or 500 <= status < 600
    if isinstance(exception, (FetchError, ConnectorException)):
        cause = exception.__cause__
        return cause is not None and is_retryable(cause)
    if isinstance(exception, psycopg.OperationalError):
        # Authentication and schema failures cannot be fixed by retrying the job.
        state = exception.sqlstate
        # Specific errors are siblings of their family class, not its subclasses.
        retryable_sqlstate_families = (
            _CONNECTION_ERROR_FAMILY,
            _TRANSACTION_ROLLBACK_FAMILY,
        )
        return (
            state is None
            or state.startswith(retryable_sqlstate_families)
            or isinstance(
                exception,
                (
                    errors.TooManyConnections,
                    errors.LockNotAvailable,
                    errors.QueryCanceled,
                    errors.AdminShutdown,
                    errors.CrashShutdown,
                    errors.CannotConnectNow,
                ),
            )
        )
    return isinstance(
        exception,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
            asyncio.CancelledError,
            JobInterrupted,
        ),
    )


async def translate_job_cancellation(
    call_next: Callable[[], Awaitable[object]], context: JobContext, worker: Worker
) -> object:
    try:
        return await call_next()
    except asyncio.CancelledError as exc:
        # Native aborted jobs cannot be retried through the administration shell.
        raise JobInterrupted(
            f"Job {context.job.id} was cancelled before acknowledgement"
        ) from exc


class RetryPolicy(BaseRetryStrategy):
    def __init__(
        self,
        *,
        max_attempts: int,
        base: float,
        cap: float,
        random: Callable[[], float],
        utcnow: Callable[[], datetime],
        retry_after: Callable[[str], float],
    ) -> None:
        self.max_attempts = max_attempts
        self.base = base
        self.cap = cap
        self.random = random
        self.utcnow = utcnow
        self.retry_after = retry_after
        try:
            utcnow() + timedelta(seconds=cap)
        except OverflowError as exc:
            raise ValueError(
                "Invalid NEWS_RETRY_MAX_SECONDS. Set a delay within the supported calendar."
            ) from exc

    def get_retry_decision(
        self, *, exception: BaseException, job: Job
    ) -> RetryDecision | None:
        if not self.will_retry(exception=exception, job=job):
            return None
        # Check the cap before doubling so huge attempt counters cannot overflow.
        doublings_to_cap = log2(self.cap) - log2(self.base)
        window = (
            self.cap
            if job.attempts >= doublings_to_cap
            else ldexp(self.base, job.attempts)
        )
        # Spread retries across the second half of the backoff window.
        half_window = window / 2
        delay = half_window + self.random() * half_window
        if isinstance(exception, FetchError) and exception.status_code in {429, 503}:
            delay = max(delay, self.retry_after(exception.url))
        return RetryDecision(retry_at=self.utcnow() + timedelta(seconds=delay))

    def will_retry(self, *, exception: BaseException, job: Job) -> bool:
        return is_retryable(exception) and not is_last_attempt(job, self.max_attempts)


async def recover_stalled_jobs(
    app: App,
    *,
    max_attempts: int,
    stalled_seconds: float,
    logger: Logger,
    telemetry: Telemetry,
) -> None:
    stalled = await app.job_manager.get_stalled_jobs(
        seconds_since_heartbeat=stalled_seconds
    )
    for job in stalled:
        if job.queue not in {
            "feed_poll",
            "article_ingestion",
            "article_indexing",
            "maintenance",
        }:
            continue
        source = job_source(job)
        attempt = job_attempt(job)
        if is_last_attempt(job, max_attempts):
            await app.job_manager.finish_job(job, Status.FAILED, delete_job=False)
            telemetry.record_job_failure(
                job.task_name,
                source,
                will_retry=False,
                job_id=job.id,
                attempt=attempt,
            )
            logger.error(
                "Stalled job exhausted attempts: %s %s", job.id, job.task_kwargs
            )
            continue
        await app.job_manager.retry_job(job)
        telemetry.record_job_failure(
            job.task_name,
            source,
            will_retry=True,
            job_id=job.id,
            attempt=attempt,
        )
        logger.warning("Handled stalled job: %s %s", job.id, job.task_kwargs)
