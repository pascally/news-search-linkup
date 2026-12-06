import asyncio
from collections.abc import Sequence
from math import isfinite
from pathlib import Path

import onnxruntime
from fastembed import TextEmbedding

from news_search.model import Vector
from news_search.threads import run_in_thread


class LocalEmbedder:
    def __init__(
        self, path: Path, *, model: str, dimension: int, threads: int, concurrency: int
    ) -> None:
        onnxruntime.disable_telemetry_events()
        self.model = TextEmbedding(
            model_name=model,
            threads=threads,
            providers=["CPUExecutionProvider"],
            specific_model_path=str(path),
            local_files_only=True,
        )
        self.dimension = dimension
        self.limit = asyncio.Semaphore(concurrency)

    def _embed(self, texts: Sequence[str]) -> tuple[Vector, ...]:
        vectors = tuple(
            tuple(float(value) for value in vector)
            for vector in self.model.embed(list(texts), batch_size=len(texts))
        )
        if len(vectors) != len(texts) or any(
            len(vector) != self.dimension
            or not all(isfinite(value) for value in vector)
            or not any(value != 0 for value in vector)
            for vector in vectors
        ):
            raise ValueError("Embedding model returned invalid vectors")
        return vectors

    async def embed(self, texts: Sequence[str]) -> tuple[Vector, ...]:
        if len(texts) == 0:
            return ()
        return await run_in_thread(self.limit, lambda: self._embed(texts))
