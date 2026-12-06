from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import cast

from procrastinate import App, PsycopgConnector

from news_search.config import Config
from news_search.storage.migrate import options, require_schema


@asynccontextmanager
async def open_admin(config: Config) -> AsyncIterator[App]:
    await require_schema(config.database_url, config.db_timeout_seconds)
    from news_search.wiring.database import configure_connection

    app = App(
        connector=PsycopgConnector(
            conninfo=config.database_url,
            min_size=1,
            max_size=2,
            timeout=config.db_timeout_seconds,
            kwargs=options(config.db_timeout_seconds),
            configure=configure_connection,
        )
    )
    async with app.open_async():
        yield app


async def run_shell(config: Config, arguments: list[str]) -> None:
    from procrastinate.cli import shell_

    native_shell = cast(
        Callable[[App, list[str]], Coroutine[object, object, None]], shell_
    )
    async with open_admin(config) as app:
        await native_shell(app, arguments)
