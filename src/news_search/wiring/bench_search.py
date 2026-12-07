"""Send fixed-rate search traffic and read server-side latency for each hold."""

import asyncio
import json
from math import inf, isfinite
from typing import TypedDict, cast

import httpx

from news_search.wiring.bench_runtime import Stack, command

Histogram = dict[float, int]
K6_VERSION = "1.3.0"
WARMUP = 5
HOLD_SECONDS = 20
CAP_ORDER = (1, 2, 4, 2, 4, 1, 4, 1, 2)
RAMP_RATES = (10, 20, 30, 40, 60, 80)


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


async def open_trial(
    stack: Stack, client: httpx.AsyncClient, grafana: str, cap: int, warmup_query: str
) -> tuple[str, str, Histogram]:
    previous = set(await histograms(client, grafana))
    stack.env["NEWS_SEARCH_CONCURRENCY"] = str(cap)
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
    api = f"http://{await stack.address('api', 8000)}"
    for _ in range(WARMUP):
        response = await client.get(f"{api}/search", params={"q": warmup_query})
        response.raise_for_status()
    instance, baseline = await wait_histogram(
        client, grafana, excluded=previous, total=WARMUP
    )
    return api, instance, baseline


async def send_hold(
    stack: Stack, api: str, queries: list[str], rate: int, seconds: int
) -> ClientCounts:
    output = await command(
        "k6",
        "run",
        "--quiet",
        "--no-color",
        "--no-usage-report",
        "scripts/bench_search.js",
        limit_seconds=seconds + 15,
        env={
            **stack.env,
            "BENCH_API": api,
            "BENCH_QUERIES": json.dumps(queries),
            "BENCH_RATE": str(rate),
            "BENCH_SECONDS": str(seconds),
        },
    )
    counts = cast(ClientCounts, json.loads(output))
    if counts["sent"] != counts["ok"] + counts["busy"] + counts["other_errors"]:
        raise ValueError("k6 request outcomes do not add up to the number sent")
    return counts


async def server_hold(
    client: httpx.AsyncClient, grafana: str, instance: str, before: Histogram, ok: int
) -> tuple[Histogram, Histogram]:
    if ok == 0:
        return {limit: 0 for limit in before}, before
    previous = set(await histograms(client, grafana)) - {instance}
    selected, after = await wait_histogram(
        client, grafana, excluded=previous, total=before[inf] + ok
    )
    if selected != instance:
        raise ValueError("The API instance changed during the measured hold")
    return histogram_delta(before, after, expected=ok), after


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
