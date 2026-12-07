import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import monotonic

from news_search.embed.contract import Embedder
from news_search.index.contract import Index
from news_search.model import Hit, InvalidQuery, Query
from news_search.query.parse import parse_query
from news_search.rank.fusion import fuse
from news_search.telemetry import Telemetry

CANDIDATES = 50

SearchCall = Callable[[str | None], Awaitable[tuple[Hit, ...]]]


async def run_query(
    raw: str | None,
    execute: Callable[[Query], Awaitable[tuple[Hit, ...]]],
    telemetry: Telemetry,
) -> tuple[Hit, ...]:
    started = monotonic()
    outcome = "ok"
    with telemetry.stage("search", None):
        try:
            with telemetry.stage("search.parse", None):
                query = parse_query(raw)
            return await execute(query)
        except InvalidQuery:
            outcome = "invalid"
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "error"
            logging.getLogger(__name__).exception("Search failed")
            raise
        finally:
            telemetry.search_duration.record(
                monotonic() - started, {"outcome": outcome}
            )


class Search:
    def __init__(
        self,
        embedder: Embedder,
        index: Index,
        load: Callable[[tuple[int, ...]], Awaitable[tuple[Hit, ...]]],
        telemetry: Telemetry,
    ) -> None:
        self.embedder = embedder
        self.index = index
        self.load = load
        self.telemetry = telemetry

    async def execute(self, query: Query) -> tuple[Hit, ...]:
        with self.telemetry.stage("search.embed", None):
            vectors = await self.embedder.embed((query.text,))
        with self.telemetry.stage("search.words", None):
            words = await self.index.words(query.text, limit=CANDIDATES)
        with self.telemetry.stage("search.vectors", None):
            nearest = await self.index.nearest(vectors[0], limit=CANDIDATES)
        with self.telemetry.stage("search.fuse", None):
            ids = fuse(words, nearest, limit=10)
        with self.telemetry.stage("search.load", None):
            return await self.load(ids)
