"""Replay saved responses, including a real kill after commit and before acknowledgement."""

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic
from typing import LiteralString, TypedDict, cast
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from procrastinate import JobContext
from procrastinate.worker import Worker
from psycopg import sql
from psycopg.conninfo import make_conninfo

from news_search.config import load_config
from news_search.storage.migrate import migrate, options
from news_search.wiring.admin import open_admin
from news_search.wiring.doctor import setup_logging

SCRIPT = Path(__file__).resolve()
FIXTURES = SCRIPT.parents[1] / "tests/fixtures"


class Manifest(TypedDict):
    urls: list[str]
    content_hash: str
    original_url: str


def publish_checkpoint(path: Path, job_id: int | None) -> None:
    if job_id is None:
        raise RuntimeError("Running replay job has no ID")
    pending = path.with_suffix(".pending")
    pending.write_text(str(job_id))
    pending.replace(path)


def query(
    database: str, statement: LiteralString, parameters: tuple[object, ...] = ()
) -> list[tuple[object, ...]]:
    with psycopg.connect(database, **options(5)) as connection:
        return connection.execute(statement, parameters).fetchall()


async def worker(
    database: str, mode: str, checkpoint: Path, manifest: Manifest, stage: str
) -> None:
    from news_search.wiring.worker import open_worker

    original_client = httpx.AsyncClient
    paused = False

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/feed":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rss+xml"},
                content=(FIXTURES / "replay/feed.xml").read_bytes(),
            )
        page = (
            (FIXTURES / "pages/nasa.html")
            .read_bytes()
            .replace(manifest["original_url"].encode(), str(request.url).encode())
        )
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=page)

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    async def after_commit(
        call_next: Callable[[], Awaitable[object]],
        context: JobContext,
        running_worker: Worker,
    ) -> object:
        async def pause() -> None:
            nonlocal paused
            paused = True
            await asyncio.to_thread(publish_checkpoint, checkpoint, context.job.id)
            if mode == "crash":
                await asyncio.Event().wait()
            else:
                while True:
                    if checkpoint.with_suffix(".release").exists():
                        break
                    await asyncio.sleep(0.01)

        if (
            mode != "normal"
            and not paused
            and stage == "index-before"
            and context.job.task_name == "index_article"
            and cast(
                int,
                query(
                    database,
                    "SELECT count(*) FROM articles WHERE embedding IS NOT NULL",
                )[0][0],
            )
            >= 8
        ):
            await pause()
        result = await call_next()
        if (
            mode != "normal"
            and not paused
            and (
                (
                    stage == "fetch"
                    and context.job.task_name == "ingest_article"
                    and query(database, "SELECT count(*) FROM articles") == [(8,)]
                )
                or (
                    stage == "index-after"
                    and context.job.task_name == "index_article"
                    and query(
                        database,
                        "SELECT count(*) FROM articles WHERE embedding IS NOT NULL",
                    )
                    >= [(8,)]
                )
            )
        ):
            await pause()
        return result

    config = replace(
        load_config(os.environ),
        database_url=database,
        feed_urls=("https://replay.test/feed",),
        stalled_seconds=0.5,
        retry_base_seconds=0.01,
        retry_max_seconds=0.02,
        fetch_limits=replace(load_config({}).fetch_limits, min_delay_seconds=0.001),
    )
    with patch("httpx.AsyncClient", client):
        async with open_worker(config) as app:
            await app.run_worker_async(
                task_middleware=[after_commit], fetch_job_polling_interval=0.01
            )


async def wait_for(
    condition: Callable[[], bool], child: asyncio.subprocess.Process
) -> None:
    async with asyncio.timeout(20):
        while True:
            if condition():
                return
            if child.returncode is not None:
                raise RuntimeError(f"Replay worker exited with code {child.returncode}")
            # Parent and child share the worker CPU cap; avoid spending it on polling.
            await asyncio.sleep(0.2)


