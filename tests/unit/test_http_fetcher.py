import asyncio
import threading
from dataclasses import replace

import httpx
import pytest
from protego import Protego

from news_search.collect.contract import FetchError
from news_search.model import FetchLimits
from tests.fetch_support import PAGE, ROBOTS, Clock, fetching, success


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/private/x", False),
        ("/private/public/x", True),
        ("/one.pdf", False),
        ("/one", True),
    ],
)
def test_protego_applies_user_agent_longest_match_and_wildcards(
    path: str, allowed: bool
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200, headers={"Content-Type": "text/plain"}, content=ROBOTS
            )
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            if allowed:
                assert (
                    await fetcher.fetch_page("https://example.test" + path)
                ).content == PAGE
            else:
                with pytest.raises(FetchError, match="robots"):
                    await fetcher.fetch_page("https://example.test" + path)
                assert len(calls) == 1

    asyncio.run(scenario())


def test_invalid_redirect_is_reported_as_a_fetch_failure() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(302, headers={"Location": "https://[broken"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, _):
            with pytest.raises(FetchError, match="URL"):
                await fetcher.fetch_page("https://example.test/article")

    asyncio.run(scenario())


def test_robots_network_failure_warns_and_never_fetches_article(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unavailable", request=request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            with pytest.raises(FetchError, match="robots"):
                await fetcher.fetch_page("https://example.test/article")
        assert [url for url, _ in calls] == ["https://example.test/robots.txt"]
        assert len(caplog.records) == 1
        assert "example.test" in caplog.text
        assert "unavailable" in caplog.text

    asyncio.run(scenario())


def test_longer_crawl_delay_spaces_robots_and_articles() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 3\n")
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            await fetcher.fetch_page("https://example.test/one")
            await fetcher.fetch_page("https://example.test/two")
        assert [time for _, time in calls] == [0, 3, 6]

    asyncio.run(scenario())


def test_robots_cache_is_reused_and_refreshed_after_expiry() -> None:
    async def scenario() -> None:
        limits = replace(FetchLimits(), robots_cache_seconds=5)
        async with fetching(limits=limits) as (fetcher, clock, calls):
            await fetcher.fetch_page("https://example.test/one")
            await fetcher.fetch_page("https://example.test/two")
            assert sum(url.endswith("/robots.txt") for url, _ in calls) == 1
            clock.advance(5)
            await fetcher.fetch_page("https://example.test/three")
        assert sum(url.endswith("/robots.txt") for url, _ in calls) == 2

    asyncio.run(scenario())


def test_rules_expiring_during_cooldown_are_refreshed_before_article() -> None:
    robot_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal robot_calls
        if request.url.path == "/robots.txt":
            robot_calls += 1
            return httpx.Response(
                200,
                text="User-agent: *\n"
                + ("Allow: /\n" if robot_calls == 1 else "Disallow: /\n"),
            )
        if request.url.path == "/busy":
            return httpx.Response(429, headers={"Retry-After": "10"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(
            handler, limits=replace(FetchLimits(), robots_cache_seconds=2)
        ) as (fetcher, _, calls):
            with pytest.raises(FetchError):
                await fetcher.fetch_page("https://example.test/busy")
            with pytest.raises(FetchError, match="robots"):
                await fetcher.fetch_page("https://example.test/next")
        assert robot_calls == 2
        assert not any(url.endswith("/next") for url, _ in calls)

    asyncio.run(scenario())


def test_impossible_cache_lifetime_and_spacing_fail_instead_of_refreshing_forever() -> (
    None
):
    async def scenario() -> None:
        async with fetching(
            limits=replace(FetchLimits(), robots_cache_seconds=0.5)
        ) as (fetcher, _, calls):
            with pytest.raises(FetchError, match="cache"):
                async with asyncio.timeout(0.1):
                    await fetcher.fetch_page("https://example.test/article")
        assert len(calls) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["parse", "match"])
def test_robots_work_does_not_extend_cache_freshness(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    clock = Clock()
    original_parse = Protego.parse
    original_match = Protego.can_fetch

    def parse(cls: type[Protego], content: str) -> Protego:
        clock.value += 3
        return original_parse(content)

    def match(parser: Protego, url: str, agent: str) -> bool:
        clock.value += 3
        return original_match(parser, url, agent)

    if operation == "parse":
        monkeypatch.setattr(Protego, "parse", classmethod(parse))
    else:
        monkeypatch.setattr(Protego, "can_fetch", match)

    async def scenario() -> None:
        async with fetching(
            clock=clock, limits=replace(FetchLimits(), robots_cache_seconds=2)
        ) as (fetcher, _, calls):
            with pytest.raises(FetchError, match="cache"):
                async with asyncio.timeout(0.1):
                    await fetcher.fetch_page("https://example.test/article")
        assert len(calls) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["parse", "match"])
def test_slow_robots_work_does_not_block_another_site(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    original = Protego.parse
    original_match = Protego.can_fetch

    def hold() -> None:
        entered.set()
        if not release.wait(0.5):
            raise RuntimeError("Robots work blocked the event loop")

    def parse(cls: type[Protego], content: str) -> Protego:
        if "/held/" in content:
            hold()
        return original(content)

    def match(parser: Protego, url: str, agent: str) -> bool:
        if "slow.test" in url:
            hold()
        return original_match(parser, url, agent)

    if operation == "parse":
        monkeypatch.setattr(Protego, "parse", classmethod(parse))
    else:
        monkeypatch.setattr(Protego, "can_fetch", match)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "slow.test" and request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /held/\n")
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, _):
            slow = asyncio.create_task(
                fetcher.fetch_page("https://slow.test/held/article")
            )
            try:
                assert await asyncio.to_thread(entered.wait, 0.5)
                assert not slow.done()
                healthy = await asyncio.wait_for(
                    fetcher.fetch_page("https://healthy.test/article"), 0.25
                )
                assert healthy.content == PAGE
            finally:
                release.set()
                await slow

    asyncio.run(scenario())


def test_cancelled_robots_work_keeps_its_cpu_slot_until_the_thread_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_entered = threading.Event()
    second_entered = threading.Event()
    release = threading.Event()
    original = Protego.parse

    def parse(cls: type[Protego], content: str) -> Protego:
        if "/held/" in content:
            first_entered.set()
            if not release.wait(0.5):
                raise RuntimeError("Test did not release robots work")
        else:
            second_entered.set()
        return original(content)

    monkeypatch.setattr(Protego, "parse", classmethod(parse))

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "slow.test" and request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /held/\n")
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler, limits=replace(FetchLimits(), total=1)) as (
            fetcher,
            _,
            _,
        ):
            slow = asyncio.create_task(
                fetcher.fetch_page("https://slow.test/held/article")
            )
            try:
                assert await asyncio.to_thread(first_entered.wait, 0.5)
                slow.cancel()
                await asyncio.sleep(0)
                slow.cancel()
                healthy = asyncio.create_task(
                    fetcher.fetch_page("https://other.test/article")
                )
                assert not await asyncio.to_thread(second_entered.wait, 0.05)
                assert not slow.done()
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await slow
            assert (await healthy).content == PAGE

    asyncio.run(scenario())


def test_robots_cache_is_separate_for_scheme_host_and_port() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            deny = request.url.scheme == "http" or request.url.port == 444
            return httpx.Response(
                200,
                text="User-agent: *\n" + ("Disallow: /\n" if deny else "Allow: /\n"),
            )
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            for url in [
                "http://example.test/article",
                "https://example.test:444/article",
            ]:
                with pytest.raises(FetchError, match="robots"):
                    await fetcher.fetch_page(url)
            for url in ["https://example.test/article", "https://other.test/article"]:
                assert (await fetcher.fetch_page(url)).content == PAGE
        assert sum("/robots.txt" in url for url, _ in calls) == 4

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "allowed"), [(404, True), (410, True), (403, False), (500, False)]
)
def test_missing_robots_allows_but_failed_robots_blocks(
    status: int, allowed: bool
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(status)
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            if allowed:
                assert (
                    await fetcher.fetch_page("https://example.test/article")
                ).content == PAGE
            else:
                with pytest.raises(FetchError, match="robots"):
                    await fetcher.fetch_page("https://example.test/article")
                assert len(calls) == 1

    asyncio.run(scenario())


def test_article_redirect_checks_destination_robots_before_sending() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "blocked.test":
            assert request.url.path == "/robots.txt"
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://blocked.test/end"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            with pytest.raises(FetchError, match="robots"):
                await fetcher.fetch_page("https://example.test/start")
        assert [url for url, _ in calls] == [
            "https://example.test/robots.txt",
            "https://example.test/start",
            "https://blocked.test/robots.txt",
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    ("header", "maximum", "gap"),
    [
        ("5", 300, 5),
        ("99999", 7, 7),
        ("Sat, 05 Dec 2026 00:00:20 GMT", 300, 19),
        ("Fri, 04 Dec 2026 00:00:00 GMT", 300, 1),
        ("bad", 300, 1),
    ],
)
def test_retry_after_seconds_dates_and_cap(
    status: int, header: str, maximum: float, gap: float
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/busy":
            return httpx.Response(status, headers={"Retry-After": header})
        return await success(request)

    async def scenario() -> None:
        limits = replace(FetchLimits(), max_retry_after_seconds=maximum)
        async with fetching(handler, limits=limits) as (fetcher, _, calls):
            with pytest.raises(FetchError) as error:
                await fetcher.fetch_page("https://example.test/busy")
            if header == "bad":
                assert "invalid Retry-After" in str(error.value)
            await fetcher.fetch_page("https://example.test/next")
        article_calls = [
            (url, time) for url, time in calls if not url.endswith("/robots.txt")
        ]
        assert article_calls[1][1] - article_calls[0][1] == gap
        assert len(article_calls) == 2

    asyncio.run(scenario())


def test_cooldown_includes_robots_refresh_and_redirect_hops() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/busy":
            return httpx.Response(429, headers={"Retry-After": "5"})
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://example.test/end"})
        return await success(request)

    async def scenario() -> None:
        async with fetching(
            handler, limits=replace(FetchLimits(), robots_cache_seconds=2)
        ) as (fetcher, _, calls):
            with pytest.raises(FetchError):
                await fetcher.fetch_page("https://example.test/busy")
            await fetcher.fetch_page("https://other.test/start")
        site_calls = [
            (url, time)
            for url, time in calls
            if url.startswith("https://example.test/")
        ]
        assert site_calls[-2][0].endswith("/robots.txt")
        assert site_calls[-2][1] >= 6
        assert site_calls[-1][0].endswith("/end")
        assert site_calls[-1][1] >= 7

    asyncio.run(scenario())


def test_cooldown_from_a_robots_response_blocks_all_requests() -> None:
    robot_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal robot_calls
        if request.url.path == "/robots.txt":
            robot_calls += 1
            return (
                httpx.Response(503, headers={"Retry-After": "4"})
                if robot_calls == 1
                else httpx.Response(404)
            )
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler) as (fetcher, _, calls):
            with pytest.raises(FetchError):
                await fetcher.fetch_page("https://example.test/one")
            await fetcher.fetch_page("https://example.test/two")
        assert [time for _, time in calls] == [0, 4, 5]

    asyncio.run(scenario())


@pytest.mark.parametrize("delayed_permission", [False, True])
def test_paused_site_does_not_hold_a_global_slot(
    monkeypatch: pytest.MonkeyPatch, delayed_permission: bool
) -> None:
    robots_received = asyncio.Event()
    permission_entered = asyncio.Event()
    release_permission = threading.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://other.test/robots.txt":
            robots_received.set()
        if request.url.path == "/busy":
            return httpx.Response(429, headers={"Retry-After": "10"})
        return await success(request)

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        original_permission = Protego.can_fetch

        def permission(rules: Protego, url: str, user_agent: str) -> bool:
            if delayed_permission and url.startswith("https://other.test/"):
                loop.call_soon_threadsafe(permission_entered.set)
                if not release_permission.wait(1):
                    raise RuntimeError("The test did not release robots permission")
            return original_permission(rules, url, user_agent)

        monkeypatch.setattr(Protego, "can_fetch", permission)

        async def release_after_scheduler_turns() -> None:
            if delayed_permission:
                await permission_entered.wait()
                for _ in range(200):
                    await asyncio.sleep(0)
                release_permission.set()

        releasing = asyncio.create_task(release_after_scheduler_turns())
        clock = Clock(auto=False)
        async with fetching(
            handler, clock=clock, limits=replace(FetchLimits(), total=1)
        ) as (fetcher, _, calls):
            first = asyncio.create_task(fetcher.fetch_page("https://example.test/busy"))
            await asyncio.wait_for(clock.sleep_started.wait(), 1)
            clock.advance(1)
            with pytest.raises(FetchError):
                await first
            paused = asyncio.create_task(
                fetcher.fetch_page("https://example.test/next")
            )
            healthy = asyncio.create_task(
                fetcher.fetch_page("https://other.test/article")
            )
            await asyncio.wait_for(robots_received.wait(), 1)
            clock.advance(1)
            try:
                assert (await asyncio.wait_for(healthy, 1)).content == PAGE
                assert ("https://other.test/article", 2) in calls
                assert not paused.done()
                clock.advance(9)
                assert (await paused).content == PAGE
                assert ("https://example.test/next", 11) in calls
            finally:
                release_permission.set()
                for task in (healthy, paused, releasing):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(healthy, paused, releasing, return_exceptions=True)

    asyncio.run(scenario())


def test_concurrent_requests_stay_within_host_and_total_limits() -> None:
    active = 0
    maximum = 0
    per_host: dict[str, int] = {}
    release = asyncio.Event()
    at_capacity = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, maximum
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        host = request.url.host
        active += 1
        per_host[host] = per_host.get(host, 0) + 1
        maximum = max(maximum, active)
        assert per_host[host] <= 1
        if active == 2:
            at_capacity.set()
        await release.wait()
        active -= 1
        per_host[host] -= 1
        return await success(request)

    async def scenario() -> None:
        async with fetching(
            handler, limits=replace(FetchLimits(), per_site=1, total=2)
        ) as (fetcher, _, _):
            tasks = [
                asyncio.create_task(fetcher.fetch_page(f"https://{host}.test/{number}"))
                for host in ["one", "two", "three"]
                for number in range(3)
            ]
            try:
                async with asyncio.timeout(1):
                    await at_capacity.wait()
                assert len([count for count in per_host.values() if count]) == 2
            finally:
                release.set()
            assert all(page.content == PAGE for page in await asyncio.gather(*tasks))
        assert maximum == 2

    asyncio.run(scenario())


def test_cancellation_releases_capacity() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/blocked":
            started.set()
            await release.wait()
        return await success(request)

    async def scenario() -> None:
        async with fetching(handler, limits=replace(FetchLimits(), total=1)) as (
            fetcher,
            _,
            _,
        ):
            blocked = asyncio.create_task(
                fetcher.fetch_page("https://example.test/blocked")
            )
            await started.wait()
            blocked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await blocked
            assert (
                await fetcher.fetch_page("https://other.test/article")
            ).content == PAGE

    asyncio.run(scenario())
