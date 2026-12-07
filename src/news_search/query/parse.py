from news_search.model import InvalidQuery, Query


def parse_query(raw: str | None) -> Query:
    text = "" if raw is None else raw.strip()
    if not 1 <= len(text) <= 500 or "\x00" in text:
        raise InvalidQuery("Enter a query of 1 to 500 characters without null bytes.")
    return Query(text)
