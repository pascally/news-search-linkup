from contextlib import suppress
from datetime import datetime
from urllib.parse import urlsplit

import psycopg
from procrastinate import App
from procrastinate.exceptions import AlreadyEnqueued

from news_search.model import FeedItem

# Claim recovery first, then index jobs, then polls and fetches.
RECOVERY_PRIORITY = 10
INDEX_PRIORITY = 1


async def analyze_jobs(connection: psycopg.AsyncConnection[tuple[object, ...]]) -> None:
    await connection.execute("ANALYZE procrastinate_jobs")


class Queue:
    def __init__(self, app: App) -> None:
        self.app = app

    async def poll(
        self, feed_url: str, *, delay: float = 0, traceparent: str | None = None
    ) -> None:
        # A durable future poll can already exist after a worker restart.
        with suppress(AlreadyEnqueued):
            await self.app.configure_task(
                "poll",
                queue="poll",
                lock=urlsplit(feed_url).hostname,
                lock_mode="mutex",
                queueing_lock=feed_url,
                # Immediate polls should not depend on clock agreement with Postgres.
                schedule_in=None if delay == 0 else {"seconds": delay},
            ).defer_async(feed_url=feed_url, traceparent=traceparent)

    async def fetch(
        self,
        connection: psycopg.AsyncConnection[tuple[object, ...]],
        item: FeedItem,
        traceparent: str | None,
    ) -> None:
        await self.app.configure_task(
            "fetch",
            queue="fetch",
            connection=connection,
            lock=urlsplit(item.url).hostname,
            lock_mode="mutex",
        ).defer_async(
            url=item.url,
            feed_url=item.feed_url,
            first_seen_at=item.first_seen_at.isoformat(),
            traceparent=traceparent,
        )

    async def index(
        self,
        connection: psycopg.AsyncConnection[tuple[object, ...]],
        article_id: int,
        content_hash: str,
        traceparent: str | None,
    ) -> None:
        await self.app.configure_task(
            "index", queue="index", priority=INDEX_PRIORITY, connection=connection
        ).defer_async(
            article_id=article_id, content_hash=content_hash, traceparent=traceparent
        )


def feed_item(url: str, feed_url: str, first_seen_at: str) -> FeedItem:
    timestamp = datetime.fromisoformat(first_seen_at)
    offset = timestamp.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValueError("Job first_seen_at must be UTC")
    return FeedItem(url, feed_url, timestamp)