async def replay(
    database: str, mode: str, directory: Path, manifest: Manifest, stage: str = "fetch"
) -> dict[str, str | int | float | bool | None]:
    checkpoint = directory / "checkpoint"
    log_path = directory / "worker.log"
    logfile = log_path.open("wb")
    environment = {**os.environ, "NEWS_REPLAY_DATABASE": database}

    async def start(pause_mode: str) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            str(SCRIPT),
            "--worker",
            "--mode",
            pause_mode,
            "--checkpoint",
            str(checkpoint),
            "--stage",
            stage,
            env=environment,
            stdout=logfile,
            stderr=asyncio.subprocess.STDOUT,
        )

    child = await start("normal" if mode == "baseline" else mode)
    drain_started = monotonic()
    recovery_seconds = None
    committed_before_ack = 0
    try:
        if mode != "baseline":
            await wait_for(checkpoint.exists, child)
            job_id = int(checkpoint.read_text())
            if query(
                database,
                "SELECT status FROM procrastinate_jobs WHERE id = %s",
                (job_id,),
            ) != [("doing",)]:
                raise RuntimeError("Checkpoint was not before job acknowledgement")
            committed_before_ack = cast(
                int, query(database, "SELECT count(*) FROM articles")[0][0]
            )
            if stage != "fetch":
                vector_state = query(
                    database,
                    "SELECT a.embedding IS NOT NULL FROM articles a JOIN procrastinate_jobs j ON a.id = (j.args->>'article_id')::bigint WHERE j.id = %s",
                    (job_id,),
                )
                if vector_state != [(stage == "index-after",)]:
                    raise RuntimeError(
                        "Index checkpoint was on the wrong side of commit"
                    )
            interrupted = monotonic()
            if mode == "crash":
                child.kill()
                await child.wait()
                # Accelerate the configured stale threshold without changing worker recovery.
                await asyncio.sleep(0.6)
            else:
                child.terminate()
                checkpoint.with_suffix(".release").touch()
                await asyncio.wait_for(child.wait(), 10)
                if child.returncode != 0 or query(
                    database,
                    "SELECT status FROM procrastinate_jobs WHERE id = %s",
                    (job_id,),
                ) != [("succeeded",)]:
                    raise RuntimeError("Graceful stop did not drain its running job")
            child = await start("normal")
            drain_started = monotonic()
            if mode == "crash":
                await wait_for(
                    lambda: (
                        cast(
                            int,
                            query(
                                database,
                                "SELECT attempts FROM procrastinate_jobs WHERE id = %s",
                                (job_id,),
                            )[0][0],
                        )
                        >= 1
                    ),
                    child,
                )
                recovery_seconds = monotonic() - interrupted
        await wait_for(
            lambda: (
                query(
                    database,
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name IN ('article_ingestion', 'article_indexing') AND status = 'succeeded'",
                )
                == [(2 * len(manifest["urls"]),)]
            ),
            child,
        )
        drained = monotonic() - drain_started
        before = query(
            database,
            "SELECT canonical_url, content_hash, first_seen_at FROM articles ORDER BY canonical_url",
        )
        expected = [(url, manifest["content_hash"]) for url in sorted(manifest["urls"])]
        if [(row[0], row[1]) for row in before] != expected:
            raise RuntimeError("Stored articles do not match the saved corpus")
        index_jobs = query(
            database,
            "SELECT a.canonical_url, j.args->>'content_hash' FROM procrastinate_jobs j JOIN articles a ON a.id = (j.args->>'article_id')::bigint WHERE j.queue_name = 'article_indexing' AND j.status = 'succeeded' ORDER BY a.canonical_url",
        )
        if index_jobs != expected:
            raise RuntimeError("Completed indexing jobs are missing or duplicated")
        vectors = query(
            database,
            "SELECT canonical_url, embedding::text, embedding_model, embedding_dimension FROM articles ORDER BY canonical_url",
        )
        if len(vectors) != len(expected) or any(
            row[1] is None or row[2:] != ("sentence-transformers/all-MiniLM-L6-v2", 384)
            for row in vectors
        ):
            raise RuntimeError("Current embeddings are missing or use another model")
        async with open_admin(replace(load_config({}), database_url=database)) as app:
            replay_job = await app.configure_task(
                "poll_feed", queue="feed_poll", lock="replay.test", lock_mode="mutex"
            ).defer_async(feed_url="https://replay.test/feed")
        await wait_for(
            lambda: (
                query(
                    database,
                    "SELECT status FROM procrastinate_jobs WHERE id = %s",
                    (replay_job,),
                )
                == [("succeeded",)]
            ),
            child,
        )
        if query(
            database,
            "SELECT canonical_url, content_hash, first_seen_at FROM articles ORDER BY canonical_url",
        ) != before or query(
            database,
            "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'",
        ) != [(16,)]:
            raise RuntimeError(
                "Rerunning saved inputs changed articles or indexing jobs"
            )
        if (
            query(
                database,
                "SELECT canonical_url, embedding::text, embedding_model, embedding_dimension FROM articles ORDER BY canonical_url",
            )
            != vectors
        ):
            raise RuntimeError("Rerun changed committed embeddings")
        fetch_count = cast(
            int,
            query(
                database,
                "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion'",
            )[0][0],
        )
        if fetch_count != len(expected):
            raise RuntimeError("Repeated discovery created duplicate fetch jobs")
        if child.returncode is None:
            child.terminate()
        await asyncio.wait_for(child.wait(), 10)
        if child.returncode != 0:
            raise RuntimeError(f"Replay worker exited with code {child.returncode}")
        traceparent = str(
            query(
                database,
                "SELECT args->>'traceparent' FROM procrastinate_jobs WHERE queue_name = 'article_indexing' LIMIT 1",
            )[0][0]
        )
        return {
            "mode": mode,
            "stage": stage,
            "articles": len(before),
            "fetch_jobs": fetch_count,
            "index_jobs": len(index_jobs),
            "vectors": len(vectors),
            "rerun_identical": True,
            "committed_before_ack": committed_before_ack,
            "recovery_seconds": recovery_seconds,
            "drain_seconds": drained,
            "trace_id": traceparent.split("-")[1],
        }
    except BaseException:
        logfile.flush()
        logging.getLogger("news_search.replay").error("%s", log_path.read_text())
        raise
    finally:
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), 10)
            except TimeoutError:
                child.kill()
                await child.wait()
        logfile.close()


