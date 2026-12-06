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
from news_search.model import FetchedFeed, FetchedPage, FetchLimits


@dataclass
class _Site:
    active: int = 0
    last_start: float | None = None
    next_start: float = 0
    pause_until: float = 0


@dataclass(frozen=True)
class _Rules:
    parser: Protego
    expires: float
    delay: float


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
        self._sites: dict[str, _Site] = {}
        self._rules: dict[tuple[str, str, int], _Rules] = {}
        self._robots_locks: dict[tuple[str, str, int], asyncio.Lock] = {}
        self._changed = asyncio.Condition()
        self._active = 0
        self._cpu_limit = asyncio.Semaphore(limits.total)

    async def fetch(self, url: str) -> FetchedPage:
        try:
            page = await self._download(
                self._url(url), kind="article", conditional_headers={}
            )
            return FetchedPage(page.url, page.content)
        except FetchError as exc:
            self._logger.warning("Fetch failed for %s: %s", exc.url, exc.reason)
            raise

    async def fetch_feed(
        self, url: str, etag: str | None, last_modified: str | None
    ) -> FetchedFeed:
        conditional_headers = {}
        if etag is not None:
            conditional_headers["If-None-Match"] = etag
        if last_modified is not None:
            conditional_headers["If-Modified-Since"] = last_modified
        try:
            return await self._download(
                self._url(url), kind="feed", conditional_headers=conditional_headers
            )
        except FetchError as exc:
            self._logger.warning("Feed fetch failed for %s: %s", url, exc.reason)
            raise

    def retry_after_seconds(self, url: str) -> float:
        site = self._sites.get(self._url(url).host)
        if site is None:
            return 0
        return max(0, site.pause_until - self._now())

    @staticmethod
    def _url(value: str) -> httpx.URL:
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

    def _spacing(self, host: str) -> float:
        return max(
            [self._limits.min_delay_seconds]
            + [
                rules.delay
                for origin, rules in self._rules.items()
                if origin[1] == host
            ]
        )

    @asynccontextmanager
    async def _permit(self, url: httpx.URL, *, robots: bool) -> AsyncIterator[None]:
        site = self._sites.setdefault(url.host, _Site())
        while True:
            permission = None if robots else await self._robots(url)
            async with self._changed:
                now = self._now()
                if permission is not None and (
                    permission.expires <= now
                    or self._rules.get(self._origin(url)) is not permission
                ):
                    continue
                wait = max(site.next_start, site.pause_until) - now
                if wait <= 0:
                    if (
                        site.active < self._limits.per_site
                        and self._active < self._limits.total
                    ):
                        site.active += 1
                        self._active += 1
                        site.last_start = now
                        site.next_start = now + self._spacing(url.host)
                        break
                    await self._changed.wait()
                    continue
            # Time spent waiting for a site never reserves global capacity.
            await self._sleep(wait)
        try:
            yield
        finally:
            async with self._changed:
                site.active -= 1
                self._active -= 1
                self._changed.notify_all()

    @staticmethod
    def _origin(url: httpx.URL) -> tuple[str, str, int]:
        return (
            url.scheme,
            url.host,
            url.port or (443 if url.scheme == "https" else 80),
        )

    async def _cpu[T](self, call: Callable[[], T]) -> T:
        async with self._cpu_limit:
            work = asyncio.create_task(asyncio.to_thread(call))
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                # Cancellation cannot stop a thread. Keep its slot until it exits.
                finished = asyncio.gather(work, return_exceptions=True)
                while not finished.done():
                    try:
                        await asyncio.shield(finished)
                    except asyncio.CancelledError:
                        continue
                raise

    def _parse_rules(self, text: str) -> tuple[Protego, float]:
        parser = Protego.parse(text)
        delay = parser.crawl_delay(self._agent)
        delay = 0.0 if delay is None else delay
        if not isfinite(delay) or delay < 0:
            raise ValueError("invalid robots Crawl-delay")
        return parser, delay

    async def _robots(self, url: httpx.URL) -> _Rules:
        origin = self._origin(url)
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            rules = self._rules.get(origin)
            if rules is None or rules.expires <= self._now():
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
                expires = self._now() + self._limits.robots_cache_seconds
                try:
                    parser, delay = await self._cpu(lambda: self._parse_rules(text))
                except ValueError as exc:
                    raise FetchError(str(url), f"invalid robots rules: {exc}") from exc
                rules = _Rules(parser, expires, delay)
                async with self._changed:
                    self._rules[origin] = rules
                    site = self._sites[url.host]
                    if site.last_start is not None:
                        site.next_start = max(
                            site.next_start, site.last_start + self._spacing(url.host)
                        )
                    self._changed.notify_all()
                if max(site.next_start, self._now()) >= rules.expires:
                    raise FetchError(
                        str(url),
                        "robots cache expires before request spacing allows access",
                    )
            parser = rules.parser
            allowed = await self._cpu(lambda: parser.can_fetch(str(url), self._agent))
            if self._now() >= rules.expires:
                raise FetchError(
                    str(url), "robots cache expired during rule evaluation"
                )
            if not allowed:
                raise FetchError(str(url), "robots rules deny access")
            return rules

    async def _pause(self, url: httpx.URL, header: str | None) -> str:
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
        async with self._changed:
            site = self._sites[url.host]
            site.pause_until = max(site.pause_until, self._now() + delay)
            self._changed.notify_all()
        return ""

    async def _download(
        self,
        url: httpx.URL,
        *,
        kind: Literal["article", "robots", "feed"],
        conditional_headers: dict[str, str],
    ) -> FetchedFeed:
        origin = self._origin(url)
        for hop in range(self._limits.max_redirects + 1):
            try:
                async with self._permit(url, robots=kind == "robots"):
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
                                return FetchedFeed(
                                    str(url),
                                    b"",
                                    status,
                                    response.headers.get("ETag"),
                                    response.headers.get("Last-Modified"),
                                )
                            if status in {429, 503}:
                                detail = await self._pause(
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
                                    next_url = self._url(urljoin(str(url), location))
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
                                return FetchedFeed(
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
