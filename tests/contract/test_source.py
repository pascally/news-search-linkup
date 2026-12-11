from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path

import pytest

from news_search.collect.contract import FeedParser
from news_search.model import FeedItem

FEEDS = Path(__file__).parents[1] / "fixtures/feeds"
FEED_URL = "https://example.test/feed.xml"
DISCOVERED = datetime(2026, 12, 5, 12, tzinfo=UTC)


def test_source_returns_article_urls_and_discovery_context(source: FeedParser) -> None:
    items = source.parse(
        (FEEDS / "two-entries.xml").read_bytes(),
        feed_url=FEED_URL,
        first_seen_at=DISCOVERED,
    )

    assert items == (
        FeedItem("https://example.test/one", FEED_URL, DISCOVERED),
        FeedItem("https://example.test/café?a=1&b=2", FEED_URL, DISCOVERED),
    )


@pytest.mark.parametrize("attribute", ["discovered_url", "feed_url", "first_seen_at"])
def test_feed_items_cannot_be_changed(source: FeedParser, attribute: str) -> None:
    item = source.parse(
        (FEEDS / "two-entries.xml").read_bytes(),
        feed_url=FEED_URL,
        first_seen_at=DISCOVERED,
    )[0]

    with pytest.raises(FrozenInstanceError):
        setattr(item, attribute, "changed")


def test_replaying_a_response_with_the_same_time_returns_identical_items(
    source: FeedParser,
) -> None:
    content = (FEEDS / "two-entries.xml").read_bytes()

    first = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)
    replay = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert replay == first
    assert len(replay) == 2


def test_empty_feed_returns_no_items(source: FeedParser) -> None:
    assert (
        source.parse(
            (FEEDS / "empty.xml").read_bytes(),
            feed_url=FEED_URL,
            first_seen_at=DISCOVERED,
        )
        == ()
    )
