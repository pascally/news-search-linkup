import asyncio
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from news_search.model import IndexArticle
from news_search.pipelines.indexing import Indexing
from news_search.storage.articles import Store
from news_search.telemetry import open_telemetry


class Saved(Store):
    def __init__(self, row: IndexArticle | None) -> None:
        self.row = row

    async def for_index(self, article_id: int) -> IndexArticle | None:
        return self.row


class Embeddings:
    def __init__(self) -> None:
        self.inputs: list[tuple[str, ...]] = []

    async def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        self.inputs.append(tuple(texts))
        return ((1.0,) + (0.0,) * 383,)


class Writes:
    def __init__(self) -> None:
        self.saved: list[tuple[int, str]] = []

    async def write(
        self, article_id: int, expected_hash: str, vector: Sequence[float]
    ) -> bool:
        self.saved.append((article_id, expected_hash))
        return True

    async def words(self, text: str, *, limit: int) -> tuple[int, ...]:
        return ()

    async def nearest(self, vector: Sequence[float], *, limit: int) -> tuple[int, ...]:
        return ()


def test_indexing_embeds_title_before_body_and_skips_stale_or_completed_work() -> None:
    row = IndexArticle(
        1,
        "A title",
        "Body text",
        "hash",
        "https://example.test/a",
        datetime.now(UTC),
        False,
    )
    saved = Saved(row)
    embedder, index = Embeddings(), Writes()

    async def scenario() -> None:
        with open_telemetry(None, export_seconds=15) as telemetry:
            pipeline = Indexing(
                store=saved,
                embedder=embedder,
                index=index,
                telemetry=telemetry,
                utcnow=lambda: datetime.now(UTC),
            )
            await pipeline.article(1, "hash")
            saved.row = replace(row, has_embedding=True)
            await pipeline.article(1, "hash")
            await pipeline.article(1, "stale")
            saved.row = None
            await pipeline.article(1, "hash")

    asyncio.run(scenario())
    assert embedder.inputs == [("A title\nBody text",)]
    assert index.saved == [(1, "hash")]
