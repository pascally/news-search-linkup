import logging

import pytest

from news_search.collect.contract import FeedParser
from news_search.collect.rss import RssFeedParser


@pytest.fixture(params=[RssFeedParser], ids=["rss"])
def source(request: pytest.FixtureRequest) -> FeedParser:
    implementation: type[RssFeedParser] = request.param
    return implementation(logger=logging.getLogger("test.source"))
