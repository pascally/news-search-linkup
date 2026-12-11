from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from math import isfinite
from pathlib import Path
from threading import TIMEOUT_MAX
from urllib.parse import urlsplit

from news_search.model import FetchLimits

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class Config:
    log_level: str
    fetch_user_agent: str
    fetch_limits: FetchLimits
    extract_concurrency: int
    database_url: str
    search_database_url: str
    search_concurrency: int
    feed_urls: tuple[str, ...]
    poll_seconds: float
    worker_concurrency: int
    db_timeout_seconds: float
    retry_attempts: int
    retry_base_seconds: float
    retry_max_seconds: float
    stalled_seconds: float
    otlp_endpoint: str | None
    telemetry_export_seconds: float
    model_dir: Path
    embed_concurrency: int
    embed_threads: int


def describe_config(config: Config) -> dict[str, str | int | float]:
    limits = config.fetch_limits
    return {
        "NEWS_LOG_LEVEL": config.log_level,
        "NEWS_EXTRACT_CONCURRENCY": config.extract_concurrency,
        "NEWS_MODEL_DIR": str(config.model_dir),
        "NEWS_EMBED_CONCURRENCY": config.embed_concurrency,
        "NEWS_EMBED_THREADS": config.embed_threads,
        "NEWS_DATABASE_URL": _public_url(config.database_url),
        "NEWS_SEARCH_DATABASE_URL": _public_url(config.search_database_url),
        "NEWS_SEARCH_CONCURRENCY": config.search_concurrency,
        "NEWS_FEED_URLS": ",".join(config.feed_urls),
        "NEWS_POLL_SECONDS": config.poll_seconds,
        "NEWS_WORKER_CONCURRENCY": config.worker_concurrency,
        "NEWS_DB_TIMEOUT_SECONDS": config.db_timeout_seconds,
        "NEWS_RETRY_ATTEMPTS": config.retry_attempts,
        "NEWS_RETRY_BASE_SECONDS": config.retry_base_seconds,
        "NEWS_RETRY_MAX_SECONDS": config.retry_max_seconds,
        "NEWS_STALLED_SECONDS": config.stalled_seconds,
        "NEWS_TELEMETRY_EXPORT_SECONDS": config.telemetry_export_seconds,
        "NEWS_OTLP_ENDPOINT": ""
        if config.otlp_endpoint is None
        else _public_url(config.otlp_endpoint),
        "NEWS_FETCH_USER_AGENT": config.fetch_user_agent,
        "NEWS_FETCH_PER_SITE": limits.per_site,
        "NEWS_FETCH_TOTAL": limits.total,
        "NEWS_FETCH_TIMEOUT_SECONDS": limits.timeout_seconds,
        "NEWS_FETCH_MAX_BYTES": limits.max_bytes,
        "NEWS_FETCH_MAX_REDIRECTS": limits.max_redirects,
        "NEWS_FETCH_MIN_DELAY_SECONDS": limits.min_delay_seconds,
        "NEWS_FETCH_MAX_RETRY_AFTER_SECONDS": limits.max_retry_after_seconds,
        "NEWS_ROBOTS_CACHE_SECONDS": limits.robots_cache_seconds,
    }


def _url(value: str, name: str, schemes: set[str]) -> str:
    try:
        parts = urlsplit(value)
        _ = parts.port
        if (
            parts.scheme not in schemes
            or not parts.hostname
            or any(char.isspace() for char in value)
        ):
            raise ValueError("invalid scheme or host")
    except ValueError as exc:
        raise ValueError(
            f"Invalid {name}. Set a URL with a host and valid port."
        ) from exc
    return value


def _public_url(value: str) -> str:
    parts = urlsplit(value)
    return parts._replace(
        netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment=""
    ).geturl()


def _number(
    env: Mapping[str, str], name: str, default: float, *, maximum: float | None = None
) -> float:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid {name} {raw!r}. Set a positive number.") from exc
    if not isfinite(value) or value <= 0 or (maximum is not None and value > maximum):
        raise ValueError(
            f"Invalid {name} {raw!r}. Set a positive finite number"
            + (f" no greater than {maximum}." if maximum is not None else ".")
        )
    return value


def _integer(
    env: Mapping[str, str], name: str, default: int, *, minimum: int = 1
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"Invalid {name} {raw!r}. Set an integer >= {minimum}."
        ) from exc
    if value < minimum:
        raise ValueError(f"Invalid {name} {raw!r}. Set an integer >= {minimum}.")
    return value


def _duration(env: Mapping[str, str], name: str, default: float) -> float:
    value = _number(env, name, default)
    try:
        timedelta(seconds=value)
    except OverflowError as exc:
        raise ValueError(
            f"Invalid {name}. Set a representable duration in seconds."
        ) from exc
    return value


