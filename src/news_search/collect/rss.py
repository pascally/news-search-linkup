from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from logging import Logger
from typing import NotRequired, TypedDict, cast

import feedparser  # type: ignore[import-untyped]

from news_search.model import FeedItem
from news_search.urls import validate_http_url


class _ParsedFeed(TypedDict):
    entries: list[dict[str, object]]
    bozo: bool
    bozo_exception: NotRequired[Exception]


def _article_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("missing article URL")
    return validate_http_url(value)


@dataclass(frozen=True)
class RssFeedParser:
    logger: Logger

    def parse(
        self, content: bytes, *, feed_url: str, first_seen_at: datetime
    ) -> tuple[FeedItem, ...]:
        # A stream prevents feedparser from treating response bytes as a filename.
        parsed = cast(_ParsedFeed, feedparser.parse(BytesIO(content)))
        reasons: set[str] = set()
        if parsed["bozo"]:
            reasons.add(f"parser: {parsed['bozo_exception']}")
        items = []
        for entry in parsed["entries"]:
            try:
                url = _article_url(entry.get("link"))
            except ValueError as exc:
                reasons.add(f"skipped entries: {exc}")
                continue
            items.append(FeedItem(url, feed_url, first_seen_at))
        if reasons:
            self.logger.warning("Feed %s: %s", feed_url, "; ".join(sorted(reasons)))
        return tuple(items)
