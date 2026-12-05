import trafilatura
from trafilatura.settings import Document

from news_search.model import Article, FeedItem, FetchedPage
from news_search.process.canonical_url import canonical_url
from news_search.process.dedup import content_hash


class ExtractionError(Exception):
    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"{url}: {reason}")


def extract(page: FetchedPage, item: FeedItem) -> Article:
    document = trafilatura.bare_extraction(
        page.content, url=page.url, with_metadata=True, include_comments=False
    )
    if (
        not isinstance(document, Document)
        or not document.text
        or not document.text.strip()
    ):
        raise ExtractionError(page.url, "no article text")
    return Article(
        title=document.title,
        text=document.text,
        canonical_url=canonical_url(document.url, page.url),
        content_hash=content_hash(document.text),
        feed_url=item.feed_url,
        first_seen_at=item.first_seen_at,
    )
