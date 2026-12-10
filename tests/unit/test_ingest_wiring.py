import asyncio
import logging

import httpx
import pytest

from news_search.config import load_config
from news_search.wiring.ingest import open_fetcher
from tests.fetch_support import PAGE


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        (None, "news-search/0.1 (+https://github.com/pascally)"),
        (
            "review-bot/1.0 (+https://example.test/contact)",
            "review-bot/1.0 (+https://example.test/contact)",
        ),
    ],
)
def test_configured_user_agent_reaches_robots_articles_and_redirects(
    monkeypatch: pytest.MonkeyPatch, override: str | None, expected: str
) -> None:
    requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            (request.url.host, request.url.path, request.headers["User-Agent"])
        )
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                text=(
                    "User-agent: *\nDisallow: /\n"
                    f"User-agent: {expected.split('/', 1)[0]}\nAllow: /\n"
                ),
            )
        if request.url.path == "/start":
            return httpx.Response(
                302, headers={"Location": "https://other.test/article"}
            )
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=PAGE)

    client_type = httpx.AsyncClient

    def client(*, limits: httpx.Limits, follow_redirects: bool) -> httpx.AsyncClient:
        return client_type(
            limits=limits,
            follow_redirects=follow_redirects,
            transport=httpx.MockTransport(handler),
        )

    monkeypatch.setattr(httpx, "AsyncClient", client)

    async def scenario() -> None:
        env = {"NEWS_FETCH_MIN_DELAY_SECONDS": "0.001"}
        if override is not None:
            env["NEWS_FETCH_USER_AGENT"] = override
        config = load_config(env)
        async with open_fetcher(
            config.fetch_limits,
            logging.getLogger("test.wiring"),
            user_agent=config.fetch_user_agent,
        ) as fetcher:
            page = await fetcher.fetch_page("https://example.test/start")
        assert page.final_url == "https://other.test/article"
        assert page.content == PAGE
        assert requests == [
            ("example.test", "/robots.txt", expected),
            ("example.test", "/start", expected),
            ("other.test", "/robots.txt", expected),
            ("other.test", "/article", expected),
        ]

    asyncio.run(scenario())
