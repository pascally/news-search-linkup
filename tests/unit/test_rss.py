import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from news_search.collect.rss import RssFeedParser

FEEDS = Path(__file__).parents[1] / "fixtures/feeds"
FEED_URL = "https://example.test/feed.xml"
DISCOVERED = datetime(2026, 12, 5, 12, tzinfo=UTC)


@pytest.fixture
def source() -> RssFeedParser:
    return RssFeedParser(logger=logging.getLogger("test.rss"))


@pytest.mark.parametrize(
    ("name", "feed_url"),
    [
        ("bbc-world.xml", "https://feeds.bbci.co.uk/news/world/rss.xml"),
        ("register-headlines.xml", "https://www.theregister.com/headlines.atom"),
        ("npr-news.xml", "https://feeds.npr.org/1001/rss.xml"),
        ("schneier.xml", "https://www.schneier.com/feed/atom/"),
    ],
)
def test_saved_news_responses_return_expected_urls(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture, name: str, feed_url: str
) -> None:
    expected = cast(
        dict[str, list[str]],
        json.loads((FEEDS / "expected-urls.json").read_text(encoding="utf-8")),
    )

    items = source.parse(
        (FEEDS / name).read_bytes(), feed_url=feed_url, first_seen_at=DISCOVERED
    )

    assert [item.discovered_url for item in items] == expected[name]
    assert all(
        item.feed_url == feed_url and item.first_seen_at == DISCOVERED for item in items
    )
    assert caplog.records == []


@pytest.mark.parametrize("name", ["two-entries.xml", "empty.xml"])
def test_valid_feeds_do_not_warn(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    source.parse(
        (FEEDS / name).read_bytes(), feed_url=FEED_URL, first_seen_at=DISCOVERED
    )

    assert caplog.records == []


@pytest.mark.parametrize("body_kind", ["file-path", "url"])
def test_response_bytes_are_never_opened_as_a_file_or_url(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture, body_kind: str
) -> None:
    content = (
        str(FEEDS / "two-entries.xml").encode()
        if body_kind == "file-path"
        else b"https://example.test/not-a-feed.xml"
    )

    items = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert items == ()
    assert len(caplog.records) == 1
    assert FEED_URL in caplog.text
    assert "parser:" in caplog.text


def test_recovered_entries_and_skips_share_one_warning(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture
) -> None:
    content = (FEEDS / "flagged-recovered.xml").read_bytes()

    items = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert [item.discovered_url for item in items] == [
        "https://example.test/one",
        "https://example.test/two",
    ]
    assert len(caplog.records) == 1
    warning = caplog.records[0]
    assert warning.levelno == logging.WARNING
    message = warning.getMessage()
    assert FEED_URL in message
    assert "invalid token" in message
    assert "missing article URL" in message
    assert "unsupported URL scheme" in message


def test_flag_alone_warns_without_losing_recovered_entries(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture
) -> None:
    content = (
        (FEEDS / "two-entries.xml")
        .read_bytes()
        .replace(b"First article", b"Markets & economy")
    )

    items = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert len(items) == 2
    assert len(caplog.records) == 1
    assert FEED_URL in caplog.text
    assert "invalid token" in caplog.text


@pytest.mark.parametrize(
    ("name", "reason", "count"),
    [
        ("flagged-recovered.xml", "invalid token", 2),
        ("flagged-empty.html", "syntax error", 0),
    ],
)
def test_bad_feed_does_not_prevent_next_feed_succeeding(
    source: RssFeedParser,
    caplog: pytest.LogCaptureFixture,
    name: str,
    reason: str,
    count: int,
) -> None:
    broken = source.parse(
        (FEEDS / name).read_bytes(), feed_url=FEED_URL, first_seen_at=DISCOVERED
    )
    healthy_url = "https://example.test/healthy.xml"
    healthy = source.parse(
        (FEEDS / "two-entries.xml").read_bytes(),
        feed_url=healthy_url,
        first_seen_at=DISCOVERED,
    )

    assert len(broken) == count
    assert [item.discovered_url for item in healthy] == [
        "https://example.test/one",
        "https://example.test/café?a=1&b=2",
    ]
    assert len(caplog.records) == 1
    assert FEED_URL in caplog.text
    assert reason in caplog.text
    assert healthy_url not in caplog.text


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("", "missing article URL"),
        ("/relative", "unsupported URL scheme"),
        ("ftp://example.test/file", "unsupported URL scheme"),
        ("https://", "missing URL host"),
        ("https://[bad", "invalid URL"),
        ("https://example.test:bad/path", "invalid URL"),
        ("https://example.test:99999/path", "invalid URL"),
        ("https://example.test/a b", "whitespace in URL"),
    ],
)
def test_invalid_urls_are_skipped_with_one_warning(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture, url: str, reason: str
) -> None:
    content = (
        (FEEDS / "two-entries.xml")
        .read_bytes()
        .replace(b"https://example.test/one", url.encode())
    )

    items = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert [item.discovered_url for item in items] == [
        "https://example.test/café?a=1&b=2"
    ]
    assert len(caplog.records) == 1
    assert FEED_URL in caplog.text
    assert reason in caplog.text


def test_url_check_accepts_a_link_normalized_by_the_parser(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture
) -> None:
    content = (
        (FEEDS / "two-entries.xml")
        .read_bytes()
        .replace(b"https://example.test/one", b"https:///missing-host")
    )

    items = source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert [item.discovered_url for item in items] == [
        "https://missing-host",
        "https://example.test/café?a=1&b=2",
    ]
    assert caplog.records == []


def test_each_parse_gets_its_own_combined_warning(
    source: RssFeedParser, caplog: pytest.LogCaptureFixture
) -> None:
    content = (FEEDS / "flagged-recovered.xml").read_bytes()

    for _ in range(2):
        source.parse(content, feed_url=FEED_URL, first_seen_at=DISCOVERED)

    assert len(caplog.records) == 2
    assert all(FEED_URL in record.getMessage() for record in caplog.records)
