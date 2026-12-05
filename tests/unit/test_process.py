import asyncio
import hashlib
import logging
import threading
from contextvars import ContextVar
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import trafilatura
from trafilatura.settings import Document

from news_search.model import Article, FeedItem, FetchedPage
from news_search.process.canonical_url import canonical_url
from news_search.process.dedup import content_hash
from news_search.process.extract import ExtractionError, extract
from news_search.wiring.ingest import build_extractor

PAGES = Path(__file__).parents[1] / "fixtures/pages"
SEEN = datetime(2026, 12, 5, 12, tzinfo=UTC)
ITEM = FeedItem("https://feed.example/original", "https://feed.example/rss", SEEN)
NASA_URL = "https://science.nasa.gov/blogs/europa-clipper/2024/10/14/liftoff-of-nasas-europa-clipper-2/"
SCHNEIER_URL = "https://www.schneier.com/blog/archives/2026/12/a-three-point-plan-for-ai-regulation.html"


def test_real_nasa_page_has_expected_text_metadata_and_discovery_context() -> None:
    page = FetchedPage(NASA_URL + "?from=feed", (PAGES / "nasa.html").read_bytes())
    article = extract(page, ITEM)
    expected = (
        "Liftoff of NASA\u2019s Europa Clipper!\n"
        "We have liftoff! NASA\u2019s Europa Clipper spacecraft, launched from Launch "
        "Complex 39A at Kennedy Space Center in Florida at 12:06 p.m. EDT.\n"
        "The Falcon Heavy\u2019s 27 Merlin engines are generating more than 5 million "
        "pounds of thrust, quickly pushing the vehicle through the atmosphere and "
        "away from the Florida spaceport. The Falcon Heavy first stage consists "
        "of three Falcon 9 boosters strapped together — two sides and a central "
        "booster. An upper second stage atop the central booster carries the "
        "Europa Clipper spacecraft.\n"
        "Coming up next, the launch vehicle will reach Max Q, or moment of peak "
        "mechanical stress on rocket, followed by side booster separation, then "
        "booster engine cutoff about two minutes later."
    )
    assert article.text == expected
    assert article.title == "Liftoff of NASA\u2019s Europa Clipper!"
    assert article.canonical_url == NASA_URL
    assert article.content_hash == hashlib.sha256(expected.encode()).hexdigest()
    assert article.feed_url == ITEM.feed_url
    assert article.first_seen_at == SEEN
    assert extract(page, ITEM) == article


@pytest.mark.parametrize(
    "field",
    ["title", "text", "canonical_url", "content_hash", "feed_url", "first_seen_at"],
)
def test_article_fields_cannot_change(field: str) -> None:
    article = extract(FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()), ITEM)
    with pytest.raises(FrozenInstanceError):
        setattr(article, field, None)


def test_real_security_page_excludes_comments_navigation_and_footer() -> None:
    article = extract(
        FetchedPage(SCHNEIER_URL, (PAGES / "schneier.html").read_bytes()), ITEM
    )
    assert article.title == "A Three-Point Plan for AI Regulation"
    assert article.canonical_url == SCHNEIER_URL
    assert "a regulatory framework for governing the use of AI" in article.text
    assert "The party needs to go into 2028 with a positive vision" in article.text
    assert "Now, to find something similar for Europe!" not in article.text
    assert "Subscribe" not in article.text
    assert "Tags:" not in article.text


def test_replaying_saved_pages_with_new_processor_keeps_articles_and_keys() -> None:
    async def replay() -> tuple[Article, ...]:
        process = build_extractor(2, logging.getLogger("test.extract"))
        return tuple(
            await asyncio.gather(
                process(
                    FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()), ITEM
                ),
                process(
                    FetchedPage(SCHNEIER_URL, (PAGES / "schneier.html").read_bytes()),
                    ITEM,
                ),
            )
        )

    first = asyncio.run(replay())
    second = asyncio.run(replay())
    assert len(first) == len(second) == 2
    assert first == second
    assert (
        len({(article.canonical_url, article.content_hash) for article in first}) == 2
    )


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        "",
        "ftp://bad.example/x",
        "https://[bad",
        "https://bad.example:bad/x",
        "https://bad.example/a b",
        "https://bad.example/a\nb",
    ],
)
def test_missing_or_invalid_metadata_url_uses_final_response(
    metadata: str | None,
) -> None:
    assert (
        canonical_url(metadata, "https://news.example/redirected?x=1#part")
        == "https://news.example/redirected?x=1"
    )


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ("../story?edition=2#part", "https://news.example/story?edition=2"),
        ("//other.example/story?q=2#part", "https://other.example/story?q=2"),
        (
            "https://other.example/story?b=2&a=1#part",
            "https://other.example/story?b=2&a=1",
        ),
    ],
)
def test_metadata_url_resolves_against_final_url_and_keeps_query(
    metadata: str, expected: str
) -> None:
    assert canonical_url(metadata, "https://news.example/redirected/page") == expected


@pytest.mark.parametrize(
    "body", [b"", b"<html><title>Error</title><body></body></html>"]
)
def test_missing_article_text_fails(body: bytes) -> None:
    with pytest.raises(ExtractionError, match="text"):
        extract(FetchedPage("https://news.example/error", body), ITEM)


