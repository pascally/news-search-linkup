import asyncio

from procrastinate import PsycopgConnector

from news_search.config import Config
from news_search.storage.migrate import require_schema
from news_search.telemetry import configure_logging
from news_search.wiring.admin import open_admin
from news_search.wiring.embedding import build_index, check_assets


def setup_logging(level: str) -> None:
    configure_logging(level)


async def services(
    config: Config, *, search: bool = False
) -> dict[str, dict[str, bool | str]]:
    if search:
        from news_search.wiring.search import check_search

        try:
            await check_search(config)
        except Exception as exc:
            return {
                "search": {
                    "ok": False,
                    "remedy": f"Check NEWS_SEARCH_DATABASE_URL and model files. {exc}",
                }
            }
        return {"search": {"ok": True}}
    try:
        await require_schema(config.database_url, config.db_timeout_seconds)
    except RuntimeError as exc:
        return {
            "database": {
                "ok": False,
                "remedy": f"Start docker compose up, then run news migrate. {exc}",
            }
        }
    results: dict[str, dict[str, bool | str]] = {
        "database": {"ok": True, "schema": "current"}
    }
    try:
        await asyncio.to_thread(check_assets, config.model_dir)
        async with open_admin(config) as app:
            connector = app.connector
            if not isinstance(connector, PsycopgConnector):
                raise RuntimeError("Index requires the Psycopg connector")
            await build_index(connector.pool).require_model()
    except RuntimeError as exc:
        results["model"] = {"ok": False, "remedy": str(exc)}
    else:
        results["model"] = {"ok": True}
    return results
