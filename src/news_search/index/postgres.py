from typing import cast

from pgvector import Vector as PgVector
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.model import Vector


class PostgresIndex:
    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]],
        *,
        model: str,
        dimension: int,
    ) -> None:
        self.pool = pool
        self.model = model
        self.dimension = dimension

    async def require_model(self) -> None:
        async with self.pool.connection() as connection:
            column = await (
                await connection.execute(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = 'articles'::regclass AND attname = 'embedding'"
                )
            ).fetchone()
            mismatch = await (
                await connection.execute(
                    "SELECT 1 FROM articles WHERE embedding IS NOT NULL AND (embedding_model IS DISTINCT FROM %s OR embedding_dimension IS DISTINCT FROM %s) LIMIT 1",
                    (self.model, self.dimension),
                )
            ).fetchone()
        if column != (f"vector({self.dimension})",) or mismatch is not None:
            raise RuntimeError(
                "Embedding model/dimension mismatch. Stop the worker and run news index rebuild; a dimension change also needs a migration."
            )

    async def write(self, article_id: int, expected_hash: str, vector: Vector) -> bool:
        async with self.pool.connection() as connection:
            result = await connection.execute(
                "UPDATE articles SET embedding = %s, embedding_model = %s, embedding_dimension = %s WHERE id = %s AND content_hash = %s AND embedding IS NULL",
                (
                    PgVector(vector),
                    self.model,
                    self.dimension,
                    article_id,
                    expected_hash,
                ),
            )
            return result.rowcount == 1

    async def words(self, text: str, *, limit: int) -> tuple[int, ...]:
        if limit < 1:
            raise ValueError("Search limit must be positive")
        async with self.pool.connection() as connection:
            rows = await (
                await connection.execute(
                    """
                    WITH search_terms AS MATERIALIZED (
                        SELECT array_agg(term) AS terms,
                               string_agg(term::text, ' | ')::tsquery AS any_term
                        FROM (
                            -- Serialize each normalized word as a quoted literal.
                            SELECT array_to_tsvector(ARRAY[word])::text::tsquery AS term
                            FROM unnest(tsvector_to_array(to_tsvector('english', %s))) AS words(word)
                        ) AS query_words
                    )
                    SELECT id
                    FROM articles CROSS JOIN search_terms
                    WHERE word_index @@ any_term
                    ORDER BY (
                        SELECT count(*) FROM unnest(terms) AS query_words(term)
                        WHERE word_index @@ term
                    ) DESC, id
                    LIMIT %s
                    """,
                    (text, limit),
                )
            ).fetchall()
        return tuple(cast(int, row[0]) for row in rows)

    async def nearest(self, vector: Vector, *, limit: int) -> tuple[int, ...]:
        if limit < 1:
            raise ValueError("Search limit must be positive")
        async with self.pool.connection() as connection:
            rows = await (
                await connection.execute(
                    "SELECT id FROM articles WHERE embedding IS NOT NULL ORDER BY embedding <=> %s LIMIT %s",
                    (PgVector(vector), limit),
                )
            ).fetchall()
        return tuple(cast(int, row[0]) for row in rows)
