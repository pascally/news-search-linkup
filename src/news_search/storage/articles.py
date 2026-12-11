from datetime import datetime
from typing import cast

from procrastinate import App
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.model import Article, ArticleForIndexing, FeedItem, FetchResponse
from news_search.storage.queue import JobQueue


class Store:
    def __init__(
        self, pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]], app: App
    ) -> None:
        self.pool = pool
        self.queue = JobQueue(app)

    async def load_article_for_indexing(
        self, article_id: int
    ) -> ArticleForIndexing | None:
        async with self.pool.connection() as connection:
            row = cast(
                tuple[int, str | None, str, str, str, datetime, bool] | None,
                await (
                    await connection.execute(
                        "SELECT id, title, text, content_hash, canonical_url, first_seen_at, embedding IS NOT NULL FROM articles WHERE id = %s",
                        (article_id,),
                    )
                ).fetchone(),
            )
        return None if row is None else ArticleForIndexing(*row)

    async def prepare_embedding_rebuild(self, traceparent: str | None) -> int:
        async with self.pool.connection() as connection:
            await connection.execute(
                "UPDATE articles SET embedding = NULL, embedding_model = NULL, embedding_dimension = NULL"
            )
        last_article_id, queued_count = 0, 0
        while True:
            async with self.pool.connection() as connection:
                rows = cast(
                    list[tuple[int, str]],
                    await (
                        await connection.execute(
                            "SELECT id, content_hash FROM articles WHERE id > %s ORDER BY id LIMIT 256",
                            (last_article_id,),
                        )
                    ).fetchall(),
                )
                if len(rows) == 0:
                    return queued_count
                for article_id, expected_hash in rows:
                    await self.queue.enqueue_article_indexing(
                        connection, article_id, expected_hash, traceparent
                    )
                last_article_id, _ = rows[-1]
                queued_count += len(rows)

    async def load_feed_validators(
        self, feed_url: str
    ) -> tuple[str | None, str | None]:
        async with self.pool.connection() as connection:
            validators = cast(
                tuple[str | None, str | None] | None,
                await (
                    await connection.execute(
                        "SELECT etag, last_modified FROM feeds WHERE url = %s",
                        (feed_url,),
                    )
                ).fetchone(),
            )
            return validators if validators is not None else (None, None)

    async def update_feed_validators(
        self, feed_url: str, response: FetchResponse
    ) -> None:
        async with self.pool.connection() as connection:
            await connection.execute(
                "UPDATE feeds SET etag = COALESCE(%s, etag), last_modified = COALESCE(%s, last_modified) WHERE url = %s",
                (response.etag, response.last_modified, feed_url),
            )

    async def record_discoveries(
        self,
        feed_url: str,
        response: FetchResponse,
        items: tuple[FeedItem, ...],
        traceparent: str | None,
    ) -> None:
        async with self.pool.connection() as connection:
            corrections: dict[int, datetime] = {}
            for item in sorted(items, key=lambda item: item.discovered_url):
                inserted_discovery = await (
                    await connection.execute(
                        "INSERT INTO discoveries (url, feed_url, first_seen_at) VALUES (%s, %s, %s) ON CONFLICT (url) DO NOTHING RETURNING url",
                        (item.discovered_url, item.feed_url, item.first_seen_at),
                    )
                ).fetchone()
                if inserted_discovery is not None:
                    await self.queue.enqueue_article_ingestion(
                        connection, item, traceparent
                    )
                else:
                    existing = cast(
                        tuple[int | None, datetime] | None,
                        await (
                            await connection.execute(
                                "UPDATE discoveries SET first_seen_at = LEAST(first_seen_at, %s) WHERE url = %s RETURNING article_id, first_seen_at",
                                (item.first_seen_at, item.discovered_url),
                            )
                        ).fetchone(),
                    )
                    if existing is not None:
                        existing_article_id, existing_first_seen_at = existing
                        if existing_article_id is not None:
                            corrections[existing_article_id] = min(
                                corrections.get(
                                    existing_article_id, existing_first_seen_at
                                ),
                                existing_first_seen_at,
                            )
            # Take every discovery lock before any article lock, as save_article does.
            for article_id, first_seen_at in sorted(corrections.items()):
                await connection.execute(
                    "UPDATE articles SET first_seen_at = LEAST(first_seen_at, %s) WHERE id = %s",
                    (first_seen_at, article_id),
                )
            await connection.execute(
                "INSERT INTO feeds VALUES (%s, %s, %s) ON CONFLICT (url) DO UPDATE SET etag = EXCLUDED.etag, last_modified = EXCLUDED.last_modified",
                (feed_url, response.etag, response.last_modified),
            )

    async def discovery_is_complete(self, discovered_url: str) -> bool:
        async with self.pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT article_id FROM discoveries WHERE url = %s",
                    (discovered_url,),
                )
            ).fetchone()
        if row is None:
            raise ValueError("Article has no saved discovery")
        (article_id,) = row
        return article_id is not None

    async def save_article(
        self,
        article: Article,
        traceparent: str | None,
        *,
        discovered_url: str | None = None,
    ) -> bool:
        async with self.pool.connection() as connection:
            if discovered_url is not None:
                discovery = cast(
                    tuple[int | None, datetime] | None,
                    await (
                        await connection.execute(
                            "SELECT article_id, first_seen_at FROM discoveries WHERE url = %s FOR UPDATE",
                            (discovered_url,),
                        )
                    ).fetchone(),
                )
                if discovery is None:
                    raise ValueError("Article has no saved discovery")
                linked_article_id, first_seen_at = discovery
                if linked_article_id is not None:
                    return False
            else:
                first_seen_at = article.first_seen_at
            article_row = cast(
                tuple[int] | None,
                await (
                    await connection.execute(
                        """
                INSERT INTO articles (canonical_url, title, text, content_hash, feed_url, first_seen_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (canonical_url) DO UPDATE SET
                    title = EXCLUDED.title, text = EXCLUDED.text,
                    content_hash = EXCLUDED.content_hash, feed_url = EXCLUDED.feed_url,
                    embedding = NULL, embedding_model = NULL, embedding_dimension = NULL,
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
                ).fetchone(),
            )
            text_changed = article_row is not None
            if article_row is not None:
                (article_id,) = article_row
                await self.queue.enqueue_article_indexing(
                    connection, article_id, article.content_hash, traceparent
                )
            else:
                article_row = cast(
                    tuple[int] | None,
                    await (
                        await connection.execute(
                            "UPDATE articles SET first_seen_at = LEAST(first_seen_at, %s) WHERE canonical_url = %s RETURNING id",
                            (first_seen_at, article.canonical_url),
                        )
                    ).fetchone(),
                )
            if discovered_url is not None:
                if article_row is None:
                    raise RuntimeError("Article disappeared during its transaction")
                (article_id,) = article_row
                await connection.execute(
                    "UPDATE discoveries SET article_id = %s WHERE url = %s",
                    (article_id, discovered_url),
                )
            return text_changed
