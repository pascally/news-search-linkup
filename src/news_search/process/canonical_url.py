from urllib.parse import urldefrag

from news_search.urls import validate_http_url


def canonical_url(metadata_url: str | None, final_url: str) -> str:
    if metadata_url:
        try:
            return urldefrag(validate_http_url(metadata_url, base_url=final_url)).url
        except ValueError:
            pass
    return urldefrag(final_url).url
