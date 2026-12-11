import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from logging import Logger
from math import isfinite
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx
from protego import Protego

from news_search.collect.contract import FetchError
from news_search.model import FetchedPage, FetchLimits, FetchResponse
from news_search.threads import run_in_thread


@dataclass
class _SiteTraffic:
    requests_in_flight: int = 0
    last_request_started_at: float | None = None
    next_request_allowed_at: float = 0
    cooldown_until: float = 0


@dataclass(frozen=True)
class _CachedRobots:
    parser: Protego
    expires_at: float
    crawl_delay: float


class HttpFetcher:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        limits: FetchLimits,
        monotonic: Callable[[], float],
        utcnow: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
        logger: Logger,
        user_agent: str,
    ) -> None:
        self._client = client
        self._limits = limits
        self._now = monotonic
        self._utcnow = utcnow
        self._sleep = sleep
        self._logger = logger
        self._agent = user_agent
        self._sites: dict[str, _SiteTraffic] = {}
        self._robots_by_origin: dict[tuple[str, str, int], _CachedRobots] = {}
        self._robots_locks: dict[tuple[str, str, int], asyncio.Lock] = {}
        self._traffic_changed = asyncio.Condition()
        self._requests_in_flight = 0
        # Reuse limits.total as the slot count for robots parsing and rule checks.
        self._robots_parse_slots = asyncio.Semaphore(limits.total)

    async def fetch_page(self, url: str) -> FetchedPage:
        try:
            page = await self._download(
                self._parse_http_url(url), kind="article", conditional_headers={}
            )
            return FetchedPage(page.final_url, page.content)
        except FetchError as exc:
            self._logger.warning("Fetch failed for %s: %s", exc.url, exc.reason)
            raise

    async def fetch_feed(
        self, url: str, etag: str | None, last_modified: str | None
    ) -> FetchResponse:
        conditional_headers = {}
        if etag is not None:
            conditional_headers["If-None-Match"] = etag
        if last_modified is not None:
            conditional_headers["If-Modified-Since"] = last_modified
        try:
            return await self._download(
                self._parse_http_url(url),
                kind="feed",
                conditional_headers=conditional_headers,
            )
        except FetchError as exc:
            self._logger.warning("Feed fetch failed for %s: %s", url, exc.reason)
            raise

    def remaining_site_pause_seconds(self, url: str) -> float:
        site = self._sites.get(self._parse_http_url(url).host)
        if site is None:
            return 0
        return max(0, site.cooldown_until - self._now())

    @staticmethod
    def _parse_http_url(value: str) -> httpx.URL:
        try:
            parts = urlsplit(value)
            _ = parts.port
            if any(
                char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
            ):
                raise ValueError("whitespace in URL")
            url = httpx.URL(value)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or not url.host
            ):
                raise ValueError("requires an HTTP(S) URL with a host")
        except (ValueError, httpx.InvalidURL) as exc:
            raise FetchError(value, f"invalid URL: {exc}") from exc
        return url.copy_with(fragment=None)

    def _request_interval_seconds(self, host: str) -> float:
        return max(
            [self._limits.min_delay_seconds]
            + [
                rules.crawl_delay
                for origin, rules in self._robots_by_origin.items()
                if origin[1] == host
            ]
        )

    # Runs with _traffic_changed held.
    def _robots_rules_current(
        self, robots_rules: _CachedRobots | None, url: httpx.URL, now: float
    ) -> bool:
        # None means this is the robots.txt request itself.
        if robots_rules is None:
            return True
        return not (
            robots_rules.expires_at <= now
            or self._robots_by_origin.get(self._origin(url)) is not robots_rules
        )

    # Runs with _traffic_changed held.
    def _try_take_slot(self, site: _SiteTraffic, url: httpx.URL, now: float) -> bool:
        if (
            site.requests_in_flight < self._limits.per_site
            and self._requests_in_flight < self._limits.total
        ):
            site.requests_in_flight += 1
            self._requests_in_flight += 1
            site.last_request_started_at = now
            site.next_request_allowed_at = now + self._request_interval_seconds(
                url.host
            )
            return True
        return False

    # Runs with _traffic_changed held and wakes the waiting jobs.
    def _release_slot(self, site: _SiteTraffic) -> None:
        site.requests_in_flight -= 1
        self._requests_in_flight -= 1
        self._traffic_changed.notify_all()

    @asynccontextmanager
    async def _request_slot(
        self, url: httpx.URL, *, is_robots_request: bool
    ) -> AsyncIterator[None]:
        site = self._sites.setdefault(url.host, _SiteTraffic())
        while True:
            robots_rules = (
                None if is_robots_request else await self._current_robots(url)
            )
            async with self._traffic_changed:
                now = self._now()
                if not self._robots_rules_current(robots_rules, url, now):
                    continue  # Reload expired or replaced robots rules.
                seconds_until_site_ready = (
                    max(site.next_request_allowed_at, site.cooldown_until) - now
                )
                if seconds_until_site_ready <= 0:
                    if self._try_take_slot(site, url, now):
                        break
                    await self._traffic_changed.wait()  # Wait for request capacity.
                    continue  # Recheck robots rules and timing after waking.
            await self._sleep(
                seconds_until_site_ready
            )  # Too early for this site, so the job sleeps holding neither the lock nor a slot.
        try:
            yield
        finally:
            async with self._traffic_changed:
                self._release_slot(site)

    @staticmethod
    def _origin(url: httpx.URL) -> tuple[str, str, int]:
        return (
            url.scheme,
            url.host,
            url.port or (443 if url.scheme == "https" else 80),
        )

    def _parse_robots_txt(self, text: str) -> tuple[Protego, float]:
        parser = Protego.parse(text)
        crawl_delay = parser.crawl_delay(self._agent)
        crawl_delay = 0.0 if crawl_delay is None else crawl_delay
        if not isfinite(crawl_delay) or crawl_delay < 0:
            raise ValueError("invalid robots Crawl-delay")
        return parser, crawl_delay

    async def _current_robots(self, url: httpx.URL) -> _CachedRobots:
        origin = self._origin(url)
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            rules = self._robots_by_origin.get(origin)
            if rules is None or rules.expires_at <= self._now():
                robots_url = url.copy_with(
                    path="/robots.txt", query=None, fragment=None
                )
                try:
                    page = await self._download(
                        robots_url, kind="robots", conditional_headers={}
                    )
                    text = page.content.decode("utf-8")
                except FetchError as exc:
                    if exc.status_code not in {404, 410}:
                        raise FetchError(
                            str(url),
                            f"robots request failed at {exc.url}: {exc.reason}",
                            status_code=exc.status_code,
                        ) from exc
                    text = ""
                except UnicodeDecodeError as exc:
                    raise FetchError(str(url), "robots response is not UTF-8") from exc
                expires_at = self._now() + self._limits.robots_cache_seconds
                try:
                    parser, crawl_delay = await run_in_thread(
                        self._robots_parse_slots, lambda: self._parse_robots_txt(text)
                    )
                except ValueError as exc:
                    raise FetchError(str(url), f"invalid robots rules: {exc}") from exc
                rules = _CachedRobots(parser, expires_at, crawl_delay)
                async with self._traffic_changed:
                    self._robots_by_origin[origin] = rules
                    site = self._sites[url.host]
                    if site.last_request_started_at is not None:
                        site.next_request_allowed_at = max(
                            site.next_request_allowed_at,
                            site.last_request_started_at
                            + self._request_interval_seconds(url.host),
                        )
                    self._traffic_changed.notify_all()
                if max(site.next_request_allowed_at, self._now()) >= rules.expires_at:
                    raise FetchError(
                        str(url),
                        "robots cache expires before request spacing allows access",
                    )
            parser = rules.parser
            allowed = await run_in_thread(
                self._robots_parse_slots,
                lambda: parser.can_fetch(str(url), self._agent),
            )
            if self._now() >= rules.expires_at:
                raise FetchError(
                    str(url), "robots cache expired during rule evaluation"
                )
            if not allowed:
                raise FetchError(str(url), "robots rules deny access")
            return rules

    async def _apply_retry_after(self, url: httpx.URL, header: str | None) -> str:
        if header is None:
            return ""
        try:
            value = header.strip()
            if value.isascii() and value.isdigit():
                delay = float(value)
            else:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                delay = (date - self._utcnow()).total_seconds()
        except ValueError, TypeError, OverflowError:
            return "; invalid Retry-After header"
        delay = min(max(delay, 0), self._limits.max_retry_after_seconds)
        async with self._traffic_changed:
            site = self._sites[url.host]
            site.cooldown_until = max(site.cooldown_until, self._now() + delay)
            self._traffic_changed.notify_all()
        return ""

    async def _download(
        self,
        url: httpx.URL,
        *,
        kind: Literal["article", "robots", "feed"],
        conditional_headers: dict[str, str],
    ) -> FetchResponse:
        origin = self._origin(url)
        for hop in range(self._limits.max_redirects + 1):
            try:
                async with self._request_slot(url, is_robots_request=kind == "robots"):
                    async with asyncio.timeout(self._limits.timeout_seconds):
                        request_headers = {"User-Agent": self._agent}
                        if self._origin(url) == origin:
                            request_headers.update(conditional_headers)
                        async with self._client.stream(
                            "GET",
                            url,
                            headers=request_headers,
                            follow_redirects=False,
                            timeout=self._limits.timeout_seconds,
                        ) as response:
                            status = response.status_code
                            if status == 304 and kind == "feed":
                                return FetchResponse(
                                    str(url),
                                    b"",
                                    status,
                                    response.headers.get("ETag"),
                                    response.headers.get("Last-Modified"),
                                )
                            if status in {429, 503}:
                                detail = await self._apply_retry_after(
                                    url, response.headers.get("Retry-After")
                                )
                                raise FetchError(
                                    str(url),
                                    f"HTTP {status}{detail}",
                                    status_code=status,
                                )
                            if status in {301, 302, 303, 307, 308}:
                                location = response.headers.get("Location")
                                if hop == self._limits.max_redirects or not location:
                                    raise FetchError(
                                        str(url),
                                        "redirect limit reached or missing Location",
                                        status_code=status,
                                    )
                                try:
                                    next_url = self._parse_http_url(
                                        urljoin(str(url), location)
                                    )
                                except ValueError as exc:
                                    raise FetchError(
                                        str(url), f"invalid redirect URL: {exc}"
                                    ) from exc
                            else:
                                if not 200 <= status < 300:
                                    raise FetchError(
                                        str(url), f"HTTP {status}", status_code=status
                                    )
                                content_type = (
                                    response.headers.get("Content-Type", "")
                                    .split(";", 1)[0]
                                    .strip()
                                    .lower()
                                )
                                match kind:
                                    case "article":
                                        allowed = {"text/html", "application/xhtml+xml"}
                                    case "robots":
                                        allowed = {"text/plain"}
                                    case "feed":
                                        allowed = {
                                            "text/html",
                                            "application/xhtml+xml",
                                            "application/rss+xml",
                                            "application/atom+xml",
                                            "application/xml",
                                            "text/xml",
                                            "text/plain",
                                        }
                                if content_type not in allowed:
                                    raise FetchError(
                                        str(url),
                                        f"unsupported content type {content_type!r}",
                                    )
                                body = bytearray()
                                async for chunk in response.aiter_bytes():
                                    if len(body) + len(chunk) > self._limits.max_bytes:
                                        raise FetchError(
                                            str(url),
                                            "response exceeds decoded size limit",
                                        )
                                    body.extend(chunk)
                                return FetchResponse(
                                    str(url),
                                    bytes(body),
                                    status,
                                    response.headers.get("ETag"),
                                    response.headers.get("Last-Modified"),
                                )
            except TimeoutError as exc:
                raise FetchError(str(url), "whole-request deadline exceeded") from exc
            except httpx.HTTPError as exc:
                raise FetchError(str(url), f"network failure: {exc}") from exc
            url = next_url
        raise FetchError(str(url), "redirect limit reached")
