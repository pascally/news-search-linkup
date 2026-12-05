import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from logging import Logger
from time import monotonic

import httpx

from news_search.collect.contract import Fetcher
from news_search.collect.http_fetcher import HttpFetcher
from news_search.model import Article, FeedItem, FetchedPage, FetchLimits
from news_search.process.extract import ExtractionError, extract


@asynccontextmanager
async def open_fetcher(
    limits: FetchLimits, logger: Logger, *, user_agent: str
) -> AsyncIterator[Fetcher]:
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
        async with limit:
            work = asyncio.create_task(asyncio.to_thread(extract, page))
            try:
                content = await asyncio.shield(work)
                return Article(
                    title=content.title,
                    text=content.text,
                    canonical_url=content.canonical_url,
                    content_hash=content.content_hash,
                    feed_url=item.feed_url,
                    first_seen_at=item.first_seen_at,
                )
            except asyncio.CancelledError:
                # The thread keeps running after cancellation and still owns its slot.
                finished = asyncio.gather(work, return_exceptions=True)
                while not finished.done():
                    try:
                        await asyncio.shield(finished)
                    except asyncio.CancelledError:
                        continue
                raise
            except ExtractionError as exc:
                logger.warning("Extraction failed for %s: %s", exc.url, exc.reason)
                raise

    return process
