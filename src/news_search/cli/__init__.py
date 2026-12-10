import argparse
import asyncio
import json
import logging
import os
import sys
from importlib.metadata import version
from pathlib import Path

from news_search.config import Config, describe_config, load_config
from news_search.model import InvalidQuery
from news_search.wiring.doctor import services, setup_logging


def main() -> int:
    parser = argparse.ArgumentParser(prog="news")
    commands = parser.add_subparsers(required=True, dest="command")
    doctor = commands.add_parser(
        "doctor", help="Report version, loaded configuration, and services"
    )
    doctor.add_argument(
        "--search", action="store_true", help="Check the search database and model"
    )
    search = commands.add_parser("search", help="Find ranked articles")
    search.add_argument("query")
    serve = commands.add_parser("serve", help="Run the search API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser(
        "eval", help="Check known article searches against the baseline"
    )
    bench = commands.add_parser(
        "bench", help="Measure the local stack with the frozen corpus"
    )
    bench.add_argument("--corpus", type=Path, default=Path("build/newswire-corpus"))
    bench.add_argument("--output", type=Path, required=True)
    commands.add_parser("migrate", help="Apply application and queue migrations")
    commands.add_parser("worker", help="Poll feeds and ingest articles")
    indexing = commands.add_parser("index", help="Maintain the article index")
    indexing.add_subparsers(required=True, dest="index_command").add_parser(
        "rebuild",
        help="Clear embeddings and queue every article; stop the worker first",
    )
    args = parser.parse_args()

    try:
        config = load_config(os.environ)
        setup_logging(config.log_level)
        if args.command == "search":
            return asyncio.run(_search(config, args.query))
        if args.command == "eval":
            return _eval(config)
        if args.command == "bench":
            from news_search.wiring.benchmark import run_benchmark

            return run_benchmark(args.corpus, args.output)
        if args.command == "serve":
            from news_search.api.app import serve as serve_api

            serve_api(config, args.host, args.port)
            return 0
        if args.command == "migrate":
            from news_search.wiring.migrate import run_migrations

            run_migrations(config)
            return 0
        if args.command == "worker":
            from news_search.wiring.worker import run_worker

            asyncio.run(run_worker(config))
            return 0
        if args.command == "index":
            from news_search.wiring.rebuild import prepare_embedding_rebuild

            asyncio.run(prepare_embedding_rebuild(config))
            return 0
    except (ValueError, RuntimeError) as error:
        sys.stdout.write(json.dumps({"error": str(error)}) + "\n")
        return 1

    health = asyncio.run(services(config, search=args.search))
    sys.stdout.write(
        json.dumps(
            {
                "version": version("news-search"),
                "config": describe_config(config),
                "services": health,
            }
        )
        + "\n"
    )
    return 0 if all(service["ok"] is True for service in health.values()) else 1


async def _search(config: Config, raw: str) -> int:
    from news_search.wiring.search import open_search, parse_search_query, result_fields

    try:
        query = parse_search_query(raw)
    except InvalidQuery as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    try:
        async with open_search(config, service_name="news-cli") as search:
            hits = await search(query)
    except Exception:
        sys.stderr.write("Search failed. Run news doctor --search.\n")
        return 1
    sys.stdout.write(json.dumps(result_fields(hits)) + "\n")
    return 0


def _eval(config: Config) -> int:
    from news_search.wiring.evaluation import evaluate

    try:
        report = asyncio.run(evaluate(config, Path("eval")))
    except Exception:
        logging.getLogger(__name__).exception("Evaluation failed")
        return 1
    sys.stdout.write(json.dumps(report) + "\n")
    return 0 if report["passed"] else 1
