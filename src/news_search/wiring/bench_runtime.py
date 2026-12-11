"""Run and observe a disposable Compose stack for the benchmark."""

import asyncio
import json
import os
import re
from contextlib import suppress
from pathlib import Path
from typing import TypedDict, cast

from psycopg import AsyncConnection

from news_search.wiring.embedding import DIMENSION, MODEL

SERVICES = ("worker", "api", "postgres", "grafana", "corpus")
SECONDS_PER_ARTICLE = 86400 / 100_000
PROCESS_LIMITS = {
    "worker": 512 * 1024**2,
    "api": 512 * 1024**2,
    "postgres": 1536 * 1024**2,
    "grafana": 1024 * 1024**2,
    "corpus": 128 * 1024**2,
}


async def command(
    *args: str,
    limit_seconds: float,
    env: dict[str, str] | None = None,
    merge_stderr: bool = False,
) -> str:
    process = await asyncio.create_subprocess_exec(
        *args,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(limit_seconds):
            stdout, stderr = await process.communicate()
    except TimeoutError, asyncio.CancelledError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    if process.returncode != 0:
        detail = (stderr or stdout).decode(errors="replace").strip()
        raise RuntimeError(f"{' '.join(args[:3])} failed: {detail[-3000:]}")
    return stdout.decode(errors="replace").strip()


class Stack:
    def __init__(self, project: str, corpus: Path, phase: Path) -> None:
        self.project = project
        self.args = (
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-p",
            project,
            "-f",
            "compose.yaml",
            "-f",
            "compose.bench.yaml",
        )
        self.env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("NEWS_", "COMPOSE_", "K6_"))
        }
        self.env.update(
            NEWS_BENCH_CORPUS=str(corpus),
            NEWS_BENCH_PHASE=str(phase),
            NEWS_FEED_URLS=",".join(
                f"http://corpus-{i}:8080/feeds/{i}.xml" for i in range(8)
            ),
        )

    async def run(
        self, *args: str, limit_seconds: float = 30, merge_stderr: bool = False
    ) -> str:
        return await command(
            *self.args,
            *args,
            limit_seconds=limit_seconds,
            env=self.env,
            merge_stderr=merge_stderr,
        )

    async def address(self, service: str, port: int) -> str:
        address = await self.run("port", service, str(port))
        if re.fullmatch(r"127\.0\.0\.1:[0-9]+", address) is None:
            raise RuntimeError(f"Expected a loopback port for {service}")
        return address

    async def worker_state(self) -> dict[str, object]:
        container = await self.run("ps", "-aq", "worker")
        if not container:
            raise RuntimeError("The replay worker container is missing")
        state = cast(
            dict[str, object],
            json.loads(
                await command(
                    "docker",
                    "inspect",
                    "--format",
                    "{{json .State}}",
                    container,
                    limit_seconds=10,
                )
            ),
        )
        return {
            key: state[key]
            for key in (
                "Status",
                "Running",
                "ExitCode",
                "OOMKilled",
                "Error",
                "StartedAt",
                "FinishedAt",
            )
        }


class Progress(TypedDict):
    stored: int
    searchable: int
    queued: int
    running: int
    failed: int


async def progress(database: AsyncConnection[tuple[object, ...]]) -> Progress:
    row = cast(
        tuple[int, int, int, int, int],
        await (
            await database.execute("""
        SELECT (SELECT count(*) FROM articles),
               (SELECT count(*) FROM articles WHERE embedding IS NOT NULL),
               count(*) FILTER (WHERE status = 'todo'),
               count(*) FILTER (WHERE status IN ('doing', 'aborting')),
               count(*) FILTER (WHERE status IN ('failed', 'cancelled', 'aborted'))
        FROM procrastinate_jobs WHERE queue_name IN ('article_ingestion', 'article_indexing')
    """)
        ).fetchone(),
    )
    return Progress(
        stored=row[0], searchable=row[1], queued=row[2], running=row[3], failed=row[4]
    )


async def verify_replay(
    database: AsyncConnection[tuple[object, ...]], expected: set[str]
) -> dict[str, int | bool]:
    rows = cast(
        list[tuple[str, bool]],
        await (
            await database.execute(
                """
        SELECT canonical_url, embedding IS NOT NULL AND embedding_model = %s
               AND embedding_dimension = %s FROM articles
    """,
                (MODEL, DIMENSION),
            )
        ).fetchall(),
    )
    actual = {url for url, _ in rows}
    jobs = cast(
        list[tuple[str, int, int, int]],
        await (
            await database.execute("""
        SELECT queue_name, count(*), count(DISTINCT CASE queue_name
               WHEN 'article_ingestion' THEN args->>'url' ELSE args->>'article_id' END),
               count(*) FILTER (WHERE status = 'succeeded')
        FROM procrastinate_jobs WHERE queue_name IN ('article_ingestion', 'article_indexing')
        GROUP BY queue_name
    """)
        ).fetchall(),
    )
    (current_jobs,) = cast(
        tuple[int],
        await (
            await database.execute("""
        SELECT count(*) FROM procrastinate_jobs j JOIN articles a
          ON j.args->>'article_id' = a.id::text AND j.args->>'content_hash' = a.content_hash
        WHERE j.queue_name = 'article_indexing' AND j.status = 'succeeded'
    """)
        ).fetchone(),
    )
    duplicates = sum(total - distinct for _, total, distinct, _ in jobs)
    missing = len(expected - actual)
    unexpected = len(actual - expected)
    current = sum(bool(ready) for _, ready in rows)
    finished_jobs = {queue: succeeded for queue, _, _, succeeded in jobs}
    return {
        "passed": missing == unexpected == duplicates == 0
        and len(rows) == current == current_jobs == len(expected)
        and finished_jobs
        == {"article_ingestion": len(expected), "article_indexing": len(expected)},
        "missing_urls": missing,
        "unexpected_urls": unexpected,
        "duplicate_jobs": duplicates,
        "current_vectors": current,
        "current_index_jobs": current_jobs,
        "finished_fetch_jobs": finished_jobs.get("article_ingestion", 0),
        "finished_index_jobs": finished_jobs.get("article_indexing", 0),
    }


async def cgroup(stack: Stack, service: str) -> dict[str, int]:
    raw = await stack.run(
        "exec",
        "-T",
        service,
        "cat",
        "/sys/fs/cgroup/memory.stat",
        "/sys/fs/cgroup/cpu.stat",
        limit_seconds=6,
    )
    return {
        key: int(value) for key, value in (line.split() for line in raw.splitlines())
    }


async def metrics(stack: Stack) -> dict[str, int]:
    raw = await stack.run(
        "exec",
        "-T",
        "grafana",
        "curl",
        "-fsS",
        "--max-time",
        "4",
        "http://127.0.0.1:8888/metrics",
    )
    result: dict[str, int] = {}
    for metric in (
        "receiver_accepted_spans",
        "receiver_refused_spans",
        "exporter_send_failed_spans",
    ):
        values = re.findall(
            rf"^otelcol_{metric}(?:_total)?(?:\{{[^\n]*\}})? ([\d.eE+\-]+)$", raw, re.M
        )
        result[metric] = sum(int(float(value)) for value in values)
    size = await stack.run("exec", "-T", "grafana", "du", "-sk", "/data/tempo")
    result["tempo_disk_kib"] = int(size.split()[0])
    result["grafana_cpu_usec"] = (await cgroup(stack, "grafana"))["usage_usec"]
    return result
