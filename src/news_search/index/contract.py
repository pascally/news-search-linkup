from typing import Protocol

from news_search.model import Vector


class Index(Protocol):
    async def write(
        self, article_id: int, expected_hash: str, vector: Vector
    ) -> bool: ...
    async def words(self, text: str, *, limit: int) -> tuple[int, ...]: ...
    async def nearest(self, vector: Vector, *, limit: int) -> tuple[int, ...]: ...