async def main(*, indexing: bool = False) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-restart", action="store_true")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--output", type=Path, default=Path(gettempdir()) / "news-search-replay.json"
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--stage",
        choices=["fetch", "index-before", "index-after"],
        default="fetch",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--mode",
        choices=["normal", "baseline", "crash", "graceful"],
        default="normal",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--checkpoint", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    manifest = cast(
        Manifest, json.loads((FIXTURES / "replay/expected.json").read_text())
    )
    if args.worker:
        await worker(
            os.environ["NEWS_REPLAY_DATABASE"],
            args.mode,
            args.checkpoint,
            manifest,
            args.stage,
        )
        return
    if args.runs < 1:
        parser.error("--runs must be positive")
    cases = []
    admin = os.environ.get(
        "NEWS_TEST_DATABASE_URL", "postgresql://news:news@localhost:55432/news"
    )
    for repetition in range(args.runs * (2 if indexing else 1)):
        stage = ("index-before", "index-after")[repetition % 2] if indexing else "fetch"
        for mode in (
            ["baseline", "crash", "graceful"] if args.verify_restart else ["baseline"]
        ):
            name = "replay_" + uuid4().hex
            with psycopg.connect(admin, autocommit=True, **options(10)) as connection:
                connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
                )
                try:
                    database = make_conninfo(admin, dbname=name)
                    migrate(database)
                    with TemporaryDirectory() as directory:
                        case = await replay(
                            database, mode, Path(directory), manifest, stage
                        )
                        cases.append({**case, "run": repetition + 1})
                finally:
                    connection.execute(
                        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                            sql.Identifier(name)
                        )
                    )
    report = {"cases": cases}
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    logger = logging.getLogger("news_search.replay")
    logger.setLevel(logging.INFO)
    logger.info("%s", json.dumps(report))


if __name__ == "__main__":
    setup_logging(load_config(os.environ).log_level)
    asyncio.run(main())
