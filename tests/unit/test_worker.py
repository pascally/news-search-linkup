import asyncio
import logging
from datetime import UTC, datetime

import httpx
import pytest

from news_search.collect.contract import FetchError
from news_search.collect.http_fetcher import HttpFetcher
from news_search.model import FetchLimits
from tests.fetch_support import Clock


def test_feed_requests_share_policy_and_use_conditional_headers() -> None:
    async def run() -> None:
        calls: list[httpx.Request] = []
        clock = Clock()

        def respond(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            if request.headers.get("If-None-Match") == "v1":
                return httpx.Response(304, headers={"ETag": "v1"})
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/rss+xml",
                    "ETag": "v1",
                    "Last-Modified": "yesterday",
                },
                content=b"<rss/>",
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            fetcher = HttpFetcher(
                client=client,
                limits=FetchLimits(),
                monotonic=clock.now,
                utcnow=clock.utcnow,
                sleep=clock.sleep,
                logger=logging.getLogger("test"),
                user_agent="test",
            )
            response = await fetcher.fetch_feed("https://example.test/feed", None, None)
            assert (
                response.status,
                response.content,
                response.etag,
                response.last_modified,
            ) == (200, b"<rss/>", "v1", "yesterday")
            response = await fetcher.fetch_feed(
                "https://example.test/feed", "v1", "yesterday"
            )
            assert response.status == 304 and response.content == b""
            assert calls[-1].headers["If-Modified-Since"] == "yesterday"
            assert len([r for r in calls if r.url.path == "/robots.txt"]) == 1
            assert clock.now() >= 2

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["size", "timeout", "robots"])
def test_feed_downloads_have_the_existing_safety_limits(kind: str) -> None:
    async def run() -> None:
        async def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(
                    200,
                    text="User-agent: *\nDisallow: /feed\n"
                    if kind == "robots"
                    else "User-agent: *\nAllow: /\n",
                )
            if kind == "timeout":
                await asyncio.sleep(1)
            return httpx.Response(
                200, headers={"Content-Type": "application/rss+xml"}, content=b"x" * 100
            )

        clock = Clock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            fetcher = HttpFetcher(
                client=client,
                limits=FetchLimits(max_bytes=50, timeout_seconds=0.01),
                monotonic=clock.now,
                utcnow=lambda: datetime.now(UTC),
                sleep=clock.sleep,
                logger=logging.getLogger("test"),
                user_agent="test",
            )
            with pytest.raises(
                FetchError,
                match={"size": "size limit", "timeout": "deadline", "robots": "deny"}[
                    kind
                ],
            ):
                await fetcher.fetch_feed("https://example.test/feed", None, None)

    asyncio.run(run())


@pytest.mark.parametrize("destination", ["example.test", "other.test"])
def test_feed_redirects_keep_validators_only_for_the_original_origin(
    destination: str,
) -> None:
    async def run() -> None:
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            if request.url.path == "/feed":
                return httpx.Response(
                    302, headers={"Location": f"https://{destination}/news"}
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "application/atom+xml"},
                content=b"<feed/>",
            )

        clock = Clock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            fetcher = HttpFetcher(
                client=client,
                limits=FetchLimits(),
                monotonic=clock.now,
                utcnow=clock.utcnow,
                sleep=clock.sleep,
                logger=logging.getLogger("test"),
                user_agent="test",
            )
            response = await fetcher.fetch_feed(
                "https://example.test/feed", "v1", "yesterday"
            )
        assert response.content == b"<feed/>"
        initial = next(request for request in requests if request.url.path == "/feed")
        final = next(request for request in requests if request.url.path == "/news")
        assert initial.headers["If-None-Match"] == "v1"
        if destination == "example.test":
            assert final.headers["If-None-Match"] == "v1"
            assert final.headers["If-Modified-Since"] == "yesterday"
        else:
            assert "If-None-Match" not in final.headers
            assert "If-Modified-Since" not in final.headers

    asyncio.run(run())
