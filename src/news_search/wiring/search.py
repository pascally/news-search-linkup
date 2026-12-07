import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, asynccontextmanager
from datetime import UTC
from functools import partial
from typing import TYPE_CHECKING, TypedDict

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.config import Config
from news_search.model import Hit, Query
from news_search.pipelines.search import CANDIDATES, Search, run_query
from news_search.pipelines.search import SearchCall as SearchCall
from news_search.storage.migrate import options, require_schema
from news_search.storage.search import load_hits
from news_search.telemetry import Telemetry, open_telemetry
from news_search.wiring.embedding import build_embedder, build_index, check_assets

if TYPE_CHECKING:
    from news_search.index.postgres import PostgresIndex


def _telemetry(config: Config, service_name: str) -> AbstractContextManager[Telemetry]:
    return open_telemetry(
        config.otlp_endpoint,
        export_seconds=config.telemetry_export_seconds,
        service_name=service_name,
    )


@asynccontextmanager
async def search_index(config: Config) -> AsyncIterator[PostgresIndex]:
    await require_schema(config.search_database_url, config.db_timeout_seconds)
    from news_search.wiring.database import configure_connection

    connection_options = options(config.db_timeout_seconds)
    # The default HNSW scan stops at 40 candidates even with LIMIT 50.
    connection_options["options"] += f" -c hnsw.ef_search={CANDIDATES}"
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


@asynccontextmanager
async def _search(config: Config, telemetry: Telemetry) -> AsyncIterator[Search]:
    async with search_index(config) as index:
        embedder = await asyncio.to_thread(
            build_embedder,
            config.model_dir,
            threads=config.embed_threads,
            concurrency=config.embed_concurrency,
        )
        yield Search(embedder, index, partial(load_hits, index.pool), telemetry)


async def check_search(config: Config) -> None:
    async with search_index(config):
        await asyncio.to_thread(check_assets, config.model_dir)


@asynccontextmanager
async def open_search(
    config: Config, *, service_name: str = "news-api"
) -> AsyncIterator[SearchCall]:
    with _telemetry(config, service_name) as telemetry:
        async with _search(config, telemetry) as search:
            yield partial(run_query, execute=search.execute, telemetry=telemetry)


async def search_once(config: Config, raw: str) -> tuple[Hit, ...]:
    with _telemetry(config, "news-cli") as telemetry:

        async def execute(query: Query) -> tuple[Hit, ...]:
            async with _search(config, telemetry) as search:
                return await search.execute(query)

        return await run_query(raw, execute, telemetry)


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
