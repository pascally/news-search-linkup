import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from random import random
from time import monotonic

from procrastinate import App, JobContext, PsycopgConnector
from procrastinate.worker import Worker

from news_search.collect.rss import RssFeedParser
from news_search.config import Config
from news_search.pipelines.indexing import Indexing
from news_search.pipelines.ingest import Ingest
from news_search.storage.articles import Store
from news_search.storage.migrate import options, require_schema
from news_search.storage.queue import RECOVERY_PRIORITY, JobQueue, feed_item
from news_search.telemetry import Telemetry, open_telemetry
from news_search.wiring import reliability
from news_search.wiring.database import configure_connection
from news_search.wiring.embedding import build_embedder, build_index
from news_search.wiring.ingest import build_extractor, open_fetcher
from news_search.wiring.reliability import (
    RetryPolicy,
    job_attempt,
    job_source,
    translate_job_cancellation,
)


@asynccontextmanager
async def open_worker(config: Config) -> AsyncIterator[App]:
    await require_schema(config.database_url, config.db_timeout_seconds)
    connector = PsycopgConnector(
        conninfo=config.database_url,
        min_size=1,
        max_size=config.worker_concurrency + 2,
        timeout=config.db_timeout_seconds,
        kwargs=options(config.db_timeout_seconds),
        configure=configure_connection,
    )
    app = App(
        connector=connector,
        worker_defaults={
            "queues": [
                "feed_poll",
                "article_ingestion",
                "article_indexing",
                "maintenance",
            ],
            "concurrency": config.worker_concurrency,
            "delete_jobs": "never",
            "worker_middleware": [translate_job_cancellation],
            "update_heartbeat_interval": min(10, config.stalled_seconds / 3),
            "stalled_worker_timeout": config.stalled_seconds,
        },
    )
    with open_telemetry(
        config.otlp_endpoint, export_seconds=config.telemetry_export_seconds
    ) as telemetry:
        async with _open_worker(config, app, connector, telemetry):
            yield app


@asynccontextmanager
async def _open_worker(
    config: Config, app: App, connector: PsycopgConnector, telemetry: Telemetry
) -> AsyncIterator[None]:
    logger = logging.getLogger("news_search.ingest")

    async def observe_job(
        call_next: Callable[[], Awaitable[object]], context: JobContext, worker: Worker
    ) -> object:
        task = context.job.task_name
        source = job_source(context.job)
        attempt = job_attempt(context.job)
        parent = context.job.task_kwargs.get("traceparent")
        with telemetry.job_span(
            "job." + task,
            source,
            parent if isinstance(parent, str) else None,
            job_id=context.job.id,
            attempt=attempt,
        ):
            try:
                return await call_next()
            except BaseException as exc:
                telemetry.record_job_failure(
                    task,
                    source,
                    will_retry=retry.will_retry(exception=exc, job=context.job),
                    job_id=context.job.id,
                    attempt=attempt,
                )
                raise

    app.worker_defaults["worker_middleware"] = [observe_job, translate_job_cancellation]
    async with (
        app.open_async(),
        open_fetcher(
            config.fetch_limits, logger, user_agent=config.fetch_user_agent
        ) as fetcher,
    ):
        queue = JobQueue(app)
        store = Store(connector.pool, app)
        index_store = build_index(connector.pool)
        await index_store.require_model()
        embedder = await asyncio.to_thread(
            build_embedder,
            config.model_dir,
            threads=config.embed_threads,
            concurrency=config.embed_concurrency,
        )
        indexing = Indexing(
            store=store,
            embedder=embedder,
            index=index_store,
            telemetry=telemetry,
            utcnow=lambda: datetime.now(UTC),
        )
        max_attempts = config.retry_attempts
        retry = RetryPolicy(
            max_attempts=max_attempts,
            base=config.retry_base_seconds,
            cap=config.retry_max_seconds,
            random=random,
            utcnow=lambda: datetime.now(UTC),
            retry_after=fetcher.remaining_site_pause_seconds,
        )
        ingest = Ingest(
            feed_parser=RssFeedParser(logger),
            fetcher=fetcher,
            extract=build_extractor(config.extract_concurrency, logger),
            store=store,
            utcnow=lambda: datetime.now(UTC),
            logger=logger,
            telemetry=telemetry,
        )

        async def schedule_next_poll(feed_url: str, started: float) -> None:
            # A temporary retry must finish before a successor takes its queueing lock.
            remaining_delay = max(0, config.poll_seconds - (monotonic() - started))
            await queue.enqueue_feed_poll(
                feed_url, delay=remaining_delay, traceparent=telemetry.traceparent()
            )

        @app.task(name="poll_feed", queue="feed_poll", retry=retry, pass_context=True)
        async def poll_feed(
            context: JobContext, feed_url: str, traceparent: str | None = None
        ) -> None:
            if feed_url not in config.feed_urls:
                return
            started = monotonic()
            try:
                await ingest.poll_feed(feed_url)
            except Exception as exc:
                if not retry.will_retry(exception=exc, job=context.job):
                    await schedule_next_poll(feed_url, started)
                raise
            else:
                await schedule_next_poll(feed_url, started)

        @app.task(name="ingest_article", queue="article_ingestion", retry=retry)
        async def ingest_article(
            url: str, feed_url: str, first_seen_at: str, traceparent: str | None
        ) -> None:
            await ingest.ingest_article(feed_item(url, feed_url, first_seen_at))

        @app.task(name="index_article", queue="article_indexing", retry=retry)
        async def index_article(
            article_id: int, content_hash: str, traceparent: str | None = None
        ) -> None:
            await indexing.index_article(article_id, content_hash)

        @app.periodic(cron="* * * * *", task_kwargs={"traceparent": None})
        @app.task(
            name="recover_stalled_jobs",
            queue="maintenance",
            priority=RECOVERY_PRIORITY,
            queueing_lock="maintenance:recover_stalled_jobs",
            lock="maintenance:recover_stalled_jobs",
            lock_mode="mutex",
            retry=retry,
        )
        async def recover_stalled_jobs(
            timestamp: int, traceparent: str | None = None
        ) -> None:
            await reliability.recover_stalled_jobs(
                app,
                max_attempts=max_attempts,
                stalled_seconds=config.stalled_seconds,
                logger=logger,
                telemetry=telemetry,
            )

        with telemetry.stage("worker.startup", None):
            await reliability.recover_stalled_jobs(
                app,
                max_attempts=max_attempts,
                stalled_seconds=config.stalled_seconds,
                logger=logger,
                telemetry=telemetry,
            )
            for feed_url in config.feed_urls:
                await queue.enqueue_feed_poll(
                    feed_url, traceparent=telemetry.traceparent()
                )
        yield


async def run_worker(config: Config) -> None:
    if not config.feed_urls:
        raise ValueError("Set NEWS_FEED_URLS to a comma-separated list of feed URLs.")
    async with open_worker(config) as app:
        await app.run_worker_async()
