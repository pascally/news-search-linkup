from collections.abc import Sequence
from math import isfinite
from typing import TYPE_CHECKING, cast

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

if TYPE_CHECKING:
    from pgvector import Vector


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

    def _vector(self, values: Sequence[float]) -> Vector:
        from pgvector import Vector

        if (
            len(values) != self.dimension
            or not all(isfinite(value) for value in values)
            or not any(value != 0 for value in values)
        ):
            raise ValueError(
                f"Expected a nonzero finite vector of {self.dimension} dimensions"
            )
        return Vector(values)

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

    async def write(
        self, article_id: int, expected_hash: str, vector: Sequence[float]
    ) -> bool:
        from pgvector.psycopg import register_vector_async

        value = self._vector(vector)
        async with self.pool.connection() as connection:
            await register_vector_async(connection)
            result = await connection.execute(
                "UPDATE articles SET embedding = %s, embedding_model = %s, embedding_dimension = %s WHERE id = %s AND content_hash = %s AND embedding IS NULL",
                (value, self.model, self.dimension, article_id, expected_hash),
            )
            return result.rowcount == 1

    async def words(self, text: str, *, limit: int) -> tuple[int, ...]:
        if limit < 1:
            raise ValueError("Search limit must be positive")
        async with self.pool.connection() as connection:
            rows = await (
                await connection.execute(
                    "SELECT id FROM articles, websearch_to_tsquery('english', %s) q WHERE word_index @@ q ORDER BY ts_rank_cd(word_index, q) DESC, id LIMIT %s",
                    (text, limit),
                )
            ).fetchall()
        return tuple(cast(int, row[0]) for row in rows)

    async def nearest(self, vector: Sequence[float], *, limit: int) -> tuple[int, ...]:
        from pgvector.psycopg import register_vector_async

        if limit < 1:
            raise ValueError("Search limit must be positive")
        value = self._vector(vector)
        async with self.pool.connection() as connection:
            await register_vector_async(connection)
            rows = await (
                await connection.execute(
                    "SELECT id FROM articles WHERE embedding IS NOT NULL ORDER BY embedding <=> %s LIMIT %s",
                    (value, limit),
                )
            ).fetchall()
        return tuple(cast(int, row[0]) for row in rows)
