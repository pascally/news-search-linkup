"""Measure ingestion, recovery, freshness, and search in one local run."""

import asyncio
import json
import logging
import os
import platform
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time
from typing import cast
from uuid import uuid4

import httpx
from psycopg import AsyncConnection
from psycopg import Error as DatabaseError

from news_search.config import load_config
from news_search.storage.migrate import options
from news_search.storage.queue import analyze_jobs
from news_search.wiring.bench_runtime import (
    PROCESS_LIMITS,
    SECONDS_PER_ARTICLE,
    SERVICES,
    Stack,
    cgroup,
    command,
    metrics,
    progress,
    verify_replay,
)
from news_search.wiring.bench_search import (
    HOLD_SECONDS,
    RAMP_RATES,
    TARGET_RATE,
    Histogram,
    Hold,
    exceeded_target,
    histograms,
    percentile,
    require_k6,
    send_hold,
    server_hold,
    start_cold_api,
)
from news_search.wiring.evaluation import evaluate, load_evaluation_queries

LOGGER = logging.getLogger(__name__)
RATE_CHECK_SECONDS = 120
RECOVERY_ALLOWANCE = 120
STEADY_ALLOWANCE = 12 * 60
COLLECT_SECONDS = 57 * 60
CLEANUP_SECONDS = 112
FRESHNESS_SECONDS = 600


class StopBenchmark(RuntimeError):
    """The planned run cannot safely finish within its time or resource budget."""


@dataclass(frozen=True)
class Bundle:
    revision: str
    bulk: set[str]
    steady: list[str]


def load_bundle(path: Path) -> Bundle:
    if not (path / "articles.sqlite").is_file():
        raise ValueError(
            f"Prepare the frozen corpus at {path} before running news bench"
        )
    plan = json.loads((path / "manifest.json").read_bytes())
    lists = []
    for phase in ("bulk", "steady"):
        data = (path / f"{phase}-urls.txt").read_bytes()
        urls = data.decode().splitlines()
        if (
            sha256(data).hexdigest() != plan[f"{phase}_urls_sha256"]
            or len(set(urls)) != len(urls)
            or len(urls) != plan[f"{phase}_count"]
        ):
            raise ValueError(
                f"The prepared {phase} URL list does not match the manifest"
            )
        lists.append(urls)
    bulk, steady = lists
    if len(bulk) != 100_000 or len(steady) < ceil(
        STEADY_ALLOWANCE / SECONDS_PER_ARTICLE
    ):
        raise ValueError(
            "The benchmark needs 100,000 bulk articles and 12 minutes of fresh articles"
        )
    if set(bulk).intersection(steady):
        raise ValueError("The bulk and steady URL lists overlap")
    return Bundle(str(plan["revision"]), set(bulk), steady)


def projected_finish(
    *, elapsed: float, observed_for: float, indexed: int, expected: int
) -> float | None:
    if indexed == 0:
        return None
    remaining = max(0, expected - indexed) * observed_for / indexed
    return elapsed + remaining + RECOVERY_ALLOWANCE + STEADY_ALLOWANCE + 120


def publish_start(phase: Path, started: float) -> None:
    pending = phase / "start.pending"
    pending.write_text(str(started))
    pending.replace(phase / "start")


async def sample_resources(stack: Stack, peaks: dict[str, dict[str, int]]) -> None:
    while True:
        measurements = await asyncio.gather(
            *(cgroup(stack, service) for service in SERVICES), return_exceptions=True
        )
        for service, measurement in zip(SERVICES, measurements, strict=True):
            if isinstance(measurement, (RuntimeError, TimeoutError)):
                # The API and worker containers are deliberately replaced between phases.
                continue
            if isinstance(measurement, BaseException):
                raise measurement
            peak = peaks[service]
            peak["samples"] += 1
            peak["anon_peak_bytes"] = max(peak["anon_peak_bytes"], measurement["anon"])
        await asyncio.sleep(5)


