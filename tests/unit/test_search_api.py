import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from news_search.api.app import create_app
from news_search.cli import main
from news_search.model import Hit, Query
from news_search.rank.fusion import fuse
from news_search.wiring.search import SearchCall


def test_fusion_rewards_overlap_and_orders_equal_scores_by_id() -> None:
    assert fuse((2, 1, 5), (1, 2, 6), limit=10, rank_constant=60) == (1, 2, 5, 6)
    assert fuse((), (6, 5), limit=1, rank_constant=60) == (6,)
    assert fuse((), (), limit=10, rank_constant=60) == ()


def test_article_outside_both_top_tens_can_win() -> None:
    assert fuse(
        (*range(1, 11), 99), (*range(11, 21), 99), limit=1, rank_constant=60
    ) == (99,)


def test_equal_reciprocal_scores_break_ties_by_id() -> None:
    words = list(range(100, 150))
    vectors = list(range(200, 250))
    words[5], vectors[38] = 2, 2
    words[11], vectors[27] = 1, 1
    assert fuse(tuple(words), tuple(vectors), limit=2, rank_constant=60) == (1, 2)


def test_overload_replies_before_held_search_finishes_and_releases_capacity() -> None:
    async def scenario() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def search(q: str | Query | None) -> tuple[Hit, ...]:
            if q == "held":
                entered.set()
                await release.wait()
            if q == "broken":
                raise RuntimeError("internal detail")
            return (
                Hit(None, "https://example.test/a", datetime(2026, 12, 6, tzinfo=UTC)),
            )

        @asynccontextmanager
        async def open_search() -> AsyncIterator[SearchCall]:
            yield search

        app = create_app(open_search, concurrency=1)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            held = asyncio.create_task(client.get("/search", params={"q": "held"}))
            try:
                async with asyncio.timeout(2):
                    await entered.wait()
                    assert (
                        await client.get("/search", params={"q": "other"})
                    ).status_code == 503
                assert not held.done()
            finally:
                held.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await held
            failure = await client.get("/search", params={"q": "broken"})
            assert failure.status_code == 500
            assert "internal detail" not in failure.text
            response = await client.get("/search", params={"q": "other"})
            assert response.status_code == 200
            assert response.json() == [
                {
                    "title": None,
                    "url": "https://example.test/a",
                    "first_seen_at": "2026-12-06T00:00:00+00:00",
                }
            ]

    asyncio.run(scenario())


def test_cli_rejects_invalid_query_with_unavailable_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["news", "search", " "])
    monkeypatch.setenv(
        "NEWS_SEARCH_DATABASE_URL", "postgresql://news:news@127.0.0.1:1/wrong"
    )
    assert main() == 2
    assert "1 to 500 characters" in capsys.readouterr().err
