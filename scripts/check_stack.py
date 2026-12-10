"""Check the fixture stack, persistent writes and anonymous memory during restart replay."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

import httpx
import psycopg


async def docker(*arguments: str, timeout_seconds: float = 90) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(timeout_seconds):
            stdout, stderr = await process.communicate()
    except BaseException:
        process.kill()
        await process.wait()
        raise
    if process.returncode != 0:
        raise RuntimeError(stderr.decode())
    return stdout.decode() + (stderr.decode() if arguments[0] == "logs" else "")


def snapshot() -> list[tuple[object, ...]]:
    with psycopg.connect(
        os.environ.get(
            "NEWS_TEST_DATABASE_URL", "postgresql://news:news@localhost:55432/news"
        ),
        connect_timeout=3,
        options="-c statement_timeout=3000",
    ) as connection:
        return connection.execute(
            "SELECT canonical_url, content_hash, first_seen_at FROM articles ORDER BY canonical_url"
        ).fetchall()


def index_snapshot() -> list[tuple[object, ...]]:
    with psycopg.connect(
        os.environ.get(
            "NEWS_TEST_DATABASE_URL", "postgresql://news:news@localhost:55432/news"
        ),
        connect_timeout=3,
        options="-c statement_timeout=3000",
    ) as connection:
        return connection.execute(
            "SELECT a.canonical_url, j.args->>'content_hash', j.args->>'traceparent' FROM procrastinate_jobs j JOIN articles a ON a.id = (j.args->>'article_id')::bigint WHERE j.queue_name = 'article_indexing' AND j.status = 'succeeded' ORDER BY a.canonical_url"
        ).fetchall()


async def healthy(container: str) -> None:
    async with asyncio.timeout(120):
        while True:
            state = json.loads(await docker("inspect", container))[0]["State"]
            if state["Health"]["Status"] == "healthy":
                return
            await asyncio.sleep(0.5)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--output", type=Path, default=Path(gettempdir()) / "news-stack.json"
    )
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    containers = {
        service: (await docker("compose", "ps", "-q", service)).strip()
        for service in ("worker", "postgres", "grafana")
    }
    descriptions = {
        name: json.loads(await docker("inspect", container))[0]
        for name, container in containers.items()
    }
    if (
        "NEWS_FEED_URLS=http://fixtures:8000/feed"
        not in descriptions["worker"]["Config"]["Env"]
    ):
        raise RuntimeError(
            "Start the fixtures profile with NEWS_FEED_URLS=http://fixtures:8000/feed first."
        )
    cpus = int((await docker("info", "--format", "{{.NCPU}}")).strip())
    quota = descriptions["worker"]["HostConfig"]["NanoCpus"]
    if quota <= 0 or quota > cpus * 1_000_000_000 / 2:
        raise RuntimeError(
            "Set a positive worker CPU cap at or below half the Docker cores."
        )
    async with asyncio.timeout(60):
        while True:
            if (
                len(await asyncio.to_thread(snapshot)) == 16
                and len(await asyncio.to_thread(index_snapshot)) == 16
            ):
                break
            await asyncio.sleep(0.5)
    before = await asyncio.to_thread(snapshot)
    manifest = json.loads(
        (Path(__file__).parents[1] / "tests/fixtures/replay/expected.json").read_text()
    )
    expected = [
        (
            url.replace("https://replay.test", "http://fixtures:8000"),
            manifest["content_hash"],
        )
        for url in manifest["urls"]
    ]
    if [(row[0], row[1]) for row in before] != expected:
        raise RuntimeError(
            "The fixture stack does not contain the expected articles and hashes"
        )
    pending = await asyncio.to_thread(index_snapshot)
    if [(row[0], row[1]) for row in pending] != expected:
        raise RuntimeError("Completed indexing jobs do not match the saved corpus")
    doctor = json.loads(
        await docker("compose", "exec", "-T", "worker", "news", "doctor")
    )
    if doctor["services"]["database"]["ok"] is not True:
        raise RuntimeError("Worker doctor failed")
    replay_name = "news-replay-" + uuid4().hex[:8]
    peaks = dict.fromkeys(containers, 0)
    grafana = f"http://localhost:{int(os.environ.get('NEWS_GRAFANA_PORT', '3000'))}"
    created = False
    try:
        await docker("compose", "stop", "worker")
        await docker(
            "compose",
            "run",
            "-d",
            "--no-deps",
            "--name",
            replay_name,
            "--entrypoint",
            "python",
            "-e",
            "NEWS_TEST_DATABASE_URL=postgresql://news:news@postgres:5432/news",
            "worker",
            "scripts/replay_ingestion.py",
            "--verify-restart",
            "--runs",
            str(args.runs),
        )
        created = True
        async with asyncio.timeout(600):
            while True:
                state = json.loads(await docker("inspect", replay_name))[0]["State"]
                if not state["Running"]:
                    if state["ExitCode"] != 0 or state["OOMKilled"]:
                        raise RuntimeError(
                            f"Replay worker failed: {json.dumps(state)}\n"
                            + await docker("logs", replay_name)
                        )
                    break
                for name, container in {**containers, "worker": replay_name}.items():
                    try:
                        sample = await docker(
                            "exec", container, "cat", "/sys/fs/cgroup/memory.stat"
                        )
                    except RuntimeError as sampling_error:
                        finished = json.loads(await docker("inspect", container))[0][
                            "State"
                        ]
                        if (
                            name == "worker"
                            and not finished["Running"]
                            and finished["ExitCode"] == 0
                            and not finished["OOMKilled"]
                        ):
                            continue
                        raise RuntimeError(
                            f"Cannot sample {name}: {json.dumps(finished)}\n"
                            + await docker("logs", container)
                        ) from sampling_error
                    values = dict(line.split() for line in sample.splitlines())
                    peaks[name] = max(peaks[name], int(values["anon"]))
                await asyncio.sleep(0.2)
        logs = await docker("logs", replay_name)
        records = [
            json.loads(line) for line in logs.splitlines() if line.startswith("{")
        ]
        report = json.loads(
            next(
                record["message"]
                for record in records
                if record.get("logger") == "news_search.replay"
            )
        )
        stored_trace = report["cases"][-1]["trace_id"]
        async with httpx.AsyncClient(timeout=3) as client:
            async with asyncio.timeout(30):
                while True:
                    trace = await client.get(
                        f"{grafana}/api/datasources/proxy/uid/news-traces/api/traces/{stored_trace}"
                    )
                    if trace.status_code == 200:
                        break
                    if trace.status_code != 404:
                        trace.raise_for_status()
                    await asyncio.sleep(0.5)
        for name, peak in peaks.items():
            if peak > descriptions[name]["HostConfig"]["Memory"]:
                raise RuntimeError(f"{name} exceeds its memory budget: {peak}")
        await docker("compose", "restart", "postgres", "grafana")
        await healthy(containers["postgres"])
        await healthy(containers["grafana"])
        if await asyncio.to_thread(snapshot) != before:
            raise RuntimeError("Restart changed stored articles")
        if await asyncio.to_thread(index_snapshot) != pending:
            raise RuntimeError("Restart changed completed indexing jobs")
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.get(f"{grafana}/api/dashboards/uid/news-ingestion")
            response.raise_for_status()
            if response.json()["dashboard"]["title"] != "News ingestion":
                raise RuntimeError("Missing provisioned dashboard")
            trace = await client.get(
                f"{grafana}/api/datasources/proxy/uid/news-traces/api/traces/{stored_trace}"
            )
            trace.raise_for_status()
        args.output.write_text(
            json.dumps(
                {
                    "anonymous_memory_peak_bytes": peaks,
                    "replay": report,
                    "persistent_articles": len(before),
                    "docker_cores": cpus,
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        try:
            if created:
                await docker("rm", "-f", replay_name)
        finally:
            await docker("compose", "start", "worker")


if __name__ == "__main__":
    asyncio.run(main())
