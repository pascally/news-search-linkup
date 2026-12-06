from collections.abc import Sequence
from typing import Protocol

Vector = tuple[float, ...]


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> tuple[Vector, ...]: ...
