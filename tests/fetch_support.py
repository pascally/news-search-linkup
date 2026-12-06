import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from news_search.collect.contract import Fetcher
from news_search.collect.http_fetcher import HttpFetcher
from news_search.model import FetchLimits

PAGE = (Path(__file__).parent / "fixtures/http/article.html").read_bytes()
ROBOTS = (Path(__file__).parent / "fixtures/http/robots.txt").read_bytes()
Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


class Clock:
    def __init__(self, *, auto: bool = True) -> None:
        self.value = 0.0
        self.auto = auto
        self.waiting: list[float] = []
        self.changed = asyncio.Event()
        self.sleep_started = asyncio.Event()

    def now(self) -> float:
        return self.value

    def utcnow(self) -> datetime:
        return datetime(2026, 12, 5, tzinfo=UTC) + timedelta(seconds=self.value)

    def advance(self, seconds: float) -> None:
        self.value += seconds
        self.changed.set()
        self.changed = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        if self.auto:
            self.advance(seconds)
            await asyncio.sleep(0)
            return
        deadline = self.value + seconds
        self.waiting.append(deadline)
        self.sleep_started.set()
        try:
            while self.value < deadline:
                await self.changed.wait()
        finally:
            self.waiting.remove(deadline)


async def until(predicate: Callable[[], bool]) -> None:
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("Expected asynchronous work did not become ready")


async def success(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    return httpx.Response(200, headers={"Content-Type": "text/html"}, content=PAGE)


@asynccontextmanager
async def fetching(
    handler: Handler = success,
    *,
    limits: FetchLimits | None = None,
    clock: Clock | None = None,
) -> AsyncIterator[tuple[Fetcher, Clock, list[tuple[str, float]]]]:
    clock = clock if clock is not None else Clock()
    calls: list[tuple[str, float]] = []

    async def recorded(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), clock.now()))
        return await handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(recorded)) as client:
        yield (
            HttpFetcher(
                client=client,
                limits=limits if limits is not None else FetchLimits(),
                monotonic=clock.now,
                utcnow=clock.utcnow,
                sleep=clock.sleep,
                logger=logging.getLogger("test.fetch"),
                user_agent="news-search/0.1",
            ),
            clock,
            calls,
        )
