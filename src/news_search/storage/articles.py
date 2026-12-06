from datetime import datetime

import psycopg
from procrastinate import App

from news_search.model import Article, FeedItem, FetchedFeed
from news_search.storage.migrate import options
from news_search.storage.queue import Queue


class Store:
    def __init__(self, database_url: str, app: App, timeout: float) -> None:
        self.url = database_url
        self.options = options(timeout)
        self.queue = Queue(app)

    async def validators(self, feed_url: str) -> tuple[str | None, str | None]:
        async with await psycopg.AsyncConnection.connect(
            self.url, **self.options
        ) as connection:
            row = await (
                await connection.execute(
                    "SELECT etag, last_modified FROM feeds WHERE url = %s", (feed_url,)
                )
            ).fetchone()
            return (row[0], row[1]) if row else (None, None)

    async def not_modified(self, feed_url: str, response: FetchedFeed) -> None:
        async with await psycopg.AsyncConnection.connect(
            self.url, **self.options
        ) as connection:
            await connection.execute(
                "UPDATE feeds SET etag = COALESCE(%s, etag), last_modified = COALESCE(%s, last_modified) WHERE url = %s",
                (response.etag, response.last_modified, feed_url),
            )

    async def discover(
        self,
        feed_url: str,
        response: FetchedFeed,
        items: tuple[FeedItem, ...],
        traceparent: str | None,
    ) -> None:
        async with await psycopg.AsyncConnection.connect(
            self.url, **self.options
        ) as connection:
            corrections: dict[int, datetime] = {}
            for item in sorted(items, key=lambda item: item.url):
                row = await (
                    await connection.execute(
                        "INSERT INTO discoveries (url, feed_url, first_seen_at) VALUES (%s, %s, %s) ON CONFLICT (url) DO NOTHING RETURNING url",
                        (item.url, item.feed_url, item.first_seen_at),
                    )
                ).fetchone()
                if row:
                    await self.queue.fetch(connection, item, traceparent)
                else:
                    existing = await (
                        await connection.execute(
                            "UPDATE discoveries SET first_seen_at = LEAST(first_seen_at, %s) WHERE url = %s RETURNING article_id, first_seen_at",
                            (item.first_seen_at, item.url),
                        )
                    ).fetchone()
                    if existing is not None and existing[0] is not None:
                        corrections[existing[0]] = min(
                            corrections.get(existing[0], existing[1]), existing[1]
                        )
            # Take every discovery lock before any article lock, as save does.
            for article_id, first_seen_at in sorted(corrections.items()):
                await connection.execute(
                    "UPDATE articles SET first_seen_at = LEAST(first_seen_at, %s) WHERE id = %s",
                    (first_seen_at, article_id),
                )
            await connection.execute(
                "INSERT INTO feeds VALUES (%s, %s, %s) ON CONFLICT (url) DO UPDATE SET etag = EXCLUDED.etag, last_modified = EXCLUDED.last_modified",
                (feed_url, response.etag, response.last_modified),
            )

    async def save(
        self,
        article: Article,
        traceparent: str | None,
        *,
        discovered_url: str | None = None,
    ) -> bool:
        async with await psycopg.AsyncConnection.connect(
            self.url, **self.options
        ) as connection:
            if discovered_url is not None:
                discovery = await (
                    await connection.execute(
                        "SELECT article_id, first_seen_at FROM discoveries WHERE url = %s FOR UPDATE",
                        (discovered_url,),
                    )
                ).fetchone()
                if discovery is None:
                    raise ValueError("Article has no saved discovery")
                if discovery[0] is not None:
                    return False
                first_seen_at = discovery[1]
            else:
                first_seen_at = article.first_seen_at
            row = await (
                await connection.execute(
                    """
                INSERT INTO articles (canonical_url, title, text, content_hash, feed_url, first_seen_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (canonical_url) DO UPDATE SET
                    title = EXCLUDED.title, text = EXCLUDED.text,
                    content_hash = EXCLUDED.content_hash, feed_url = EXCLUDED.feed_url,
                    first_seen_at = LEAST(articles.first_seen_at, EXCLUDED.first_seen_at)
                WHERE articles.content_hash IS DISTINCT FROM EXCLUDED.content_hash
                RETURNING id
            """,
                    (
                        article.canonical_url,
                        article.title,
                        article.text,
                        article.content_hash,
                        article.feed_url,
                        first_seen_at,
                    ),
                )
            ).fetchone()
            changed = row is not None
            if row:
                await self.queue.index(
                    connection, row[0], article.content_hash, traceparent
                )
            else:
                row = await (
                    await connection.execute(
                        "UPDATE articles SET first_seen_at = LEAST(first_seen_at, %s) WHERE canonical_url = %s RETURNING id",
                        (first_seen_at, article.canonical_url),
                    )
                ).fetchone()
            if discovered_url is not None:
                if row is None:
                    raise RuntimeError("Article disappeared during its transaction")
                await connection.execute(
                    "UPDATE discoveries SET article_id = %s WHERE url = %s",
                    (row[0], discovered_url),
                )
            return changed
