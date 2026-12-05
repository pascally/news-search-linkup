import logging

import pytest

from news_search.collect.contract import Source
from news_search.collect.rss import RssSource


@pytest.fixture(params=[RssSource], ids=["rss"])
def source(request: pytest.FixtureRequest) -> Source:
    implementation: type[RssSource] = request.param
    return implementation(logger=logging.getLogger("test.source"))
