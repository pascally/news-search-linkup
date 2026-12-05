from collections.abc import Mapping
from dataclasses import dataclass

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class Config:
    log_level: str


def load_config(env: Mapping[str, str]) -> Config:
    level = env.get("NEWS_LOG_LEVEL", "INFO")
    if level not in LOG_LEVELS:
        choices = ", ".join(LOG_LEVELS)
        raise ValueError(
            f"Invalid NEWS_LOG_LEVEL {level!r}. "
            f"Set NEWS_LOG_LEVEL to one of {choices}, or unset it to use INFO."
        )
    return Config(log_level=level)
