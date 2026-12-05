import argparse
import json
import os
from importlib.metadata import version

from news_search.config import load_config


def main() -> int:
    parser = argparse.ArgumentParser(prog="news")
    commands = parser.add_subparsers(required=True)
    commands.add_parser(
        "doctor", help="Report version, loaded configuration, and services"
    )
    parser.parse_args()

    try:
        config = load_config(os.environ)
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
        return 1

    print(
        json.dumps(
            {
                "version": version("news-search"),
                "config": {"NEWS_LOG_LEVEL": config.log_level},
                "services": {},
            }
        )
    )
    return 0
