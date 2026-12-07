from datetime import datetime
from typing import cast

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.model import Hit


async def load_hits(
    pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]], ids: tuple[int, ...]
) -> tuple[Hit, ...]:
    if len(ids) == 0:
        return ()
    async with pool.connection() as connection:
        rows = cast(
            list[tuple[int, str | None, str, datetime]],
            await (
                await connection.execute(
                    "SELECT id, title, canonical_url, first_seen_at FROM articles WHERE id = ANY(%s)",
                    (list(ids),),
                )
            ).fetchall(),
        )
    hits = {article_id: Hit(title, url, seen) for article_id, title, url, seen in rows}
    return tuple(hits[article_id] for article_id in ids if article_id in hits)
