"""Compare HNSW and exact cosine search on two copies of the saved index."""

import asyncio
import json
import logging
import os
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from statistics import quantiles

import httpx
import uvicorn
from fastapi import FastAPI
from pgvector import Vector
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.api.app import create_app
from news_search.config import Config, load_config
from news_search.embed.contract import Embedder
from news_search.pipelines.search import CANDIDATES, Search
from news_search.storage.migrate import options
from news_search.storage.search import load_hits
from news_search.telemetry import capture_stage_durations
from news_search.wiring.bench_search import TARGET_RATE, require_k6, send_hold
from news_search.wiring.embedding import build_embedder
from news_search.wiring.evaluation import load_evaluation_queries
from news_search.wiring.search import SearchCall, open_search_index

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Mode:
    name: str
    database_url: str
    ef_search: int


def stage_p95(stages: dict[str, list[float]]) -> dict[str, float]:
    return {
        stage: quantiles(times, n=100, method="inclusive")[94]
        for stage, times in stages.items()
    }


@asynccontextmanager
async def serve_comparison(app: FastAPI) -> AsyncIterator[str]:
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if running.done():
                        await running
                        raise RuntimeError("The comparison API exited during startup")
                    await asyncio.sleep(0.05)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await running


async def trial(
    config: Config,
    embedder: Embedder,
    mode: Mode,
    queries: list[tuple[str, str]],
    first_hold: bool,
) -> dict[str, object]:
    @asynccontextmanager
    async def resources() -> AsyncIterator[SearchCall]:
        async with open_search_index(
            replace(config, search_database_url=mode.database_url),
            ef_search=mode.ef_search,
        ) as index:
            if first_hold:
                await verify_plan(index.pool, embedder, queries[0][0], mode)
            yield Search(embedder, index, partial(load_hits, index.pool), telemetry).run

    app = create_app(resources, concurrency=config.search_concurrency)
    result: dict[str, object] = {}
    with capture_stage_durations() as (telemetry, read_durations):
        async with (
            serve_comparison(app) as api,
            httpx.AsyncClient(base_url=api, timeout=10, trust_env=False) as client,
        ):
            for query, _ in queries[:3]:
                (await client.get("/search", params={"q": query})).raise_for_status()
            read_durations()
            if first_hold:
                missed = []
                for query, url in queries:
                    response = await client.get("/search", params={"q": query})
                    response.raise_for_status()
                    if all(hit["url"] != url for hit in response.json()):
                        missed.append(url)
                result.update(
                    matched=len(queries) - len(missed),
                    total=len(queries),
                    missed=missed,
                    eval_p95_ms=stage_p95(read_durations()),
                )
            counts = await send_hold(api, [query for query, _ in queries], TARGET_RATE)
            result.update(
                ok=counts["ok"],
                busy=counts["busy"],
                other=counts["other_errors"],
                missed_sends=counts["dropped"],
            )
            if counts["ok"] > 1 and counts["other_errors"] == 0:
                stages = read_durations()
                if len(stages.get("search", [])) != counts["ok"]:
                    raise ValueError(
                        f"{mode.name} did not record every successful search"
                    )
                result["load_p95_ms"] = stage_p95(stages)
            return result


async def verify_plan(
    pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]],
    embedder: Embedder,
    query: str,
    mode: Mode,
) -> None:
    (vector,) = await embedder.embed((query,))
    async with pool.connection() as connection:
        rows = await (
            await connection.execute(
                """
                EXPLAIN SELECT id FROM articles WHERE embedding IS NOT NULL
                ORDER BY embedding <=> %s LIMIT %s
                """,
                (Vector(vector), CANDIDATES),
            )
        ).fetchall()
    uses_hnsw = any("articles_vectors" in str(row[0]) for row in rows)
    if uses_hnsw != (mode.name != "exact"):
        raise ValueError(f"{mode.name} used the wrong vector query plan: {rows}")


async def compare(config: Config, exact_url: str) -> dict[str, list[dict[str, object]]]:
    await require_k6()
    queries = load_evaluation_queries(Path("eval"))
    modes = [
        Mode("hnsw_50", config.search_database_url, 50),
        Mode("hnsw_200", config.search_database_url, 200),
        Mode("hnsw_400", config.search_database_url, 400),
        Mode("hnsw_800", config.search_database_url, 800),
        Mode("exact", exact_url, 50),
    ]
    for mode in modes:
        async with await AsyncConnection.connect(
            mode.database_url, **options(config.db_timeout_seconds)
        ) as connection:
            state = await (
                await connection.execute(
                    "SELECT count(embedding), to_regclass('articles_vectors') IS NOT NULL FROM articles"
                )
            ).fetchone()
            if state != (100_000, mode.name != "exact"):
                raise ValueError(
                    f"{mode.name} needs 100,000 vectors and the matching index"
                )
    embedder = await asyncio.to_thread(
        build_embedder, config.model_dir, threads=1, concurrency=1
    )
    results: dict[str, list[dict[str, object]]] = {mode.name: [] for mode in modes}
    for turn in range(3):
        for mode in modes[turn:] + modes[:turn]:
            LOGGER.info(
                "Measuring %s at %s searches per second", mode.name, TARGET_RATE
            )
            results[mode.name].append(
                await trial(config, embedder, mode, queries, first_hold=turn == 0)
            )
    return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    config = load_config(os.environ)
    sys.stdout.write(
        json.dumps(
            asyncio.run(compare(config, os.environ["NEWS_EXACT_SEARCH_DATABASE_URL"])),
            indent=2,
        )
        + "\n"
    )