async def prepare_replay(
    stack: Stack,
    database: AsyncConnection[tuple[object, ...]],
    expected: int,
    report: dict[str, object],
) -> None:
    started = monotonic()
    stack.env["NEWS_BENCH_WORKER_COMMAND"] = "python -m scripts.bench_discovery"
    await stack.run("up", "-d", "--no-deps", "worker")
    await stack.run("wait", "worker", limit_seconds=RATE_CHECK_SECONDS)
    del stack.env["NEWS_BENCH_WORKER_COMMAND"]
    discovered = await progress(database)
    report["initial_polls"] = {
        **discovered,
        "elapsed_seconds": monotonic() - started,
    }
    if discovered != {
        "queued": expected,
        "stored": 0,
        "searchable": 0,
        "running": 0,
        "failed": 0,
    }:
        raise StopBenchmark("The initial RSS polls did not queue the frozen corpus")
    analyzing = monotonic()
    await analyze_jobs(database)
    report["queue_analyze_seconds"] = monotonic() - analyzing
    LOGGER.info(
        "Initial RSS polls queued %s fetch jobs and queue statistics are current",
        expected,
    )


async def replay(
    stack: Stack,
    database: AsyncConnection[tuple[object, ...]],
    bundle: Bundle,
    report: dict[str, object],
    started: float,
    cores: int,
) -> None:
    quota = cores / 2
    embeddings = max(1, int(quota))
    stack.env.update(
        NEWS_WORKER_CPUS=str(quota),
        NEWS_EMBED_CONCURRENCY=str(embeddings),
        NEWS_FETCH_MIN_DELAY_SECONDS="0.001",
    )
    report["replay_settings"] = {
        "worker_cpus": quota,
        "embedding_concurrency": embeddings,
        "fetch_min_delay_seconds": 0.001,
    }
    launched = monotonic()
    expected = len(bundle.bulk)
    await prepare_replay(stack, database, expected, report)
    drain_started = monotonic()
    await stack.run("up", "-d", "--force-recreate", "--no-deps", "worker")
    forecast_checked = False
    killed_at: float | None = None
    while True:
        state = await stack.worker_state()
        if state["Running"] is not True:
            report["replay_worker_state"] = state
            raise StopBenchmark(
                f"The replay worker stopped with exit code {state['ExitCode']}; OOMKilled={state['OOMKilled']}"
            )
        current = await progress(database)
        sampled_at = monotonic()
        elapsed = sampled_at - launched
        report["replay_progress"] = {**current, "elapsed_seconds": elapsed}
        if current["failed"] > 0:
            raise StopBenchmark(
                "A fetch or index job reached a failed terminal state during the replay"
            )
        if not forecast_checked and elapsed >= RATE_CHECK_SECONDS:
            forecast_checked = True
            indexed = current["searchable"]
            drain_elapsed = sampled_at - drain_started
            prediction = projected_finish(
                elapsed=sampled_at - started,
                observed_for=drain_elapsed,
                indexed=indexed,
                expected=expected,
            )
            check = {
                "observed_seconds": elapsed,
                "searchable": indexed,
                "articles_per_second": indexed / elapsed,
                "drain_articles_per_second": indexed / drain_elapsed,
                "projected_total_seconds": prediction,
                "worker_cgroup": await cgroup(stack, "worker"),
            }
            report["two_minute_check"] = check
            LOGGER.info("Two-minute replay check %s", json.dumps(check))
            if prediction is None or prediction > COLLECT_SECONDS + 120:
                raise StopBenchmark(
                    "The two-minute replay rate cannot fit the run and cleanup within the deadline"
                )
        if (
            killed_at is None
            and current["searchable"] >= expected // 2
            and current["running"] > 0
        ):
            killed_at = monotonic()
            await stack.run("kill", "-s", "SIGKILL", "worker")
            halted = await progress(database)
            report["kill_checkpoint"] = {
                **halted,
                "seconds_after_launch": killed_at - launched,
                "worker_state": await stack.worker_state(),
            }
            if halted["running"] == 0:
                raise StopBenchmark(
                    "No fetch or index job was running at the SIGKILL checkpoint"
                )
            LOGGER.info(
                "Killed the replay worker with %s searchable articles",
                halted["searchable"],
            )
            await stack.run("start", "worker")
        if (
            current["searchable"] >= expected
            and current["queued"] == current["running"] == 0
        ):
            if killed_at is None:
                raise StopBenchmark(
                    "The replay drained without a valid SIGKILL checkpoint"
                )
            drained = monotonic()
            verification = await verify_replay(database, bundle.bulk)
            report["replay"] = {
                **verification,
                "drain_after_kill_seconds": drained - killed_at,
                "elapsed_seconds": drained - launched,
                "articles_per_second": expected / (drained - launched),
            }
            if verification["passed"] is not True:
                raise StopBenchmark(
                    "The recovered rows or jobs differ from the frozen corpus"
                )
            return
        await asyncio.sleep(
            min(5, max(0.1, RATE_CHECK_SECONDS - elapsed))
            if not forecast_checked
            else 5
        )


