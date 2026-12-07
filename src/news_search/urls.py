from urllib.parse import urljoin, urlsplit


def validate_http_url(url: str, *, base_url: str | None = None) -> str:
    # Check before joining because urljoin can strip spaces and control characters.
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError("whitespace in URL")
    try:
        resolved = urljoin(base_url, url) if base_url is not None else url
        parts = urlsplit(resolved)
        _ = parts.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if parts.scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    if not parts.hostname:
        raise ValueError("missing URL host")
    return resolved
