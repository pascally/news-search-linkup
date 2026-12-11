import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from logging import Logger

from news_search.collect.contract import FeedParser, Fetcher
from news_search.model import Article, FeedItem, FetchedPage
from news_search.storage.articles import Store
from news_search.telemetry import Telemetry


class Ingest:
    def __init__(
        self,
        *,
        feed_parser: FeedParser,
        fetcher: Fetcher,
        extract: Callable[[FetchedPage, FeedItem], Awaitable[Article]],
        store: Store,
        utcnow: Callable[[], datetime],
        logger: Logger,
        telemetry: Telemetry,
    ) -> None:
        self.feed_parser = feed_parser
        self.fetcher = fetcher
        self.extract = extract
        self.store = store
        self.utcnow = utcnow
        self.logger = logger
        self.telemetry = telemetry

    async def poll_feed(self, feed_url: str) -> None:
        with self.telemetry.stage("fetch_feed", feed_url):
            etag, modified = await self.store.load_feed_validators(feed_url)
            response = await self.fetcher.fetch_feed(feed_url, etag, modified)
        if response.status == 304:
            await self.store.update_feed_validators(feed_url, response)
            self.logger.info(
                "Feed cycle: unchanged %s",
                feed_url,
                extra={"source": feed_url, "outcome": "unchanged"},
            )
            return
        now = self.utcnow()
        with self.telemetry.stage("parse_feed", feed_url):
            items = await asyncio.to_thread(
                self.feed_parser.parse,
                response.content,
                feed_url=feed_url,
                first_seen_at=now,
            )
        with self.telemetry.stage("discover", feed_url):
            await self.store.record_discoveries(
                feed_url, response, items, self.telemetry.traceparent()
            )
        self.logger.info(
            "Feed cycle: %s; %d entries",
            feed_url,
            len(items),
            extra={"source": feed_url, "outcome": "polled"},
        )

    async def ingest_article(self, item: FeedItem) -> None:
        if await self.store.discovery_is_complete(item.discovered_url):
            self.telemetry.record_article_outcome("duplicate")
            self.logger.info("Article already complete: %s", item.discovered_url)
            return
        with self.telemetry.stage("fetch", item.discovered_url):
            page = await self.fetcher.fetch_page(item.discovered_url)
        with self.telemetry.stage("extract", item.discovered_url):
            article = await self.extract(page, item)
        with self.telemetry.stage("store", item.discovered_url):
            text_changed = await self.store.save_article(
                article,
                self.telemetry.traceparent(),
                discovered_url=item.discovered_url,
            )
        self.telemetry.record_article_outcome("stored" if text_changed else "duplicate")
        self.logger.info(
            "Article %s: %s",
            "stored" if text_changed else "duplicate",
            article.canonical_url,
        )