async def freshness(dsn: str, started: float, reserved: list[str]) -> dict[str, object]:
    # Poll the committed vectors so the result includes the wait for the next RSS poll.
    cohort = reserved[: ceil(60 / SECONDS_PER_ARTICLE)]
    observed: dict[str, float] = {}
    last_deadline = (
        started + (len(cohort) - 1) * SECONDS_PER_ARTICLE + FRESHNESS_SECONDS
    )
    async with await AsyncConnection.connect(
        dsn, autocommit=True, **options(5)
    ) as database:
        while len(observed) < len(cohort):
            rows = await (
                await database.execute(
                    "SELECT canonical_url FROM articles WHERE embedding IS NOT NULL AND canonical_url = ANY(%s)",
                    (cohort,),
                )
            ).fetchall()
            now = time()
            for (url,) in rows:
                observed.setdefault(cast(str, url), now)
            if now >= last_deadline:
                break
            await asyncio.sleep(min(1, last_deadline - now))
    ages = [
        observed[url] - started - i * SECONDS_PER_ARTICLE
        for i, url in enumerate(cohort)
        if url in observed
    ]
    on_time = sum(0 <= age <= FRESHNESS_SECONDS for age in ages)
    return {
        "cohort": len(cohort),
        "within_ten_minutes": on_time,
        "within_ten_minutes_percent": 100 * on_time / len(cohort),
        "missing_at_end": len(cohort) - len(observed),
        "observed_delays_seconds": ages,
    }


async def measured_hold(
    database: AsyncConnection[tuple[object, ...]],
    client: httpx.AsyncClient,
    grafana: str,
    api: str,
    previous_instances: set[str],
    before: Histogram,
    queries: list[str],
    rate: int,
) -> tuple[Hold, Histogram]:
    indexed_before = (await progress(database))["searchable"]
    counts = await send_hold(api, queries, rate)
    indexed = (await progress(database))["searchable"] - indexed_before
    note = None
    try:
        histogram, after = await server_hold(
            client, grafana, previous_instances, before, counts["ok"]
        )
    except (TimeoutError, ValueError, httpx.HTTPError) as error:
        histogram, after = {}, before
        note = str(error) or "Timed out waiting for the server histogram"
    if indexed == 0:
        note = note or "No articles became searchable during this hold"
    p50 = percentile(histogram, 0.50) if histogram else None
    p95 = percentile(histogram, 0.95) if histogram else None
    return Hold(
        **counts,
        cap=4,
        rate=rate,
        seconds=HOLD_SECONDS,
        server_p50_ms=None if p50 is None else p50 * 1000,
        server_p95_ms=None if p95 is None else p95 * 1000,
        server_histogram={str(key): value for key, value in histogram.items()},
        server_note=note,
        busy_percent=100 * counts["busy"] / counts["sent"] if counts["sent"] else None,
        indexed_before_hold=indexed_before,
        indexed_during_hold=indexed,
    ), after


