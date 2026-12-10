import trafilatura
from trafilatura.settings import Document

from news_search.model import ExtractedContent, FetchedPage
from news_search.process.canonical_url import canonical_url
from news_search.process.dedup import content_hash


class ExtractionError(Exception):
    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"{url}: {reason}")


def extract(page: FetchedPage) -> ExtractedContent:
    document = trafilatura.bare_extraction(
        page.content, url=page.final_url, with_metadata=True, include_comments=False
    )
    if (
        not isinstance(document, Document)
        or not document.text
        or not document.text.strip()
    ):
        raise ExtractionError(page.final_url, "no article text")
    return ExtractedContent(
        title=document.title,
        text=document.text,
        canonical_url=canonical_url(document.url, page.final_url),
        content_hash=content_hash(document.title, document.text),
    )
