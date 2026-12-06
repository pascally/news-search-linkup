"""Measure real single-article inference inside the Compose worker's resource caps."""

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter

from news_search.config import load_config
from news_search.model import FeedItem, FetchedPage
from news_search.wiring.embedding import build_embedder
from news_search.wiring.ingest import build_extractor
from scripts.check_stack import docker


def counters(name: str) -> dict[str, int]:
    return {
        key: int(value)
        for key, value in (
            line.split()
            for line in Path("/sys/fs/cgroup", name).read_text().splitlines()
        )
    }


async def measure(count: int, batch_size: int) -> dict[str, object]:
    config = load_config(os.environ)
    embedder = build_embedder(
        config.model_dir,
        threads=config.embed_threads,
        concurrency=config.embed_concurrency,
    )
    extract = build_extractor(1, logging.getLogger("benchmark"))
    texts = []
    paths = await asyncio.to_thread(
        lambda: sorted(Path("tests/fixtures/pages").glob("*.html"))
    )
    for file in paths:
        article = await extract(
            FetchedPage(
                "https://fixture.test/" + file.stem,
                await asyncio.to_thread(file.read_bytes),
            ),
            FeedItem(
                "https://fixture.test/" + file.stem,
                "https://fixture.test/feed",
                datetime.now(UTC),
            ),
        )
        texts.append((article.title or "") + "\n" + article.text)
    for text in texts:
        await embedder.embed((text,))

    async def infer(batch: tuple[str, ...]) -> None:
        vectors = await embedder.embed(batch)
        if len(vectors) != len(batch) or any(len(vector) != 384 for vector in vectors):
            raise RuntimeError("Inference did not produce the expected embedding")

    runs = []
    for _ in range(3):
        before = counters("cpu.stat")
        started = perf_counter()
        for start in range(0, count, batch_size * config.embed_concurrency):
            await asyncio.gather(
                *(
                    infer(
                        tuple(
                            texts[index % len(texts)]
                            for index in range(number, min(number + batch_size, count))
                        )
                    )
                    for number in range(
                        start,
                        min(start + batch_size * config.embed_concurrency, count),
                        batch_size,
                    )
                )
            )
        elapsed = perf_counter() - started
        after = counters("cpu.stat")
        runs.append(
            {
                "articles": count,
                "seconds": elapsed,
                "articles_per_second": count / elapsed,
                "cpu_seconds": (after["usage_usec"] - before["usage_usec"]) / 1e6,
                "throttled_seconds": (
                    after["throttled_usec"] - before["throttled_usec"]
                )
                / 1e6,
                "anon_bytes": counters("memory.stat")["anon"],
            }
        )
    rates = [float(run["articles_per_second"]) for run in runs]
    return {
        "batch_size": batch_size,
        "concurrency": config.embed_concurrency,
        "threads": config.embed_threads,
        "errors": 0,
        "runs": runs,
        "median_articles_per_second": median(rates),
        "min_articles_per_second": min(rates),
        "max_articles_per_second": max(rates),
        "gate_passed": min(rates) >= 30,
        "cpu_max": await asyncio.to_thread(
            lambda: Path("/sys/fs/cgroup/cpu.max").read_text().strip()
        ),
        "memory_max": await asyncio.to_thread(
            lambda: Path("/sys/fs/cgroup/memory.max").read_text().strip()
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inside", action="store_true")
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--batch-size", type=int, default=1)
    args = parser.parse_args()
    if args.count < 1 or args.batch_size < 1:
        parser.error("count and batch size must be positive")
    if args.inside:
        sys.stdout.write(
            json.dumps(asyncio.run(measure(args.count, args.batch_size)), indent=2)
            + "\n"
        )
    else:
        result = asyncio.run(
            docker(
                "compose",
                "run",
                "--rm",
                "--no-deps",
                "-v",
                f"{Path(__file__).resolve()}:/app/scripts/bench_embeddings.py:ro",
                "--entrypoint",
                "python",
                "worker",
                "-m",
                "scripts.bench_embeddings",
                "--inside",
                "--count",
                str(args.count),
                "--batch-size",
                str(args.batch_size),
                timeout_seconds=600,
            )
        )
        sys.stdout.write(result)


if __name__ == "__main__":
    main()
