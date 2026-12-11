import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from functools import partial
from typing import TYPE_CHECKING, TypedDict

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.config import Config
from news_search.model import Hit, Query
from news_search.pipelines.search import Search
from news_search.query.parse import parse_query
from news_search.storage.migrate import options, require_schema
from news_search.storage.search import load_hits
from news_search.telemetry import open_telemetry
from news_search.wiring.database import configure_connection
from news_search.wiring.embedding import build_embedder, build_index, check_assets

if TYPE_CHECKING:
    from news_search.index.postgres import PostgresIndex


SearchCall = Callable[[str | Query | None], Awaitable[tuple[Hit, ...]]]
HNSW_EF_SEARCH = 800


@asynccontextmanager
async def open_search_index(
    config: Config, *, ef_search: int = HNSW_EF_SEARCH
) -> AsyncIterator[PostgresIndex]:
    await require_schema(config.search_database_url, config.db_timeout_seconds)

    connection_options = options(config.db_timeout_seconds)
    # This is the smallest tested graph search within one hit of exact at 100k.
    connection_options["options"] += f" -c hnsw.ef_search={ef_search}"
    pool = AsyncConnectionPool[AsyncConnection[tuple[object, ...]]](
        conninfo=config.search_database_url,
        min_size=1,
        max_size=config.search_concurrency,
        timeout=config.db_timeout_seconds,
        configure=configure_connection,
        check=AsyncConnectionPool.check_connection,
        kwargs=dict(connection_options),
        open=False,
    )
    async with pool:
        await pool.wait(timeout=config.db_timeout_seconds)
        index = build_index(pool)
        await index.require_model()
        yield index


async def check_search(config: Config) -> None:
    async with open_search_index(config):
        await asyncio.to_thread(check_assets, config.model_dir)


def parse_search_query(raw: str) -> Query:
    return parse_query(raw)


@asynccontextmanager
async def open_search(
    config: Config, *, service_name: str = "news-api"
) -> AsyncIterator[SearchCall]:
    with open_telemetry(
        config.otlp_endpoint,
        export_seconds=config.telemetry_export_seconds,
        service_name=service_name,
    ) as telemetry:
        async with open_search_index(config) as index:
            embedder = await asyncio.to_thread(
                build_embedder,
                config.model_dir,
                threads=config.embed_threads,
                concurrency=config.embed_concurrency,
            )
            yield Search(embedder, index, partial(load_hits, index.pool), telemetry).run


class Result(TypedDict):
    title: str | None
    url: str
    first_seen_at: str


def result_fields(hits: tuple[Hit, ...]) -> list[Result]:
    return [
        Result(
            title=hit.title,
            url=hit.url,
            first_seen_at=hit.first_seen_at.astimezone(UTC).isoformat(),
        )
        for hit in hits
    ]
