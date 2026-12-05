from urllib.parse import urldefrag, urljoin, urlsplit


def canonical_url(metadata_url: str | None, final_url: str) -> str:
    if metadata_url:
        try:
            if any(
                char.isspace() or ord(char) < 32 or ord(char) == 127
                for char in metadata_url
            ):
                raise ValueError("whitespace in metadata URL")
            resolved = urljoin(final_url, metadata_url)
            parts = urlsplit(resolved)
            _ = parts.port
            if parts.scheme in {"http", "https"} and parts.hostname:
                return urldefrag(resolved).url
        except ValueError:
            pass
    return urldefrag(final_url).url
