from collections.abc import Sequence
from typing import Protocol


class Index(Protocol):
    async def write(
        self, article_id: int, expected_hash: str, vector: Sequence[float]
    ) -> bool: ...
    async def words(self, text: str, *, limit: int) -> tuple[int, ...]: ...
    async def nearest(
        self, vector: Sequence[float], *, limit: int
    ) -> tuple[int, ...]: ...
