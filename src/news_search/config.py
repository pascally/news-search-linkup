from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite

from news_search.model import FetchLimits

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class Config:
    log_level: str
    fetch_user_agent: str
    fetch: FetchLimits
    extract_concurrency: int


def describe_config(config: Config) -> dict[str, str | int | float]:
    limits = config.fetch
    return {
        "NEWS_LOG_LEVEL": config.log_level,
        "NEWS_EXTRACT_CONCURRENCY": config.extract_concurrency,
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
    return Config(
        log_level=level,
        fetch_user_agent=user_agent,
        extract_concurrency=_integer(env, "NEWS_EXTRACT_CONCURRENCY", 2),
        fetch=FetchLimits(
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