async def measure_freshness(
    stack: Stack,
    dsn: str,
    phase: Path,
    bundle: Bundle,
    report: dict[str, object],
) -> None:
    stack.env.update(
        NEWS_WORKER_CPUS="1",
        NEWS_EMBED_CONCURRENCY="1",
        NEWS_FETCH_MIN_DELAY_SECONDS="1",
        NEWS_FEED_URLS="http://corpus-0:8080/steady.xml",
        NEWS_POLL_SECONDS="300",
    )
    started = time()
    await asyncio.to_thread(publish_start, phase, started)
    await stack.run("up", "-d", "--force-recreate", "--no-deps", "worker")
    report["steady_settings"] = {
        "articles_per_day": 100_000,
        "poll_seconds": 300,
        "worker_cpus": 1,
    }
    report["freshness"] = await freshness(dsn, started, bundle.steady)


async def cold_search_phase(
    stack: Stack, grafana: str, report: dict[str, object]
) -> None:
    await stack.run("stop", "worker", limit_seconds=40)
    await stack.run("restart", "postgres", limit_seconds=40)
    await stack.run("up", "-d", "--wait", "--no-recreate", "--no-deps", "postgres")
    dsn = f"postgresql://news:news@{await stack.address('postgres', 5432)}/news"
    # Give the short search run its own poll. The old feed can have a poll due in five minutes.
    stack.env.update(
        NEWS_FEED_URLS="http://corpus-0:8080/steady.xml?phase=search",
        NEWS_POLL_SECONDS="5",
        NEWS_SEARCH_CONCURRENCY="4",
    )
    queries = [query for query, _ in load_evaluation_queries(Path("eval"))]
    ramp: list[Hold] = []
    report["search_ramp"] = ramp
    report["search_break_at_per_second"] = None
    async with (
        await AsyncConnection.connect(dsn, autocommit=True, **options(5)) as database,
        httpx.AsyncClient(timeout=10, trust_env=False) as client,
    ):
        initial = (await progress(database))["searchable"]
        previous_instances = set(await histograms(client, grafana))
        api = await start_cold_api(stack)
        await stack.run("up", "-d", "--force-recreate", "--no-deps", "worker")
        for _ in range(70):
            if (await progress(database))["searchable"] > initial:
                break
            await asyncio.sleep(0.5)
        else:
            raise StopBenchmark(
                "The timed feed produced no vectors for the search ramp"
            )
        before: Histogram = {}
        for rate in RAMP_RATES:
            hold, before = await measured_hold(
                database,
                client,
                grafana,
                api,
                previous_instances,
                before,
                queries,
                rate,
            )
            if not ramp:
                report["search_settings"] = {
                    "initial_vectors": hold["indexed_before_hold"],
                    "poll_seconds": 5,
                    "worker_cpus": 1,
                }
            ramp.append(hold)
            LOGGER.info("Cold search ramp %s", json.dumps(hold))
            if exceeded_target(hold) and report["search_break_at_per_second"] is None:
                report["search_break_at_per_second"] = rate
            if report["search_break_at_per_second"] is not None and rate >= TARGET_RATE:
                break
    config = load_config({"NEWS_SEARCH_DATABASE_URL": dsn})
    report["evaluation"] = await evaluate(config, Path("eval"))


async def other_compose_projects() -> list[str]:
    running = await command(
        "docker",
        "ps",
        "--filter",
        "label=com.docker.compose.project",
        "--format",
        '{{.Label "com.docker.compose.project"}}',
        limit_seconds=10,
    )
    projects = sorted(set(running.splitlines()))
    if projects:
        LOGGER.warning(
            "Other Compose projects are running and may affect the benchmark: %s",
            ", ".join(projects),
        )
    return projects


