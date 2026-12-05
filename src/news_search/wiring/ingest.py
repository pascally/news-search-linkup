import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from logging import Logger
from time import monotonic

import httpx

from news_search.collect.contract import Fetcher
from news_search.collect.http_fetcher import HttpFetcher
from news_search.model import FetchLimits


@asynccontextmanager
async def open_fetcher(
    limits: FetchLimits, logger: Logger, *, user_agent: str
) -> AsyncIterator[Fetcher]:
    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=limits.total), follow_redirects=False
    ) as client:
        yield HttpFetcher(
            client=client,
            limits=limits,
            monotonic=monotonic,
            utcnow=lambda: datetime.now(UTC),
            sleep=asyncio.sleep,
            logger=logger,
            user_agent=user_agent,
        )
