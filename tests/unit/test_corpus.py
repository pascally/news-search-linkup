import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from threading import Thread
from time import time

import httpx
import pytest

from news_search.collect.rss import RssFeedParser
from news_search.model import FetchedPage
from news_search.process.extract import extract
from scripts.prepare_corpus import CorpusPlan, download_range, prepare, read_cache
from scripts.serve_corpus import CorpusServer


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[CorpusPlan, Path, bytes, int]:
    text = " ".join(["A witness described the harbour after the storm."] * 9)
    records = [
        {"article": text, "cleaned_article": "& A ship returned to port. " + text},
        {"article": "An incomplete note."},
        {"article": text, "cleaned_article": ""},
    ]
    source = (json.dumps(records, indent=4)[2:-2] + ",\n").encode()
    prefix = b"partial first record\n"
    offset = 123 + len(prefix)
    content = prefix + source + b"partial final record"
    path = tmp_path / f"1878_data_clean.json.123-{123 + len(content)}.raw"
    path.write_bytes(content)
    eval_articles = tmp_path / "eval.json"
    eval_articles.write_text(
        json.dumps(
            [{"url": "https://example.test/known", "title": "Known news", "text": text}]
        ),
        encoding="utf-8",
    )
    plan: CorpusPlan = {
        "source": "https://huggingface.co/datasets/example/newswire",
        "revision": "a" * 40,
        "license": "CC-BY-4.0",
        "bulk_count": 2,
        "steady_count": 1,
        "eval_sha256": sha256(eval_articles.read_bytes()).hexdigest(),
        "ranges": [
            {
                "file": "1878_data_clean.json",
                "start": offset,
                "end": offset + len(source),
                "count": 2,
                "sha256": sha256(source).hexdigest(),
            }
        ],
        "bulk_urls_sha256": sha256(
            b"https://example.test/known\nhttp://corpus-1:8080/articles/2\n"
        ).hexdigest(),
        "steady_urls_sha256": sha256(b"http://corpus-2:8080/articles/3\n").hexdigest(),
    }
    return plan, eval_articles, source, offset


@contextmanager
def serve(bundle: Path, steady_start: Path | None = None) -> Iterator[httpx.Client]:
    with CorpusServer(("127.0.0.1", 0), bundle, steady_start) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
            ) as client:
                yield client
        finally:
            server.shutdown()
            thread.join()


def test_frozen_sources_serve_the_same_articles(
    corpus: tuple[CorpusPlan, Path, bytes, int], tmp_path: Path
) -> None:
    plan, eval_articles, source, start = corpus
    local_bundle = tmp_path / "local"
    prepare(local_bundle, plan, eval_articles, partial(read_cache, tmp_path))

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            f"{plan['source']}/resolve/{plan['revision']}/1878_data_clean.json"
        )
        end = start + len(source) - 1
        assert request.headers["Range"] == f"bytes={start}-{end}"
        return httpx.Response(
            206, headers={"Content-Range": f"bytes {start}-{end}/99999"}, content=source
        )

    remote_bundle = tmp_path / "remote"
    with httpx.Client(transport=httpx.MockTransport(respond)) as remote:
        prepare(
            remote_bundle,
            plan,
            eval_articles,
            partial(download_range, remote, plan["source"], plan["revision"]),
        )

    expected_bulk = ["https://example.test/known", "http://corpus-1:8080/articles/2"]
    expected_steady = ["http://corpus-2:8080/articles/3"]
    feeds = RssFeedParser(logging.getLogger(__name__))
    for bundle in (local_bundle, remote_bundle):
        assert (bundle / "bulk-urls.txt").read_text().splitlines() == expected_bulk
        assert (bundle / "steady-urls.txt").read_text().splitlines() == expected_steady
        with serve(bundle) as client:
            assert "Allow: /" in client.get("/robots.txt").text
            for lane, canonical in enumerate(expected_bulk):
                response = client.get(f"/feeds/{lane}.xml")
                response.raise_for_status()
                (item,) = feeds.parse(
                    response.content,
                    feed_url=f"http://corpus-{lane}:8080/feeds/{lane}.xml",
                    first_seen_at=datetime.now(UTC),
                )
                assert (
                    item.discovered_url
                    == f"http://corpus-{lane}:8080/articles/{lane + 1}"
                )
                page = client.get(f"/articles/{lane + 1}")
                page.raise_for_status()
                article = extract(FetchedPage(item.discovered_url, page.content))
                assert article.canonical_url == canonical
                assert "the harbour after the storm" in article.text
            assert "<item>" not in client.get("/feeds/2.xml").text
            assert client.get("/articles/3").status_code == 200
            assert client.get("/articles/4").status_code == 404


def test_changed_source_leaves_no_bundle(
    corpus: tuple[CorpusPlan, Path, bytes, int], tmp_path: Path
) -> None:
    plan, eval_articles, source, _ = corpus
    changed = source.replace(b"storm", b"flood")
    output = tmp_path / "failed"
    with pytest.raises(ValueError, match="checksum"):
        prepare(output, plan, eval_articles, lambda _: changed)
    assert not output.exists()


def test_steady_feed_publishes_reserved_articles_and_updates_its_etag(
    corpus: tuple[CorpusPlan, Path, bytes, int], tmp_path: Path
) -> None:
    plan, eval_articles, _, _ = corpus
    bundle = tmp_path / "bundle"
    prepare(bundle, plan, eval_articles, partial(read_cache, tmp_path))
    start = tmp_path / "start"
    with serve(bundle, start) as client:
        empty = client.get("/steady.xml")
        assert "<item>" not in empty.text
        assert (
            client.get(
                "/steady.xml", headers={"If-None-Match": empty.headers["etag"]}
            ).status_code
            == 304
        )
        start.write_text(str(time() - 1))
        released = client.get(
            "/steady.xml", headers={"If-None-Match": empty.headers["etag"]}
        )
        assert released.status_code == 200
        assert "http://corpus-2:8080/articles/3" in released.text
        assert (
            client.get(
                "/steady.xml", headers={"If-None-Match": released.headers["etag"]}
            ).status_code
            == 304
        )


def test_ignored_http_range_leaves_no_bundle(
    corpus: tuple[CorpusPlan, Path, bytes, int], tmp_path: Path
) -> None:
    plan, eval_articles, source, _ = corpus
    output = tmp_path / "ignored-range"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=source))
    with (
        httpx.Client(transport=transport) as remote,
        pytest.raises(ValueError, match="did not return the requested range"),
    ):
        prepare(
            output,
            plan,
            eval_articles,
            partial(download_range, remote, plan["source"], plan["revision"]),
        )
    assert not output.exists()
