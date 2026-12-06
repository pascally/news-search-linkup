import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from logging import Logger
from math import ldexp, log2

from procrastinate import App, BaseRetryStrategy, JobContext, RetryDecision
from procrastinate.jobs import Job, Status
from procrastinate.worker import Worker

from news_search.collect.contract import FetchError


async def retain_cancelled_job(
    call_next: Callable[[], Awaitable[object]], context: JobContext, worker: Worker
) -> object:
    try:
        return await call_next()
    except asyncio.CancelledError as exc:
        # Native aborted jobs cannot be retried through the administration shell.
        raise RuntimeError(
            f"Job {context.job.id} was cancelled before acknowledgement"
        ) from exc


class RetryPolicy(BaseRetryStrategy):
    def __init__(
        self,
        *,
        attempts: int,
        base: float,
        cap: float,
        random: Callable[[], float],
        utcnow: Callable[[], datetime],
        retry_after: Callable[[str], float],
    ) -> None:
        self.attempts = attempts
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
        if (
            not isinstance(exception, (Exception, asyncio.CancelledError))
            or job.attempts + 1 >= self.attempts
        ):
            return None
        window = (
            self.cap
            if job.attempts >= log2(self.cap) - log2(self.base)
            else ldexp(self.base, job.attempts)
        )
        delay = window * (0.5 + 0.5 * self.random())
        if isinstance(exception, FetchError) and exception.status_code in {429, 503}:
            delay = max(delay, self.retry_after(exception.url))
        return RetryDecision(retry_at=self.utcnow() + timedelta(seconds=delay))


async def recover_jobs(
    app: App, *, attempts: int, stalled_seconds: float, logger: Logger
) -> None:
    stalled = await app.job_manager.get_stalled_jobs(
        seconds_since_heartbeat=stalled_seconds
    )
    for job in stalled:
        if job.queue not in {"poll", "fetch", "maintenance"}:
            continue
        if job.attempts + 1 >= attempts:
            await app.job_manager.finish_job(job, Status.FAILED, delete_job=False)
            logger.error(
                "Stalled job exhausted attempts: %s %s", job.id, job.task_kwargs
            )
            continue
        await app.job_manager.retry_job(job)
        logger.warning("Handled stalled job: %s %s", job.id, job.task_kwargs)
