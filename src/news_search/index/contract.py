from typing import Protocol

from news_search.model import Vector


class Index(Protocol):
    async def write_embedding(
        self, article_id: int, expected_hash: str, vector: Vector
    ) -> bool: ...
    async def search_words(self, text: str, *, limit: int) -> tuple[int, ...]: ...
    async def search_vectors(
        self, vector: Vector, *, limit: int
    ) -> tuple[int, ...]: ...