def load_config(env: Mapping[str, str]) -> Config:
    level = env.get("NEWS_LOG_LEVEL", "INFO")
    if level not in LOG_LEVELS:
        choices = ", ".join(LOG_LEVELS)
        raise ValueError(
            f"Invalid NEWS_LOG_LEVEL {level!r}. "
            f"Set NEWS_LOG_LEVEL to one of {choices}, or unset it to use INFO."
        )
    user_agent = env.get(
        "NEWS_FETCH_USER_AGENT", "news-search/0.1 (+https://github.com/pascally)"
    )
    if (
        not user_agent
        or user_agent != user_agent.strip()
        or not user_agent.isascii()
        or not user_agent.isprintable()
    ):
        raise ValueError(
            "Invalid NEWS_FETCH_USER_AGENT. Set a nonempty printable ASCII header "
            "without leading or trailing whitespace."
        )
    defaults = FetchLimits()
    stalled_seconds = _duration(env, "NEWS_STALLED_SECONDS", 60)
    if stalled_seconds / 3 == 0:
        raise ValueError(
            "Invalid NEWS_STALLED_SECONDS. Increase it so the heartbeat interval is positive."
        )
    database_url = _url(
        env.get("NEWS_DATABASE_URL", "postgresql://news:news@localhost:5432/news"),
        "NEWS_DATABASE_URL",
        {"postgresql", "postgres"},
    )
    raw_endpoint = env.get("NEWS_OTLP_ENDPOINT", "")
    endpoint = (
        None
        if raw_endpoint == ""
        else _url(raw_endpoint, "NEWS_OTLP_ENDPOINT", {"http", "https"}).rstrip("/")
    )
    export_seconds = _number(
        env, "NEWS_TELEMETRY_EXPORT_SECONDS", 15, maximum=TIMEOUT_MAX
    )
    if export_seconds < 0.001:
        raise ValueError(
            "Invalid NEWS_TELEMETRY_EXPORT_SECONDS. Set at least 0.001 seconds."
        )
    return Config(
        log_level=level,
        fetch_user_agent=user_agent,
        extract_concurrency=_integer(env, "NEWS_EXTRACT_CONCURRENCY", 2),
        database_url=database_url,
        search_database_url=_url(
            env.get("NEWS_SEARCH_DATABASE_URL", database_url),
            "NEWS_SEARCH_DATABASE_URL",
            {"postgresql", "postgres"},
        ),
        search_concurrency=_integer(env, "NEWS_SEARCH_CONCURRENCY", 4),
        feed_urls=tuple(
            dict.fromkeys(
                _url(value.strip(), "NEWS_FEED_URLS", {"https", "http"})
                for value in env.get("NEWS_FEED_URLS", "").split(",")
                if value.strip()
            )
        ),
        poll_seconds=_number(env, "NEWS_POLL_SECONDS", 300),
        worker_concurrency=_integer(env, "NEWS_WORKER_CONCURRENCY", 8),
        db_timeout_seconds=_number(env, "NEWS_DB_TIMEOUT_SECONDS", 10),
        retry_attempts=_integer(env, "NEWS_RETRY_ATTEMPTS", 5),
        retry_base_seconds=_duration(env, "NEWS_RETRY_BASE_SECONDS", 5),
        retry_max_seconds=_duration(env, "NEWS_RETRY_MAX_SECONDS", 300),
        stalled_seconds=stalled_seconds,
        otlp_endpoint=endpoint,
        telemetry_export_seconds=export_seconds,
        model_dir=Path(env.get("NEWS_MODEL_DIR", "models/minilm")),
        embed_concurrency=_integer(env, "NEWS_EMBED_CONCURRENCY", 1),
        embed_threads=_integer(env, "NEWS_EMBED_THREADS", 1),
        fetch_limits=FetchLimits(
            per_site=_integer(env, "NEWS_FETCH_PER_SITE", defaults.per_site),
            total=_integer(env, "NEWS_FETCH_TOTAL", defaults.total),
            timeout_seconds=_number(
                env, "NEWS_FETCH_TIMEOUT_SECONDS", defaults.timeout_seconds
            ),
            max_bytes=_integer(env, "NEWS_FETCH_MAX_BYTES", defaults.max_bytes),
            max_redirects=_integer(
                env, "NEWS_FETCH_MAX_REDIRECTS", defaults.max_redirects, minimum=0
            ),
            min_delay_seconds=_number(
                env, "NEWS_FETCH_MIN_DELAY_SECONDS", defaults.min_delay_seconds
            ),
            max_retry_after_seconds=_number(
                env,
                "NEWS_FETCH_MAX_RETRY_AFTER_SECONDS",
                defaults.max_retry_after_seconds,
            ),
            robots_cache_seconds=_number(
                env,
                "NEWS_ROBOTS_CACHE_SECONDS",
                defaults.robots_cache_seconds,
                maximum=86400,
            ),
        ),
    )
