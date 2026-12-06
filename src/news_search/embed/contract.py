from collections.abc import Sequence
from typing import Protocol

from news_search.model import Vector


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> tuple[Vector, ...]: ...
