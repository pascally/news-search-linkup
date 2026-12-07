"""Send fixed-rate search traffic and read server-side latency for each hold."""

import asyncio
import json
import os
from math import inf, isfinite
from typing import TypedDict, cast

import httpx

from news_search.wiring.bench_runtime import Stack, command

Histogram = dict[float, int]
K6_VERSION = "1.3.0"
TARGET_RATE = 20
HOLD_SECONDS = 20
RAMP_RATES = (10, 20, 30, 40, 60, 80, 100, 120, 160, 200)


class PromSample(TypedDict):
    metric: dict[str, str]
    value: tuple[float, str]


class ClientCounts(TypedDict):
    offered: int
    sent: int
    ok: int
    busy: int
    other_errors: int
    dropped: int
    busy_client_p95_ms: float | None


class Hold(ClientCounts):
    cap: int
    rate: int
    seconds: int
    server_p50_ms: float | None
    server_p95_ms: float | None
    server_histogram: dict[str, int]
    server_note: str | None
    busy_percent: float | None
    indexed_before_hold: int
    indexed_during_hold: int


def histogram_delta(before: Histogram, after: Histogram, *, expected: int) -> Histogram:
    delta = (
        {limit: count - before[limit] for limit, count in after.items()}
        if before.keys() == after.keys()
        else {}
    )
    counts = [delta[limit] for limit in sorted(delta)]
    if (
        delta.get(inf) != expected
        or counts != sorted(counts)
        or (counts and counts[0] < 0)
    ):
        raise ValueError(
            f"Expected a server histogram for {expected} successful requests"
        )
    return delta


def percentile(histogram: Histogram, quantile: float) -> float | None:
    total = histogram[inf]
    if total == 0:
        return None
    rank = total * quantile
    previous_limit, previous_count = 0.0, 0
    for limit, count in sorted(histogram.items()):
        if rank <= count:
            if not isfinite(limit):
                return None
            portion = (rank - previous_count) / (count - previous_count)
            return previous_limit + portion * (limit - previous_limit)
        previous_limit, previous_count = limit, count
    raise ValueError("Invalid server histogram")


async def histograms(client: httpx.AsyncClient, grafana: str) -> dict[str, Histogram]:
    response = await client.get(
        f"{grafana}/api/datasources/proxy/uid/news-metrics/api/v1/query",
        params={
            "query": 'sum by (service_instance_id, le)(news_search_duration_seconds_bucket{job="news-api",outcome="ok"})'
        },
    )
    response.raise_for_status()
    series = cast(list[PromSample], response.json()["data"]["result"])
    result: dict[str, Histogram] = {}
    for sample in series:
        labels = sample["metric"]
        result.setdefault(labels["service_instance_id"], {})[float(labels["le"])] = int(
            float(sample["value"][1])
        )
    return result


async def wait_histogram(
    client: httpx.AsyncClient, grafana: str, *, excluded: set[str], total: int
) -> tuple[str, Histogram]:
    async with asyncio.timeout(35):
        while True:
            for instance, buckets in (await histograms(client, grafana)).items():
                if instance in excluded:
                    continue
                count = buckets.get(inf, 0)
                if count > total:
                    raise ValueError(f"Expected {total} API successes, got {count}")
                if count == total:
                    return instance, buckets
            await asyncio.sleep(0.5)


async def start_cold_api(stack: Stack) -> str:
    await stack.run(
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "30",
        "--force-recreate",
        "--no-deps",
        "api",
        limit_seconds=40,
    )
    return f"http://{await stack.address('api', 8000)}"


async def require_k6() -> str:
    version = await command("k6", "version", limit_seconds=5)
    if version.split()[1] != f"v{K6_VERSION}":
        raise ValueError(f"Install k6 v{K6_VERSION} to run this benchmark")
    return version


async def send_hold(api: str, queries: list[str], rate: int) -> ClientCounts:
    output = await command(
        "k6",
        "run",
        "--quiet",
        "--no-color",
        "--no-usage-report",
        "scripts/bench_search.js",
        limit_seconds=HOLD_SECONDS + 15,
        env={
            **{
                name: value
                for name, value in os.environ.items()
                if not name.startswith("K6_")
            },
            "BENCH_API": api,
            "BENCH_QUERIES": json.dumps(queries),
            "BENCH_RATE": str(rate),
            "BENCH_SECONDS": str(HOLD_SECONDS),
        },
    )
    counts = cast(ClientCounts, json.loads(output))
    if counts["sent"] != counts["ok"] + counts["busy"] + counts["other_errors"]:
        raise ValueError("k6 request outcomes do not add up to the number sent")
    return counts


async def server_hold(
    client: httpx.AsyncClient,
    grafana: str,
    previous_instances: set[str],
    before: Histogram,
    ok: int,
) -> tuple[Histogram, Histogram]:
    if ok == 0:
        return {limit: 0 for limit in before}, before
    _, after = await wait_histogram(
        client, grafana, excluded=previous_instances, total=before.get(inf, 0) + ok
    )
    return histogram_delta(before or dict.fromkeys(after, 0), after, expected=ok), after


def exceeded_target(hold: Hold) -> bool:
    if (
        hold["dropped"]
        or abs(hold["offered"] - hold["rate"] * hold["seconds"]) > 1
        or hold["server_note"] is not None
    ):
        raise ValueError(
            "The load step is incomplete and cannot place the search limit"
        )
    p95 = hold["server_p95_ms"]
    return hold["busy"] > 0 or hold["other_errors"] > 0 or p95 is None or p95 >= 200
