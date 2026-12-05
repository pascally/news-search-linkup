from datetime import datetime
from typing import Protocol

from news_search.model import FeedItem


class Source(Protocol):
    def parse(
        self, content: bytes, *, feed_url: str, first_seen_at: datetime
    ) -> tuple[FeedItem, ...]:
        """Parse response bytes using the caller's UTC discovery time.

        Keep entries with valid HTTP(S) article URLs, including recovered ones.
        Warn once per feed per parse with all parser and skipped-entry reasons.
        A valid feed with no skipped entries produces no warning.
        """
        ...
