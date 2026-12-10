import logging

from procrastinate import PsycopgConnector

from news_search.config import Config
from news_search.storage.articles import Store
from news_search.storage.queue import analyze_jobs
from news_search.telemetry import open_telemetry
from news_search.wiring.admin import open_admin


async def prepare_embedding_rebuild(config: Config) -> int:
    with (
        open_telemetry(
            config.otlp_endpoint, export_seconds=config.telemetry_export_seconds
        ) as telemetry,
        telemetry.stage("index.rebuild", None),
    ):
        async with open_admin(config) as app:
            connector = app.connector
            if not isinstance(connector, PsycopgConnector):
                raise RuntimeError("Index requires the Psycopg connector")
            count = await Store(connector.pool, app).prepare_embedding_rebuild(
                telemetry.traceparent()
            )
            async with connector.pool.connection() as connection:
                await analyze_jobs(connection)
    logging.getLogger("news_search.index").info(
        "Queued %d articles for index rebuild", count
    )
    return count