async def measure(corpus: Path, output: Path) -> int:
    started = monotonic()
    version = await require_k6()
    cores = int(
        await command("docker", "info", "--format", "{{.NCPU}}", limit_seconds=10)
    )
    other_projects = await other_compose_projects()
    bundle = await asyncio.to_thread(load_bundle, corpus)
    peaks = {name: {"anon_peak_bytes": 0, "samples": 0} for name in SERVICES}
    report: dict[str, object] = {
        "started_at": datetime.now(UTC).isoformat(),
        "host": platform.platform(),
        "docker_cores": cores,
        "host_load_at_start": os.getloadavg(),
        "other_compose_projects": other_projects,
        "k6": version,
        "corpus_revision": bundle.revision,
        "resources": peaks,
        "status": "running",
    }
    with TemporaryDirectory(prefix="news-bench-") as directory:
        phase = await asyncio.to_thread(Path(directory).resolve)
        await asyncio.to_thread(
            phase.chmod, 0o755
        )  # The corpus container runs as a different user.
        stack = Stack(f"news-bench-{uuid4().hex[:8]}", corpus, phase)
        sampler: asyncio.Task[None] | None = None
        try:
            async with asyncio.timeout_at(started + COLLECT_SECONDS):
                await stack.run(
                    "up",
                    "-d",
                    "--build",
                    "--wait",
                    "--wait-timeout",
                    "240",
                    "postgres",
                    "grafana",
                    "migrate",
                    "corpus",
                    limit_seconds=300,
                )
                sampler = asyncio.create_task(sample_resources(stack, peaks))
                try:
                    async with asyncio.timeout(5):
                        report["trace_volume_before_replay"] = await metrics(stack)
                except (RuntimeError, TimeoutError) as error:
                    report["trace_volume_before_replay_error"] = str(error)
                dsn = f"postgresql://news:news@{await stack.address('postgres', 5432)}/news"
                grafana = f"http://{await stack.address('grafana', 3000)}"
                async with await AsyncConnection.connect(
                    dsn, autocommit=True, **options(5)
                ) as database:
                    await replay(stack, database, bundle, report, started, cores)
                if monotonic() - started + STEADY_ALLOWANCE > COLLECT_SECONDS:
                    raise StopBenchmark(
                        "The completed replay left too little time for the steady-rate tests"
                    )
                try:
                    async with asyncio.timeout(STEADY_ALLOWANCE):
                        await measure_freshness(stack, dsn, phase, bundle, report)
                        await cold_search_phase(stack, grafana, report)
                except TimeoutError as error:
                    raise StopBenchmark(
                        "The steady-rate phase reached its 12-minute deadline"
                    ) from error
                report["status"] = "completed"
        except StopBenchmark as error:
            report.update(status="stopped", reason=str(error))
        except TimeoutError:
            report.update(
                status="stopped", reason="A measurement or setup deadline expired"
            )
        except (
            ValueError,
            RuntimeError,
            OSError,
            DatabaseError,
            httpx.HTTPError,
            ExceptionGroup,
        ) as error:
            report.update(status="failed", reason=repr(error))
        finally:
            if sampler is not None:
                sampler.cancel()
                (sampling_error,) = await asyncio.gather(
                    sampler, return_exceptions=True
                )
                if isinstance(sampling_error, Exception):
                    report["resource_sampling_error"] = repr(sampling_error)
                try:
                    async with asyncio.timeout(5):
                        report["trace_volume"] = await metrics(stack)
                except (RuntimeError, TimeoutError) as error:
                    report["trace_volume_error"] = str(error)
            if report["status"] != "completed":
                try:
                    logs = await stack.run(
                        "logs",
                        "--no-color",
                        "--tail",
                        "100",
                        "worker",
                        "postgres",
                        limit_seconds=5,
                        merge_stderr=True,
                    )
                    report["recent_service_logs"] = logs[-64_000:]
                except (RuntimeError, TimeoutError) as error:
                    report["service_logs_error"] = repr(error)
            try:
                await stack.run(
                    "down",
                    "--volumes",
                    "--timeout",
                    "10",
                    limit_seconds=CLEANUP_SECONDS,
                )
            except (RuntimeError, TimeoutError) as error:
                report.update(
                    status="failed", cleanup_error=f"{stack.project}: {error}"
                )
            report["elapsed_seconds"] = monotonic() - started
            report["memory_caps_bytes"] = PROCESS_LIMITS
            await asyncio.to_thread(
                output.write_text, json.dumps(report, indent=2, allow_nan=False) + "\n"
            )
    LOGGER.info("Benchmark %s. Results saved to %s", report["status"], output)
    return 0 if report["status"] == "completed" else 1


def run_benchmark(corpus: Path, output: Path) -> int:
    if output.exists():
        raise ValueError(f"Choose a new report path. Already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    return asyncio.run(measure(corpus.resolve(), output))
