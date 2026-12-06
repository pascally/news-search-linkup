import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from logging import Logger
from time import monotonic

import httpx

from news_search.collect.http_fetcher import HttpFetcher
from news_search.model import Article, FeedItem, FetchedPage, FetchLimits
from news_search.process.extract import ExtractionError, extract
from news_search.threads import run_in_thread


@asynccontextmanager
async def open_fetcher(
    limits: FetchLimits, logger: Logger, *, user_agent: str
) -> AsyncIterator[HttpFetcher]:
    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=limits.total), follow_redirects=False
    ) as client:
        yield HttpFetcher(
            client=client,
            limits=limits,
            monotonic=monotonic,
            utcnow=lambda: datetime.now(UTC),
            sleep=asyncio.sleep,
            logger=logger,
            user_agent=user_agent,
        )


def build_extractor(
    concurrency: int, logger: Logger
) -> Callable[[FetchedPage, FeedItem], Coroutine[object, object, Article]]:
    limit = asyncio.Semaphore(concurrency)

    async def process(page: FetchedPage, item: FeedItem) -> Article:
        try:
            content = await run_in_thread(limit, lambda: extract(page))
        except ExtractionError as exc:
            logger.warning("Extraction failed for %s: %s", exc.url, exc.reason)
            raise
        return Article(
            title=content.title,
            text=content.text,
            canonical_url=content.canonical_url,
            content_hash=content.content_hash,
            feed_url=item.feed_url,
            first_seen_at=item.first_seen_at,
        )

    return process
