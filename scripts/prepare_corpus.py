"""Build the frozen benchmark corpus from a local cache or pinned HTTP ranges."""

import argparse
import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict, cast

import httpx

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "eval/newswire.json"
EVAL_ARTICLES = ROOT / "eval/articles.json"
# The per-site lock allows one job at a time per host, so the replay uses separate hosts.
FAKE_SITE_COUNT = 8
RECORD_END = b"\n    },\n"
XML_CONTROLS = re.compile(r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]")


class SourceRange(TypedDict):
    file: str
    start: int
    end: int
    count: int
    sha256: str


class CorpusPlan(TypedDict):
    source: str
    revision: str
    license: str
    bulk_count: int
    steady_count: int
    ranges: list[SourceRange]
    eval_sha256: str
    bulk_urls_sha256: str
    steady_urls_sha256: str


class ArticleText(TypedDict):
    url: str
    title: str
    text: str


def read_cache(cache: Path, source: SourceRange) -> bytes:
    name = source["file"]
    for path in sorted(cache.glob(f"{name}.*.raw")):
        start, end = map(
            int, path.name.removeprefix(f"{name}.").removesuffix(".raw").split("-")
        )
        if start <= source["start"] and end >= source["end"]:
            with path.open("rb") as stream:
                stream.seek(source["start"] - start)
                return stream.read(source["end"] - source["start"])
    raise ValueError(
        f"No cached range covers {name} from byte {source['start']} up to {source['end']}"
    )


def download_range(
    client: httpx.Client, origin: str, revision: str, source: SourceRange
) -> bytes:
    span = f"{source['start']}-{source['end'] - 1}"
    url = f"{origin}/resolve/{revision}/{source['file']}"
    with client.stream(
        "GET", url, headers={"Range": f"bytes={span}", "Accept-Encoding": "identity"}
    ) as response:
        response.raise_for_status()
        if response.status_code != 206 or not response.headers.get(
            "Content-Range", ""
        ).startswith(f"bytes {span}/"):
            raise ValueError(
                f"Hugging Face did not return the requested range for {source['file']}"
            )
        return response.read()


def newswire_articles(
    ranges: list[SourceRange], read: Callable[[SourceRange], bytes]
) -> Iterator[tuple[str | None, str, str]]:
    for source in ranges:
        chunk = read(source)
        if sha256(chunk).hexdigest() != source["sha256"]:
            raise ValueError(f"Source checksum mismatch for {source['file']}")
        if not chunk.endswith(RECORD_END):
            raise ValueError(f"Source range ends inside a record in {source['file']}")
        count = 0
        # The pinned annual files indent article objects less than nested metadata.
        for record in chunk.removesuffix(RECORD_END).split(RECORD_END):
            article = cast(dict[str, str], json.loads(record + b"}"))
            cleaned = article.get("cleaned_article")
            text = article["article"] if cleaned is None or cleaned == "" else cleaned
            words = text.split()
            if len(words) >= 50:
                count += 1
                title = XML_CONTROLS.sub("", " ".join(words[:12]))
                yield None, title, XML_CONTROLS.sub("", " ".join(words))
        if count != source["count"]:
            raise ValueError(f"Unexpected article count for {source['file']}: {count}")


def bundle_rows(
    plan: CorpusPlan, eval_bytes: bytes, read: Callable[[SourceRange], bytes]
) -> Iterator[tuple[int, int, str, str, str, str]]:
    if sha256(eval_bytes).hexdigest() != plan["eval_sha256"]:
        raise ValueError("Eval article checksum mismatch")
    saved = cast(list[ArticleText], json.loads(eval_bytes))

    def articles() -> Iterator[tuple[str | None, str, str]]:
        for article in saved:
            yield article["url"], article["title"], article["text"]
        yield from newswire_articles(plan["ranges"], read)

    for id_, (canonical, title, body) in enumerate(articles(), start=1):
        lane = (id_ - 1) % FAKE_SITE_COUNT
        url = f"http://corpus-{lane}:8080/articles/{id_}"
        yield id_, lane, url, url if canonical is None else canonical, title, body


def write_urls(
    connection: sqlite3.Connection, directory: Path, plan: CorpusPlan
) -> None:
    bulk = plan["bulk_count"]
    for name, start, end, expected in (
        ("bulk", 1, bulk, plan["bulk_urls_sha256"]),
        ("steady", bulk + 1, bulk + plan["steady_count"], plan["steady_urls_sha256"]),
    ):
        urls = connection.execute(
            "SELECT canonical_url FROM articles WHERE id BETWEEN ? AND ? ORDER BY id",
            (start, end),
        )
        data = "".join(f"{url}\n" for (url,) in urls).encode()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Expected {name} URL checksum mismatch")
        (directory / f"{name}-urls.txt").write_bytes(data)


def prepare(
    output: Path,
    plan: CorpusPlan,
    eval_articles: Path,
    read: Callable[[SourceRange], bytes],
) -> None:
    if output.exists():
        raise ValueError(f"Output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir()
        with (
            closing(sqlite3.connect(bundle / "articles.sqlite")) as connection,
            connection,
        ):
            connection.execute("""
                CREATE TABLE articles (
                    id INTEGER PRIMARY KEY, lane INTEGER NOT NULL,
                    fetch_url TEXT NOT NULL, canonical_url TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL, body TEXT NOT NULL
                )
            """)
            connection.executemany(
                "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?)",
                bundle_rows(plan, eval_articles.read_bytes(), read),
            )
            connection.execute("CREATE INDEX feed_order ON articles (lane, id)")
            (count,) = connection.execute("SELECT count(*) FROM articles").fetchone()
            if count != plan["bulk_count"] + plan["steady_count"]:
                raise ValueError(f"Unexpected bundle size: {count} articles")
            write_urls(connection, bundle, plan)
        (bundle / "manifest.json").write_text(
            json.dumps(plan, indent=2) + "\n", encoding="utf-8"
        )
        bundle.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="New directory for the prepared bundle"
    )
    parser.add_argument("--cache", type=Path, help="Use local .raw byte ranges only")
    args = parser.parse_args()
    plan = cast(CorpusPlan, json.loads(PLAN.read_bytes()))
    try:
        if args.cache is not None:
            prepare(args.output, plan, EVAL_ARTICLES, partial(read_cache, args.cache))
        else:
            with httpx.Client(follow_redirects=True, timeout=60) as client:
                prepare(
                    args.output,
                    plan,
                    EVAL_ARTICLES,
                    partial(download_range, client, plan["source"], plan["revision"]),
                )
    except (OSError, ValueError, sqlite3.Error, httpx.HTTPError) as error:
        parser.exit(1, f"{error}\n")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger(__name__).info(
        "Prepared %s at %s", plan["bulk_count"] + plan["steady_count"], args.output
    )


if __name__ == "__main__":
    main()
