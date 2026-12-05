from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from io import BytesIO
from logging import Logger
from typing import NotRequired, TypedDict, cast
from urllib.parse import urlsplit

from news_search.model import FeedItem


class _ParsedFeed(TypedDict):
    entries: list[dict[str, object]]
    bozo: bool
    bozo_exception: NotRequired[Exception]


def _article_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("missing article URL")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("whitespace in URL")
    try:
        parts = urlsplit(value)
        # Accessing port also checks its syntax and range.
        _ = parts.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if parts.scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    if not parts.hostname:
        raise ValueError("missing URL host")
    return value


@dataclass(frozen=True)
class RssSource:
    logger: Logger

    def parse(
        self, content: bytes, *, feed_url: str, first_seen_at: datetime
    ) -> tuple[FeedItem, ...]:
        # A stream prevents feedparser from treating response bytes as a filename.
        parsed = cast(_ParsedFeed, import_module("feedparser").parse(BytesIO(content)))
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
