from importlib.resources import files
from math import ceil
from time import monotonic, sleep
from typing import TypedDict

import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text


def configuration() -> Config:
    config = Config()
    root = files("news_search.storage").joinpath("migrations")
    config.set_main_option("script_location", str(root))
    config.set_main_option("path_separator", "os")
    config.set_main_option(
        "version_locations",
        str(root.joinpath("versions"))
        + ":"
        + str(files("procrastinate.contrib.alembic").joinpath("versions")),
    )
    return config


class ConnectionOptions(TypedDict):
    connect_timeout: int
    options: str


def options(timeout: float) -> ConnectionOptions:
    return {
        "connect_timeout": ceil(timeout),
        "options": f"-c statement_timeout={ceil(timeout * 1000)} -c lock_timeout={ceil(timeout * 1000)}",
    }


def migrate(database_url: str, timeout: float = 10) -> None:
    engine = create_engine(
        "postgresql+psycopg://",
        creator=lambda: psycopg.connect(database_url, **options(timeout)),
    )
    try:
        with engine.connect() as connection:
            # Session lock survives Alembic's autocommit blocks for queue migrations.
            connection = connection.execution_options(isolation_level="AUTOCOMMIT")
            deadline = monotonic() + timeout
            while not connection.execute(
                text("SELECT pg_try_advisory_lock(7631003)")
            ).scalar_one():
                # Waiting in a transaction would block concurrent index migrations.
                if monotonic() >= deadline:
                    raise RuntimeError(
                        "Another news migrate is running. Try again after it finishes."
                    )
                sleep(0.1)
            connection.commit()
            connection = connection.execution_options(isolation_level="READ COMMITTED")
            config = configuration()
            config.attributes["connection"] = connection
            command.upgrade(config, "heads")
    finally:
        engine.dispose()


async def require_schema(database_url: str, db_timeout: float) -> None:
    expected = set(ScriptDirectory.from_config(configuration()).get_heads())
    try:
        async with await psycopg.AsyncConnection.connect(
            database_url, **options(db_timeout)
        ) as connection:
            rows = await (
                await connection.execute("SELECT version_num FROM alembic_version")
            ).fetchall()
    except psycopg.Error as exc:
        raise RuntimeError(
            "Database schema unavailable. Check NEWS_DATABASE_URL and run news migrate."
        ) from exc
    if {row[0] for row in rows} != expected:
        raise RuntimeError(
            "Incompatible database schema. Deploy matching code and run news migrate."
        )
