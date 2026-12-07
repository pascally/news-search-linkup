import csv
import json
from pathlib import Path
from typing import TypedDict

from news_search.config import Config
from news_search.wiring.search import open_search


class Evaluation(TypedDict):
    matched: int
    total: int
    missed: list[str]
    passed: bool


def load_evaluation_queries(directory: Path) -> list[tuple[str, str]]:
    with (directory / "queries.csv").open(encoding="utf-8", newline="") as stream:
        return [(row["query"], row["url"]) for row in csv.DictReader(stream)]


async def evaluate(config: Config, directory: Path) -> Evaluation:
    queries = load_evaluation_queries(directory)
    baseline = json.loads((directory / "baseline.json").read_text(encoding="utf-8"))
    minimum = baseline["matched"]
    if (
        len(queries) != baseline["total"]
        or type(minimum) is not int
        or not 1 <= minimum <= len(queries)
    ):
        raise ValueError("Evaluation baseline does not match the query set.")
    missed = []
    async with open_search(config, service_name="news-cli") as search:
        for query, url in queries:
            hits = await search(query)
            if not any(hit.url == url for hit in hits):
                missed.append(url)
    matched = len(queries) - len(missed)
    return Evaluation(
        matched=matched, total=len(queries), missed=missed, passed=matched >= minimum
    )
