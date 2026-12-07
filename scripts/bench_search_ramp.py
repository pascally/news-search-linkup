"""Time a fresh API against a 100k copy in the retained benchmark project."""

import argparse
import asyncio
import json
import os
from math import inf
from pathlib import Path
from time import time
from urllib.parse import quote

import httpx
from psycopg import AsyncConnection

from news_search.wiring.bench_runtime import Stack, cgroup, command
from news_search.wiring.bench_search import (
    HOLD_SECONDS,
    K6_VERSION,
    RAMP_RATES,
    Histogram,
    Hold,
    exceeded_target,
    histogram_delta,
    histograms,
    percentile,
    send_hold,
    wait_histogram,
)
from news_search.wiring.benchmark import load_queries, publish_start


async def ramp(stack: Stack, database: str, output: Path) -> None:
    if database == "news":
        raise ValueError("Use a disposable copy of the 100k database")
    version = await command("k6", "version", limit_seconds=5)
    if version.split()[1] != f"v{K6_VERSION}":
        raise ValueError(f"Install k6 v{K6_VERSION} to run this benchmark")
    cores = int(
        await command("docker", "info", "--format", "{{.NCPU}}", limit_seconds=5)
    )
    load = os.getloadavg()
    db = quote(database, safe="")
    uri = f"postgresql://news:news@postgres:5432/{db}"
    stack.env["NEWS_SEARCH_DATABASE_URL"] = uri
    address = await stack.address("postgres", 5432)
    grafana = f"http://{await stack.address('grafana', 3000)}"
    queries = load_queries()
    async with (
        httpx.AsyncClient(timeout=10) as client,
        await AsyncConnection.connect(
            f"postgresql://news:news@{address}/{db}", autocommit=True
        ) as connection,
    ):
        row = await (
            await connection.execute(
                "SELECT coalesce(max(id), 0), count(embedding), "
                "pg_size_bytes(current_setting('shared_buffers')), "
                "pg_relation_size('articles_vectors') FROM articles"
            )
        ).fetchone()
        if row is None or row[1] != 100_000 or row[2] < row[3]:
            raise ValueError(f"Need 100,000 vectors and room for HNSW in cache: {row}")
        last_id, initial, shared_bytes, hnsw_bytes = row

        async def indexed() -> int:
            count = await (
                await connection.execute(
                    "SELECT count(embedding) FROM articles WHERE id > %s", (last_id,)
                )
            ).fetchone()
            if count is None:
                raise ValueError("Missing new-vector count")
            return int(count[0])

        await stack.run(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "30",
            "--no-deps",
            "--no-build",
            "--force-recreate",
            "api",
            limit_seconds=40,
        )
        api = f"http://{await stack.address('api', 8000)}"
        previous = set(await histograms(client, grafana))
        phase = Path(stack.env["NEWS_BENCH_PHASE"])
        publish_start(phase, time())
        worker = await stack.run(
            "run",
            "-d",
            "--rm",
            "--no-deps",
            "--pull",
            "never",
            "-e",
            f"NEWS_DATABASE_URL={uri}",
            "-e",
            "NEWS_FEED_URLS=http://corpus-0:8080/steady.xml",
            "-e",
            "NEWS_POLL_SECONDS=5",
            "worker",
        )
        before: Histogram = {}
        holds: list[Hold] = []
        samples: list[dict[str, int]] = []
        first_break = None
        try:
            for _ in range(70):
                if await indexed() > 0:
                    break
                await asyncio.sleep(0.5)
            else:
                raise ValueError("The timed feed did not produce any vectors")
            for rate in (*RAMP_RATES, 100, 120, 160, 200):
                seen = await indexed()
                counts = await send_hold(stack, api, queries, rate, HOLD_SECONDS)
                growth = await indexed() - seen
                _, after = await wait_histogram(
                    client,
                    grafana,
                    excluded=previous,
                    total=before.get(inf, 0) + counts["ok"],
                )
                bins = histogram_delta(
                    before or dict.fromkeys(after, 0), after, expected=counts["ok"]
                )
                before = after
                p50, p95 = percentile(bins, 0.50), percentile(bins, 0.95)
                if growth <= 0 or p50 is None or p95 is None:
                    raise ValueError(
                        f"Need indexed arrivals and successful searches at {rate}/s"
                    )
                hold = Hold(
                    **counts,
                    cap=4,
                    rate=rate,
                    seconds=HOLD_SECONDS,
                    server_p50_ms=p50 * 1000,
                    server_p95_ms=p95 * 1000,
                    server_histogram={str(key): value for key, value in bins.items()},
                    busy_percent=100 * counts["busy"] / counts["sent"],
                    server_note=None,
                    indexed_during_hold=growth,
                )
                holds.append(hold)
                memory = await cgroup(stack, "postgres")
                samples.append({key: memory[key] for key in ("anon", "shmem")})
                try:
                    if exceeded_target(hold) and first_break is None:
                        first_break = rate
                except ValueError as error:
                    hold["server_note"] = str(error)
                await asyncio.to_thread(
                    output.write_text,
                    json.dumps(
                        {
                            "docker_cores": cores,
                            "host_load_at_start": load,
                            "k6": version,
                            "initial_vectors": initial,
                            "shared_buffers_bytes": shared_bytes,
                            "hnsw_bytes": hnsw_bytes,
                            "poll_seconds": 5,
                            "break_at_per_second": first_break,
                            "postgres_memory_samples": samples,
                            "holds": holds,
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                if hold["server_note"] is not None:
                    raise ValueError(hold["server_note"])
                if first_break is not None and rate >= 20:
                    break
        finally:
            await command("docker", "stop", worker, limit_seconds=35)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--phase", type=Path, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(
        ramp(
            Stack(args.project, args.corpus.resolve(), args.phase.resolve()),
            args.database,
            args.output,
        )
    )
