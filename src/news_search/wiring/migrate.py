from news_search.config import Config
from news_search.storage.migrate import migrate


def run_migrations(config: Config) -> None:
    migrate(config.database_url, config.db_timeout_seconds)
