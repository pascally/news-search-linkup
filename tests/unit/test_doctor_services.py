import asyncio
from dataclasses import replace

from news_search.config import load_config
from news_search.wiring.doctor import services


def test_unavailable_database_has_a_remedy_and_no_credentials() -> None:
    config = replace(
        load_config({}),
        database_url="postgresql://news:secret@127.0.0.1:1/news",
        db_timeout_seconds=0.1,
    )
    result = asyncio.run(services(config))
    assert result["database"]["ok"] is False
    assert "docker compose" in str(result["database"]["remedy"])
    assert "secret" not in str(result)
