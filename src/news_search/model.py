from dataclasses import dataclass
from datetime import datetime

Vector = tuple[float, ...]


@dataclass(frozen=True)
class FeedItem:
    discovered_url: str
    feed_url: str
    first_seen_at: datetime


@dataclass(frozen=True)
class FetchedPage:
    final_url: str
    content: bytes


@dataclass(frozen=True)
class FetchResponse:
    final_url: str
    content: bytes
    status: int
    etag: str | None
    last_modified: str | None


@dataclass(frozen=True)
class ExtractedContent:
    title: str | None
    text: str
    canonical_url: str
    content_hash: str


@dataclass(frozen=True)
class Article:
    title: str | None
    text: str
    canonical_url: str
    content_hash: str
    feed_url: str
    first_seen_at: datetime


@dataclass(frozen=True)
class ArticleForIndexing:
    id: int
    title: str | None
    text: str
    content_hash: str
    canonical_url: str
    first_seen_at: datetime
    has_embedding: bool


@dataclass(frozen=True)
class FetchLimits:
    per_site: int = 2
    total: int = 8
    timeout_seconds: float = 10
    max_bytes: int = 5242880
    max_redirects: int = 5
    min_delay_seconds: float = 1
    max_retry_after_seconds: float = 300
    robots_cache_seconds: float = 86400


class InvalidQuery(ValueError):
    pass


@dataclass(frozen=True)
class Query:
    text: str


@dataclass(frozen=True)
class Hit:
    title: str | None
    url: str
    first_seen_at: datetime
