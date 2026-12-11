import asyncio
import gzip
from collections.abc import AsyncIterator
from dataclasses import FrozenInstanceError, replace

import httpx
import pytest

from news_search.collect.contract import FetchError
from news_search.model import FetchedPage, FetchLimits, FetchResponse
from tests.fetch_support import PAGE, fetching, success


def test_fetch_returns_only_the_page_bytes_and_final_url() -> None:
    async def scenario() -> None:
        async with fetching() as (fetcher, _, calls):
            page = await fetcher.fetch_page("https://example.test/article#section")
        assert page == FetchedPage("https://example.test/article", PAGE)
        assert [url for url, _ in calls] == [
            "https://example.test/robots.txt",
            "https://example.test/article",
        ]
        with pytest.raises(FrozenInstanceError):
            page.__setattr__("final_url", "https://example.test/other")

    asyncio.run(scenario())


def test_feed_fetch_preserves_conditional_response_metadata() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed":
            assert request.headers["If-None-Match"] == "v1"
            assert request.headers["If-Modified-Since"] == "yesterday"
            return httpx.Response(304, headers={"ETag": "v2"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, _):
            response = await fetcher.fetch_feed(
                "https://example.test/feed", "v1", "yesterday"
            )
        assert response == FetchResponse(
            "https://example.test/feed", b"", 304, "v2", None
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_returns_the_final_page(status: int) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(status, headers={"Location": "/end"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, _):
            page = await fetcher.fetch_page("https://example.test/start")
        assert page == FetchedPage("https://example.test/end", PAGE)

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [404, 429, 500, 503])
def test_http_errors_are_reported_without_retry(status: int) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(status)
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            with pytest.raises(FetchError) as error:
                await fetcher.fetch_page("https://example.test/article")
        assert error.value.url == "https://example.test/article"
        assert error.value.status_code == status
        assert sum(url.endswith("/article") for url, _ in calls) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png", ""])
def test_non_html_responses_are_rejected(content_type: str) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(
                200, headers={"Content-Type": content_type}, content=PAGE
            )
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, _):
            with pytest.raises(FetchError, match="content type"):
                await fetcher.fetch_page("https://example.test/article")

    asyncio.run(scenario())


def test_size_limit_counts_decoded_bytes() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
                content=gzip.compress(b"x" * 500),
            )
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler, limits=replace(FetchLimits(), max_bytes=100)) as (
            fetcher,
            _,
            _,
        ):
            with pytest.raises(FetchError, match="size"):
                await fetcher.fetch_page("https://example.test/article")

    asyncio.run(scenario())


def test_redirect_limit_is_enforced() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/robots.txt":
            return httpx.Response(302, headers={"Location": "/again"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(
            handler, limits=replace(FetchLimits(), max_redirects=1)
        ) as (
            fetcher,
            _,
            calls,
        ):
            with pytest.raises(FetchError, match="redirect"):
                await fetcher.fetch_page("https://example.test/start")
        assert len(calls) == 3

    asyncio.run(scenario())


class Trickle(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.closed = False
        self.chunks = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.chunks += 1
        yield b"x"
        for _ in range(100):
            await asyncio.sleep(0.005)
            self.chunks += 1
            yield b"x"

    async def aclose(self) -> None:
        self.closed = True


def test_total_deadline_expires_while_chunks_keep_arriving() -> None:
    stream = Trickle()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(
                200, headers={"Content-Type": "text/html"}, stream=stream
            )
        return await success(request)

    async def scenario() -> None:
        limits = replace(FetchLimits(), timeout_seconds=0.03)
        async with fetching(handler, limits=limits) as (fetcher, _, _):
            with pytest.raises(FetchError, match="deadline"):
                await fetcher.fetch_page("https://example.test/article")
        assert 0 < stream.chunks < 100
        assert stream.closed

    asyncio.run(scenario())
