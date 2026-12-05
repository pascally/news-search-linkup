from hashlib import sha256


def content_hash(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return sha256(normalized.encode("utf-8")).hexdigest()
