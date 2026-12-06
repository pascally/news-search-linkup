import argparse
import asyncio
import json
import logging
import os
from importlib.metadata import version

from news_search.config import describe_config, load_config


def main() -> int:
    parser = argparse.ArgumentParser(prog="news")
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser(
        "doctor", help="Report version, loaded configuration, and services"
    )
    commands.add_parser("migrate", help="Apply application and queue migrations")
    commands.add_parser("worker", help="Poll feeds and ingest articles")
    args = parser.parse_args()

    try:
        config = load_config(os.environ)
        logging.basicConfig(level=config.log_level)
        if args.command == "migrate":
            from news_search.wiring.migrate import run_migrations

            run_migrations(config)
            return 0
        if args.command == "worker":
            from news_search.wiring.worker import run_worker

            asyncio.run(run_worker(config))
            return 0
    except (ValueError, RuntimeError) as error:
        print(json.dumps({"error": str(error)}))
        return 1

    print(
        json.dumps(
            {
                "version": version("news-search"),
                "config": describe_config(config),
                "services": {},
            }
        )
    )
    return 0
