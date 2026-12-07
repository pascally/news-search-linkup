import json
import os
import subprocess
import sys
from importlib.metadata import version

import pytest


def test_doctor_can_diagnose_database_without_inference_or_exporter_libraries() -> None:
    script = """
import importlib.abc
import os
import sys
class Unavailable(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'numpy', 'fastembed', 'onnxruntime'} or fullname.startswith(('opentelemetry.sdk', 'opentelemetry.exporter')):
            raise ImportError('Inference/exporter library is unavailable')
sys.meta_path.insert(0, Unavailable())
os.environ['NEWS_DATABASE_URL'] = 'postgresql://news:news@127.0.0.1:1/news'
from news_search.cli import main
sys.argv = ['news', 'doctor']
raise SystemExit(main())
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 1
    database = json.loads(result.stdout)["services"]["database"]
    assert database["ok"] is False
    assert "news migrate" in database["remedy"]


def run_doctor(
    level: str | None, *, user_agent: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for name in list(env):
        if name.startswith(("NEWS_FETCH_", "NEWS_ROBOTS_", "NEWS_EXTRACT_")):
            env.pop(name)
    env.pop("NEWS_LOG_LEVEL", None)
    env.pop("NEWS_OTLP_ENDPOINT", None)
    env.pop("NEWS_TELEMETRY_EXPORT_SECONDS", None)
    env["NEWS_DATABASE_URL"] = "postgresql://news:news@127.0.0.1:1/news"
    env.pop("NEWS_SEARCH_DATABASE_URL", None)
    env.pop("NEWS_SEARCH_CONCURRENCY", None)
    if level is not None:
        env["NEWS_LOG_LEVEL"] = level
    if user_agent is not None:
        env["NEWS_FETCH_USER_AGENT"] = user_agent
    return subprocess.run(
        ["news", "doctor"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        (None, "INFO"),
        ("CRITICAL", "CRITICAL"),
        ("DEBUG", "DEBUG"),
        ("ERROR", "ERROR"),
        ("INFO", "INFO"),
        ("WARNING", "WARNING"),
    ],
)
def test_doctor_reports_loaded_configuration(level: str | None, expected: str) -> None:
    result = run_doctor(level)

    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout) == {
        "version": version("news-search"),
        "config": {
            "NEWS_LOG_LEVEL": expected,
            "NEWS_EXTRACT_CONCURRENCY": 2,
            "NEWS_MODEL_DIR": "models/minilm",
            "NEWS_EMBED_CONCURRENCY": 1,
            "NEWS_EMBED_THREADS": 1,
            "NEWS_SEARCH_CONCURRENCY": 4,
            "NEWS_DATABASE_URL": "postgresql://127.0.0.1:1/news",
            "NEWS_SEARCH_DATABASE_URL": "postgresql://127.0.0.1:1/news",
            "NEWS_FEED_URLS": "",
            "NEWS_POLL_SECONDS": 300,
            "NEWS_WORKER_CONCURRENCY": 8,
            "NEWS_DB_TIMEOUT_SECONDS": 10,
            "NEWS_RETRY_ATTEMPTS": 5,
            "NEWS_RETRY_BASE_SECONDS": 5,
            "NEWS_RETRY_MAX_SECONDS": 300,
            "NEWS_STALLED_SECONDS": 60,
            "NEWS_OTLP_ENDPOINT": "",
            "NEWS_TELEMETRY_EXPORT_SECONDS": 15,
            "NEWS_FETCH_USER_AGENT": "news-search/0.1 (+https://github.com/pascally)",
            "NEWS_FETCH_PER_SITE": 2,
            "NEWS_FETCH_TOTAL": 8,
            "NEWS_FETCH_TIMEOUT_SECONDS": 10,
            "NEWS_FETCH_MAX_BYTES": 5242880,
            "NEWS_FETCH_MAX_REDIRECTS": 5,
            "NEWS_FETCH_MIN_DELAY_SECONDS": 1,
            "NEWS_FETCH_MAX_RETRY_AFTER_SECONDS": 300,
            "NEWS_ROBOTS_CACHE_SECONDS": 86400,
        },
        "services": {
            "database": {
                "ok": False,
                "remedy": "Start docker compose up, then run news migrate. Database schema unavailable. Check NEWS_DATABASE_URL and run news migrate.",
            }
        },
    }


def test_doctor_reports_the_configured_user_agent() -> None:
    value = "review-bot/1.0 (+https://example.test/contact)"
    result = run_doctor(None, user_agent=value)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["config"]["NEWS_FETCH_USER_AGENT"] == value


def test_doctor_rejects_an_invalid_user_agent_with_a_remedy() -> None:
    result = run_doctor(None, user_agent="")
    assert result.returncode != 0
    message = json.loads(result.stdout)["error"]
    assert "NEWS_FETCH_USER_AGENT" in message
    assert "Set" in message


@pytest.mark.parametrize("level", ["INVALID", ""])
def test_doctor_explains_how_to_fix_invalid_configuration(level: str) -> None:
    result = run_doctor(level)

    assert result.returncode != 0
    payload: dict[str, str] = json.loads(result.stdout)
    message = payload["error"]
    assert "NEWS_LOG_LEVEL" in message
    assert repr(level) in message
    assert "set" in message.lower() and "INFO" in message
