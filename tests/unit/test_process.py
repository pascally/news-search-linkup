import hashlib
import json
from dataclasses import FrozenInstanceError

import pytest
import trafilatura
from trafilatura.settings import Document

from news_search.model import ExtractedContent, FetchedPage
from news_search.process.canonical_url import canonical_url
from news_search.process.dedup import content_hash
from news_search.process.extract import ExtractionError, extract
from tests.extraction_support import NASA_TEXT, NASA_URL, PAGES, SCHNEIER_URL


@pytest.mark.parametrize("field", ["title", "text", "canonical_url", "content_hash"])
def test_extracted_content_fields_cannot_change(field: str) -> None:
    content = extract(FetchedPage(NASA_URL, (PAGES / "nasa.html").read_bytes()))
    with pytest.raises(FrozenInstanceError):
        setattr(content, field, None)


def test_real_nasa_page_has_expected_text_and_metadata() -> None:
    page = FetchedPage(NASA_URL + "?from=feed", (PAGES / "nasa.html").read_bytes())
    article = extract(page)
    assert isinstance(article, ExtractedContent)
    assert article.text == NASA_TEXT
    assert article.title == "Liftoff of NASA\u2019s Europa Clipper!"
    assert article.canonical_url == NASA_URL
    expected = json.dumps(
        ["Liftoff of NASA\u2019s Europa Clipper!", NASA_TEXT],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert article.content_hash == hashlib.sha256(expected.encode()).hexdigest()
    assert extract(page) == article


def test_real_security_page_excludes_comments_navigation_and_footer() -> None:
    article = extract(FetchedPage(SCHNEIER_URL, (PAGES / "schneier.html").read_bytes()))
    assert article.title == "A Three-Point Plan for AI Regulation"
    assert article.canonical_url == SCHNEIER_URL
    assert "a regulatory framework for governing the use of AI" in article.text
    assert "The party needs to go into 2028 with a positive vision" in article.text
    assert "Now, to find something similar for Europe!" not in article.text
    assert "Subscribe" not in article.text
    assert "Tags:" not in article.text


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        "",
        "ftp://bad.example/x",
        "https://[bad",
        "https://bad.example:bad/x",
        "https://bad.example/a b",
        "https://bad.example/a\nb",
        "\n../story",
    ],
)
def test_missing_or_invalid_metadata_url_uses_final_response(
    metadata: str | None,
) -> None:
    assert (
        canonical_url(metadata, "https://news.example/redirected?x=1#part")
        == "https://news.example/redirected?x=1"
    )


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ("../story?edition=2#part", "https://news.example/story?edition=2"),
        ("//other.example/story?q=2#part", "https://other.example/story?q=2"),
        (
            "https://other.example/story?b=2&a=1#part",
            "https://other.example/story?b=2&a=1",
        ),
    ],
)
def test_metadata_url_resolves_against_final_url_and_keeps_query(
    metadata: str, expected: str
) -> None:
    assert canonical_url(metadata, "https://news.example/redirected/page") == expected


@pytest.mark.parametrize(
    "body", [b"", b"<html><title>Error</title><body></body></html>"]
)
def test_missing_article_text_fails(body: bytes) -> None:
    with pytest.raises(ExtractionError, match="text"):
        extract(FetchedPage("https://news.example/error", body))


def test_hash_normalizes_line_endings_and_surrounding_whitespace_only() -> None:
    expected = hashlib.sha256(b'["Title","one\\ntwo\\nthree"]').hexdigest()
    assert content_hash("Title", " \rone\r\ntwo\rthree\n ") == expected
    assert content_hash("Title", "one\ntwo\nthree") == expected
    assert content_hash("Title", "one\ntwo\nchanged") != expected
    assert content_hash("New title", "one\ntwo\nthree") != expected
    assert content_hash("Title", "one  two") != content_hash("Title", "one two")
    assert content_hash(None, "body") == content_hash("", "body")
    assert content_hash("a\nb", "c") != content_hash("a", "b\nc")


def test_extraction_uses_library_metadata_and_text_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = Document(
        title="Metadata title", url="../canonical?q=1#section", text="first\r\nsecond"
    )

    def parse(*args: object, **kwargs: object) -> Document:
        return document

    monkeypatch.setattr(trafilatura, "bare_extraction", parse)
    page = FetchedPage(
        "https://news.example/final/page", b"<title>Different title</title>"
    )
    first = extract(page)
    assert first.title == "Metadata title"
    assert first.canonical_url == "https://news.example/canonical?q=1"
    document.text = "first\nsecond"
    assert extract(page).content_hash == first.content_hash
    document.title = "Changed title"
    assert extract(page).content_hash != first.content_hash
    document.text = "changed"
    assert extract(page).content_hash != first.content_hash
    document.title = None
    document.url = "ftp://invalid.example/story"
    untitled = extract(page)
    assert untitled.title is None
    assert untitled.canonical_url == page.final_url
    document.text = " \n "
    with pytest.raises(ExtractionError, match="text"):
        extract(page)
