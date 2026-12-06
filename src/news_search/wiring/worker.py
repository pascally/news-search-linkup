import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from procrastinate import App, PsycopgConnector

from news_search.collect.rss import RssSource
from news_search.config import Config
from news_search.pipelines.ingest import Ingest
from news_search.storage.articles import Store
from news_search.storage.migrate import options, require_schema
from news_search.storage.queue import Queue, feed_item
from news_search.wiring.ingest import build_extractor, open_fetcher


@asynccontextmanager
async def open_worker(config: Config) -> AsyncIterator[App]:
    await require_schema(config.database_url, config.db_timeout_seconds)
    logger = logging.getLogger("news_search.ingest")
    app = App(
        connector=PsycopgConnector(
            conninfo=config.database_url,
            min_size=1,
            max_size=config.worker_concurrency + 2,
            timeout=config.db_timeout_seconds,
            kwargs=options(config.db_timeout_seconds),
        )
    )
    async with (
        app.open_async(),
        open_fetcher(
            config.fetch, logger, user_agent=config.fetch_user_agent
        ) as fetcher,
    ):
        queue = Queue(app)
        ingest = Ingest(
            source=RssSource(logger),
            fetcher=fetcher,
            fetch_feed=fetcher.fetch_feed,
            extract=build_extractor(config.extract_concurrency, logger),
            store=Store(config.database_url, app, config.db_timeout_seconds),
            utcnow=lambda: datetime.now(UTC),
            logger=logger,
        )

        @app.task(name="poll", queue="poll")
        async def poll(feed_url: str) -> None:
            if feed_url not in config.feed_urls:
                return
            # Schedule first, so even a failed download has a durable next poll.
            await queue.poll(feed_url, delay=config.poll_seconds)
            await ingest.poll(feed_url)

        @app.task(name="fetch", queue="fetch")
        async def fetch(
            url: str, feed_url: str, first_seen_at: str, traceparent: str | None
        ) -> None:
            await ingest.article(feed_item(url, feed_url, first_seen_at), traceparent)

        for feed_url in config.feed_urls:
            await queue.poll(feed_url)
        yield app


async def run_worker(config: Config) -> None:
    if not config.feed_urls:
        raise ValueError("Set NEWS_FEED_URLS to a comma-separated list of feed URLs.")
    async with open_worker(config) as app:
        await app.run_worker_async(
            queues=["poll", "fetch"],
            concurrency=config.worker_concurrency,
            delete_jobs="never",
        )
