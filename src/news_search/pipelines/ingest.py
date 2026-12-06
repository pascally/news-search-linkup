import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from logging import Logger

from news_search.collect.contract import Fetcher, Source
from news_search.model import Article, FeedItem, FetchedFeed, FetchedPage
from news_search.storage.articles import Store
from news_search.telemetry import Telemetry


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
        telemetry: Telemetry,
    ) -> None:
        self.source = source
        self.fetcher = fetcher
        self.fetch_feed = fetch_feed
        self.extract = extract
        self.store = store
        self.utcnow = utcnow
        self.logger = logger
        self.telemetry = telemetry

    async def poll(self, feed_url: str) -> None:
        with self.telemetry.stage("fetch_feed", feed_url):
            etag, modified = await self.store.validators(feed_url)
            response = await self.fetch_feed(feed_url, etag, modified)
        if response.status == 304:
            await self.store.not_modified(feed_url, response)
            self.logger.info(
                "Feed cycle: unchanged %s",
                feed_url,
                extra={"source": feed_url, "outcome": "unchanged"},
            )
            return
        now = self.utcnow()
        with self.telemetry.stage("parse_feed", feed_url):
            items = await asyncio.to_thread(
                self.source.parse,
                response.content,
                feed_url=feed_url,
                first_seen_at=now,
            )
        with self.telemetry.stage("discover", feed_url):
            await self.store.discover(
                feed_url, response, items, self.telemetry.traceparent()
            )
        self.logger.info(
            "Feed cycle: %s; %d entries",
            feed_url,
            len(items),
            extra={"source": feed_url, "outcome": "polled"},
        )

    async def article(self, item: FeedItem) -> None:
        if await self.store.completed(item.url):
            self.telemetry.article_outcome("duplicate")
            self.logger.info("Article already complete: %s", item.url)
            return
        with self.telemetry.stage("fetch", item.url):
            page = await self.fetcher.fetch(item.url)
        with self.telemetry.stage("extract", item.url):
            article = await self.extract(page, item)
        with self.telemetry.stage("store", item.url):
            changed = await self.store.save(
                article, self.telemetry.traceparent(), discovered_url=item.url
            )
        self.telemetry.article_outcome("stored" if changed else "duplicate")
        self.logger.info(
            "Article %s: %s",
            "stored" if changed else "duplicate",
            article.canonical_url,
        )
