from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from procrastinate import App, PsycopgConnector

from news_search.storage.articles import Store
from news_search.storage.migrate import options
from news_search.wiring.database import configure_connection


@asynccontextmanager
async def storing(
    database_url: str, db_timeout_seconds: float = 3
) -> AsyncIterator[Store]:
    connector = PsycopgConnector(
        conninfo=database_url,
        min_size=1,
        max_size=5,
        timeout=db_timeout_seconds,
        kwargs=options(db_timeout_seconds),
        configure=configure_connection,
    )
    app = App(connector=connector)
    async with app.open_async():
        yield Store(connector.pool, app)
