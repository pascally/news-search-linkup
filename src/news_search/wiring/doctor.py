from news_search.config import Config
from news_search.storage.migrate import require_schema
from news_search.telemetry import configure_logging


def setup_logging(level: str) -> None:
    configure_logging(level)


async def services(config: Config) -> dict[str, dict[str, bool | str]]:
    try:
        await require_schema(config.database_url, config.db_timeout_seconds)
    except RuntimeError as exc:
        return {
            "database": {
                "ok": False,
                "remedy": f"Start docker compose up, then run news migrate. {exc}",
            }
        }
    return {"database": {"ok": True, "schema": "current"}}
