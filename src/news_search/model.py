from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class FeedItem:
    url: str
    feed_url: str
    first_seen_at: datetime
