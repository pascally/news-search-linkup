import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from logging import Logger

from news_search.collect.contract import Fetcher, Source
from news_search.model import Article, FeedItem, FetchedFeed, FetchedPage
from news_search.storage.articles import Store


class Ingest:
    def __init__(
        self,
        *,
        source: Source,
        fetcher: Fetcher,
        fetch_feed: Callable[[str, str | None, str | None], Awaitable[FetchedFeed]],
        extract: Callable[[FetchedPage, FeedItem], Awaitable[Article]],
        store: Store,
        utcnow: Callable[[], datetime],
        logger: Logger,
    ) -> None:
        self.source = source
        self.fetcher = fetcher
        self.fetch_feed = fetch_feed
        self.extract = extract
        self.store = store
        self.utcnow = utcnow
        self.logger = logger

    async def poll(self, feed_url: str) -> None:
        etag, modified = await self.store.validators(feed_url)
        response = await self.fetch_feed(feed_url, etag, modified)
        if response.status == 304:
            await self.store.not_modified(feed_url, response)
            self.logger.info("Feed unchanged: %s", feed_url)
            return
        now = self.utcnow()
        items = await asyncio.to_thread(
            self.source.parse, response.content, feed_url=feed_url, first_seen_at=now
        )
        await self.store.discover(feed_url, response, items, None)
        self.logger.info("Feed polled: %s; %d entries", feed_url, len(items))

    async def article(self, item: FeedItem, traceparent: str | None) -> None:
        if await self.store.completed(item.url):
            self.logger.info("Article already complete: %s", item.url)
            return
        page = await self.fetcher.fetch(item.url)
        article = await self.extract(page, item)
        changed = await self.store.save(article, traceparent, discovered_url=item.url)
        self.logger.info(
            "Article %s: %s",
            "stored" if changed else "duplicate",
            article.canonical_url,
        )
