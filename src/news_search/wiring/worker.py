import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from random import random
from time import monotonic

from procrastinate import App, JobContext, PsycopgConnector

from news_search.collect.rss import RssSource
from news_search.config import Config
from news_search.pipelines.ingest import Ingest
from news_search.storage.articles import Store
from news_search.storage.migrate import options, require_schema
from news_search.storage.queue import Queue, feed_item
from news_search.wiring.ingest import build_extractor, open_fetcher
from news_search.wiring.reliability import (
    RetryPolicy,
    is_last_attempt,
    is_retryable,
    recover_jobs,
    retain_cancelled_job,
)


@asynccontextmanager
async def open_worker(config: Config) -> AsyncIterator[App]:
    await require_schema(config.database_url, config.db_timeout_seconds)
    logger = logging.getLogger("news_search.ingest")
    connector = PsycopgConnector(
        conninfo=config.database_url,
        min_size=1,
        max_size=config.worker_concurrency + 2,
        timeout=config.db_timeout_seconds,
        kwargs=options(config.db_timeout_seconds),
    )
    app = App(
        connector=connector,
        worker_defaults={
            "queues": ["poll", "fetch", "maintenance"],
            "concurrency": config.worker_concurrency,
            "delete_jobs": "never",
            "worker_middleware": [retain_cancelled_job],
            "update_heartbeat_interval": min(10, config.stalled_seconds / 3),
            "stalled_worker_timeout": config.stalled_seconds,
        },
    )
    async with (
        app.open_async(),
        open_fetcher(
            config.fetch, logger, user_agent=config.fetch_user_agent
        ) as fetcher,
    ):
        queue = Queue(app)
        max_attempts = config.retry_attempts
        retry = RetryPolicy(
            max_attempts=max_attempts,
            base=config.retry_base_seconds,
            cap=config.retry_max_seconds,
            random=random,
            utcnow=lambda: datetime.now(UTC),
            retry_after=fetcher.retry_after_seconds,
        )
        ingest = Ingest(
            source=RssSource(logger),
            fetcher=fetcher,
            fetch_feed=fetcher.fetch_feed,
            extract=build_extractor(config.extract_concurrency, logger),
            store=Store(connector.pool, app),
            utcnow=lambda: datetime.now(UTC),
            logger=logger,
        )

        async def schedule_next_poll(feed_url: str, started: float) -> None:
            # A temporary retry must finish before a successor takes its queueing lock.
            remaining_delay = max(0, config.poll_seconds - (monotonic() - started))
            await queue.poll(feed_url, delay=remaining_delay)

        @app.task(name="poll", queue="poll", retry=retry, pass_context=True)
        async def poll(context: JobContext, feed_url: str) -> None:
            if feed_url not in config.feed_urls:
                return
            started = monotonic()
            try:
                await ingest.poll(feed_url)
            except Exception as exc:
                if not is_retryable(exc) or is_last_attempt(context.job, max_attempts):
                    await schedule_next_poll(feed_url, started)
                raise
            else:
                await schedule_next_poll(feed_url, started)

        @app.task(name="fetch", queue="fetch", retry=retry)
        async def fetch(
            url: str, feed_url: str, first_seen_at: str, traceparent: str | None
        ) -> None:
            await ingest.article(feed_item(url, feed_url, first_seen_at), traceparent)

        @app.periodic(cron="* * * * *")
        @app.task(
            name="recover",
            queue="maintenance",
            priority=10,
            queueing_lock="maintenance:recover",
            lock="maintenance:recover",
            lock_mode="mutex",
            retry=retry,
        )
        async def recover(timestamp: int) -> None:
            await recover_jobs(
                app,
                max_attempts=max_attempts,
                stalled_seconds=config.stalled_seconds,
                logger=logger,
            )

        await recover_jobs(
            app,
            max_attempts=max_attempts,
            stalled_seconds=config.stalled_seconds,
            logger=logger,
        )

        for feed_url in config.feed_urls:
            await queue.poll(feed_url)
        yield app


async def run_worker(config: Config) -> None:
    if not config.feed_urls:
        raise ValueError("Set NEWS_FEED_URLS to a comma-separated list of feed URLs.")
    async with open_worker(config) as app:
        await app.run_worker_async()
