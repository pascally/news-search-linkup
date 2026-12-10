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

# Let good matches on both lists rise even if neither list puts them in its top ten.
CANDIDATES = 50
# Keep the response small.
RESULT_LIMIT = 10
# Soften the advantage of first place with the standard fusion offset.
RANK_CONSTANT = 60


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

    async def run(self, raw: str | Query | None) -> tuple[Hit, ...]:
        started = monotonic()
        outcome = "ok"
        with self.telemetry.stage("search", None):
            try:
                with self.telemetry.stage("search.parse", None):
                    query = raw if isinstance(raw, Query) else parse_query(raw)
                with self.telemetry.stage("search.embed", None):
                    vectors = await self.embedder.embed((query.text,))
                with self.telemetry.stage("search.words", None):
                    word_ids = await self.index.search_words(
                        query.text, limit=CANDIDATES
                    )
                with self.telemetry.stage("search.vectors", None):
                    vector_ids = await self.index.search_vectors(
                        vectors[0], limit=CANDIDATES
                    )
                with self.telemetry.stage("search.fuse", None):
                    ids = fuse(
                        word_ids,
                        vector_ids,
                        limit=RESULT_LIMIT,
                        rank_constant=RANK_CONSTANT,
                    )
                with self.telemetry.stage("search.load", None):
                    return await self.load(ids)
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
                self.telemetry.search_duration.record(
                    monotonic() - started, {"outcome": outcome}
                )
