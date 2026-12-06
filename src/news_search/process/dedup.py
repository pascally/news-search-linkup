import json
from hashlib import sha256


def content_hash(title: str | None, text: str) -> str:
    normalized = [
        value.replace("\r\n", "\n").replace("\r", "\n").strip()
        for value in (title or "", text)
    ]
    # Framing the fields prevents a title/body boundary from creating the same hash.
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()
