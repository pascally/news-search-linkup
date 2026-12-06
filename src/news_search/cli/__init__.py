import argparse
import asyncio
import json
import os
import sys
from importlib.metadata import version

from news_search.config import describe_config, load_config
from news_search.wiring.doctor import services, setup_logging


def main() -> int:
    parser = argparse.ArgumentParser(prog="news")
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser(
        "doctor", help="Report version, loaded configuration, and services"
    )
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
        if args.command == "migrate":
            from news_search.wiring.migrate import run_migrations

            run_migrations(config)
            return 0
        if args.command == "worker":
            from news_search.wiring.worker import run_worker

            asyncio.run(run_worker(config))
            return 0
        if args.command == "index":
            from news_search.wiring.rebuild import rebuild

            asyncio.run(rebuild(config))
            return 0
    except (ValueError, RuntimeError) as error:
        sys.stdout.write(json.dumps({"error": str(error)}) + "\n")
        return 1

    health = asyncio.run(services(config))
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