def test_hash_normalizes_line_endings_and_surrounding_whitespace_only() -> None:
    expected = hashlib.sha256(b"one\ntwo\nthree").hexdigest()
    assert content_hash(" \rone\r\ntwo\rthree\n ") == expected
    assert content_hash("one\ntwo\nthree") == expected
    assert content_hash("one\ntwo\nchanged") != expected
    assert content_hash("one  two") != content_hash("one two")


def test_extraction_uses_library_metadata_and_text_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = Document(
        title="Metadata title", url="../canonical?q=1#section", text="first\r\nsecond"
    )

    def parse(*args: object, **kwargs: object) -> Document:
        return document

    monkeypatch.setattr(trafilatura, "bare_extraction", parse)
    page = FetchedPage(
        "https://news.example/final/page", b"<title>Different title</title>"
    )
    first = extract(page, ITEM)
    assert first.title == "Metadata title"
    assert first.canonical_url == "https://news.example/canonical?q=1"
    document.text = "first\nsecond"
    assert (
        extract(page, replace(ITEM, url="https://feed.example/other")).content_hash
        == first.content_hash
    )
    document.text = "changed"
    assert extract(page, ITEM).content_hash != first.content_hash
    document.title = None
    document.url = "ftp://invalid.example/story"
    untitled = extract(page, ITEM)
    assert untitled.title is None
    assert untitled.canonical_url == page.url
    document.text = " \n "
    with pytest.raises(ExtractionError, match="text"):
        extract(page, ITEM)


def test_bounded_extraction_keeps_event_loop_and_context_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    context: ContextVar[str] = ContextVar("extraction_context")

    def parse(*args: object, **kwargs: object) -> Document:
        assert context.get() == "trace-context"
        entered.set()
        if not release.wait(1):
            raise RuntimeError("Extraction blocked the event loop")
        return Document(text="article", title="Title")

    monkeypatch.setattr(trafilatura, "bare_extraction", parse)

    async def scenario() -> None:
        context.set("trace-context")
        process = build_extractor(1, logging.getLogger("test.extract"))
        task = asyncio.create_task(process(FetchedPage(NASA_URL, b"page"), ITEM))
        try:
            assert await asyncio.to_thread(entered.wait, 0.5)
            assert not task.done()
            await asyncio.sleep(0)
        finally:
            release.set()
        assert (await task).text == "article"

    asyncio.run(scenario())


@pytest.mark.parametrize("concurrency", [1, 2])
def test_extraction_respects_the_shared_concurrency_setting(
    monkeypatch: pytest.MonkeyPatch, concurrency: int
) -> None:
    entered = threading.Event()
    excess = threading.Event()
    release = threading.Event()
    mutex = threading.Lock()
    active = 0
    maximum = 0

    def parse(*args: object, **kwargs: object) -> Document:
        nonlocal active, maximum
        with mutex:
            active += 1
            maximum = max(maximum, active)
            if active == concurrency:
                entered.set()
            if active > concurrency:
                excess.set()
        try:
            if not release.wait(1):
                raise RuntimeError("Test did not release extraction")
            return Document(text="article")
        finally:
            with mutex:
                active -= 1

    monkeypatch.setattr(trafilatura, "bare_extraction", parse)

    async def scenario() -> None:
        process = build_extractor(concurrency, logging.getLogger("test.extract"))
        tasks = [
            asyncio.create_task(process(FetchedPage(NASA_URL, b"page"), ITEM))
            for _ in range(concurrency + 2)
        ]
        try:
            assert await asyncio.to_thread(entered.wait, 0.5)
            assert not await asyncio.to_thread(excess.wait, 0.05)
        finally:
            release.set()
        assert all(
            article.text == "article" for article in await asyncio.gather(*tasks)
        )
        assert maximum == concurrency
        assert active == 0

    asyncio.run(scenario())


def test_failed_extraction_warns_with_source_and_releases_capacity(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        process = build_extractor(1, logging.getLogger("test.extract"))
        with pytest.raises(ExtractionError):
            await process(FetchedPage("https://news.example/empty", b""), ITEM)
        article = await process(
            FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()), ITEM
        )
        assert article.canonical_url == NASA_URL

    asyncio.run(scenario())
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "test.extract"
    ]
    assert len(messages) == 1
    assert "https://news.example/empty" in messages[0]
    assert "text" in messages[0]


def test_repeated_cancellation_keeps_extraction_slot_until_thread_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = threading.Event()
    second = threading.Event()
    release = threading.Event()

    def parse(content: bytes, **kwargs: object) -> Document:
        if content == b"held":
            first.set()
            if not release.wait(1):
                raise RuntimeError("Test did not release extraction")
        else:
            second.set()
        return Document(text="article")

    monkeypatch.setattr(trafilatura, "bare_extraction", parse)

    async def scenario() -> None:
        process = build_extractor(1, logging.getLogger("test.extract"))
        held = asyncio.create_task(process(FetchedPage(NASA_URL, b"held"), ITEM))
        try:
            assert await asyncio.to_thread(first.wait, 0.5)
            held.cancel()
            await asyncio.sleep(0)
            held.cancel()
            following = asyncio.create_task(
                process(FetchedPage(NASA_URL, b"next"), ITEM)
            )
            assert not await asyncio.to_thread(second.wait, 0.05)
            assert not held.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await held
        assert (await following).text == "article"

    asyncio.run(scenario())
