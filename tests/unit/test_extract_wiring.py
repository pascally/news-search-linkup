import asyncio
import hashlib
import json
import logging
import threading
from contextvars import ContextVar
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest
import trafilatura
from trafilatura.settings import Document

from news_search.model import Article, FeedItem, FetchedPage
from news_search.process.extract import ExtractionError
from news_search.wiring.ingest import build_extractor
from tests.extraction_support import NASA_TEXT, NASA_URL, PAGES, SCHNEIER_URL

SEEN = datetime(2026, 12, 5, 12, tzinfo=UTC)
ITEM = FeedItem("https://feed.example/original", "https://feed.example/rss", SEEN)


@pytest.mark.parametrize(
    ("feed_url", "seen"),
    [
        ("https://feed.example/rss", SEEN),
        ("https://other.example/atom", datetime(2026, 12, 6, 9, tzinfo=UTC)),
    ],
)
def test_wiring_adds_original_discovery_context(feed_url: str, seen: datetime) -> None:
    item = FeedItem("https://feed.example/original", feed_url, seen)

    async def scenario() -> Article:
        process = build_extractor(1, logging.getLogger("test.extract"))
        return await process(
            FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()), item
        )

    assert asyncio.run(scenario()) == Article(
        title="Liftoff of NASA\u2019s Europa Clipper!",
        text=NASA_TEXT,
        canonical_url=NASA_URL,
        content_hash=hashlib.sha256(
            json.dumps(
                ["Liftoff of NASA\u2019s Europa Clipper!", NASA_TEXT],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        feed_url=feed_url,
        first_seen_at=seen,
    )


@pytest.mark.parametrize(
    "field",
    ["title", "text", "canonical_url", "content_hash", "feed_url", "first_seen_at"],
)
def test_article_fields_cannot_change(field: str) -> None:
    async def scenario() -> Article:
        process = build_extractor(1, logging.getLogger("test.extract"))
        return await process(
            FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()), ITEM
        )

    article = asyncio.run(scenario())
    with pytest.raises(FrozenInstanceError):
        setattr(article, field, None)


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
