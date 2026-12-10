from datetime import datetime
from typing import Protocol

from news_search.model import FeedItem, FetchedPage, FetchResponse


class FeedParser(Protocol):
    def parse(
        self, content: bytes, *, feed_url: str, first_seen_at: datetime
    ) -> tuple[FeedItem, ...]:
        """Parse response bytes using the caller's UTC discovery time.

        Keep entries with valid HTTP(S) article URLs, including recovered ones.
        Warn once per feed per parse with all parser and skipped-entry reasons.
        A valid feed with no skipped entries produces no warning.
        """
        ...


class FetchError(Exception):
    def __init__(
        self, url: str, reason: str, *, status_code: int | None = None
    ) -> None:
        self.url = url
        self.reason = reason
        self.status_code = status_code
        super().__init__(f"{url}: {reason}")


class Fetcher(Protocol):
    async def fetch_page(self, url: str) -> FetchedPage:
        """Return HTML bytes and the final URL, or raise FetchError without retrying.

        Robots rules and site limits apply to all requests and redirect hops.
        Cancellation propagates and releases capacity.
        """
        ...

    async def fetch_feed(
        self, url: str, etag: str | None, last_modified: str | None
    ) -> FetchResponse:
        """Fetch a feed conditionally under the same robots rules and site limits.

        Return response bytes, final URL, status and validators, including 304.
        Raise FetchError without retrying when the request fails.
        """
        ...
