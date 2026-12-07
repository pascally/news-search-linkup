"""Compare HNSW and exact cosine search on two copies of the saved index."""

import asyncio
import csv
import json
import logging
import os
import sys
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from statistics import quantiles

import httpx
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
from news_search.wiring.database import configure_connection
from news_search.wiring.embedding import build_embedder, build_index
from news_search.wiring.search import SearchCall

LOGGER = logging.getLogger(__name__)
RATE = 20
HOLD_SECONDS = 20


@dataclass(frozen=True)
class Mode:
    name: str
    database_url: str
    ef_search: int


def load_queries() -> list[tuple[str, str]]:
    with Path("eval/queries.csv").open(newline="", encoding="utf-8") as stream:
        return [(row["query"], row["url"]) for row in csv.DictReader(stream)]


def stage_p95(stages: dict[str, list[float]]) -> dict[str, float]:
    return {
        stage: quantiles(times, n=100, method="inclusive")[94]
        for stage, times in stages.items()
    }


async def send_hold(client: httpx.AsyncClient, queries: list[str]) -> Counter[int]:
    async def send(query: str) -> int:
        return (await client.get("/search", params={"q": query})).status_code

    sent = []
    loop = asyncio.get_running_loop()
    started = loop.time()
    for i in range(RATE * HOLD_SECONDS):
        due = started + i / RATE
        await asyncio.sleep(max(0, due - loop.time()))
        if loop.time() < due + 1 / RATE:
            sent.append(asyncio.create_task(send(queries[i % len(queries)])))
    return Counter(await asyncio.gather(*sent))


async def trial(
    config: Config,
    embedder: Embedder,
    mode: Mode,
    queries: list[tuple[str, str]],
    first_hold: bool,
) -> dict[str, object]:
    connection_options = options(config.db_timeout_seconds)
    connection_options["options"] += f" -c hnsw.ef_search={mode.ef_search}"

    @asynccontextmanager
    async def resources() -> AsyncIterator[SearchCall]:
        async with AsyncConnectionPool[AsyncConnection[tuple[object, ...]]](
            conninfo=mode.database_url,
            min_size=1,
            max_size=config.search_concurrency,
            timeout=config.db_timeout_seconds,
            configure=configure_connection,
            check=AsyncConnectionPool.check_connection,
            kwargs=dict(connection_options),
            open=False,
        ) as pool:
            index = build_index(pool)
            await index.require_model()
            if first_hold:
                await verify_plan(pool, embedder, queries[0][0], mode)
            yield Search(embedder, index, partial(load_hits, pool), telemetry).run

    app = create_app(resources, concurrency=config.search_concurrency)
    result: dict[str, object] = {}
    with capture_stage_durations() as (telemetry, read_durations):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://bench"
            ) as client,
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
            counts = await send_hold(client, [query for query, _ in queries])
            result.update(
                ok=counts[200],
                busy=counts[503],
                other=sum(counts.values()) - counts[200] - counts[503],
                missed_sends=RATE * HOLD_SECONDS - sum(counts.values()),
            )
            if counts[200] > 1 and sum(counts.values()) == counts[200] + counts[503]:
                stages = read_durations()
                if len(stages.get("search", [])) != counts[200]:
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
    queries = await asyncio.to_thread(load_queries)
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
            LOGGER.info("Measuring %s at %s searches per second", mode.name, RATE)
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
