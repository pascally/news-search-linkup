import pytest

from news_search.config import describe_config, load_config
from news_search.model import FetchLimits


def test_extraction_concurrency_is_configurable() -> None:
    assert load_config({}).extract_concurrency == 2
    config = load_config({"NEWS_EXTRACT_CONCURRENCY": "3"})
    assert config.extract_concurrency == 3
    assert describe_config(config)["NEWS_EXTRACT_CONCURRENCY"] == 3


@pytest.mark.parametrize("value", ["", "0", "-1", "1.5", "nan"])
def test_invalid_extraction_concurrency_fails(value: str) -> None:
    with pytest.raises(ValueError, match="NEWS_EXTRACT_CONCURRENCY"):
        load_config({"NEWS_EXTRACT_CONCURRENCY": value})


def test_default_user_agent_identifies_the_public_owner_profile() -> None:
    config = load_config({})
    expected = "news-search/0.1 (+https://github.com/pascally)"
    assert config.fetch_user_agent == expected
    assert describe_config(config)["NEWS_FETCH_USER_AGENT"] == expected


def test_telemetry_is_opt_in_for_host_processes_and_normalizes_the_endpoint() -> None:
    assert load_config({}).otlp_endpoint is None
    assert load_config({}).database_url == "postgresql://news:news@localhost:5432/news"
    config = load_config({"NEWS_OTLP_ENDPOINT": "http://localhost:4318/"})
    assert config.otlp_endpoint == "http://localhost:4318"
    assert describe_config(config)["NEWS_OTLP_ENDPOINT"] == "http://localhost:4318"


@pytest.mark.parametrize(
    "endpoint", ["bad", "ftp://localhost", "http://localhost:bad", "http://bad host"]
)
def test_invalid_telemetry_endpoint_has_a_remedy(endpoint: str) -> None:
    with pytest.raises(ValueError, match="NEWS_OTLP_ENDPOINT"):
        load_config({"NEWS_OTLP_ENDPOINT": endpoint})


def test_telemetry_export_interval_is_reported_and_configurable() -> None:
    assert load_config({}).telemetry_export_seconds == 15
    config = load_config({"NEWS_TELEMETRY_EXPORT_SECONDS": "1"})
    assert config.telemetry_export_seconds == 1
    assert describe_config(config)["NEWS_TELEMETRY_EXPORT_SECONDS"] == 1


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "bad", "5e-324", "1e100"])
def test_invalid_telemetry_export_interval_has_a_remedy(value: str) -> None:
    with pytest.raises(ValueError, match="NEWS_TELEMETRY_EXPORT_SECONDS"):
        load_config({"NEWS_TELEMETRY_EXPORT_SECONDS": value})


def test_fetch_user_agent_is_configurable() -> None:
    value = "review-bot/1.0 (+https://example.test/contact)"
    config = load_config({"NEWS_FETCH_USER_AGENT": value})
    assert config.fetch_user_agent == value
    assert describe_config(config)["NEWS_FETCH_USER_AGENT"] == value


@pytest.mark.parametrize("value", ["", " ", " leading", "trailing ", "a\r\nb", "bot/é"])
def test_invalid_user_agent_explains_the_setting(value: str) -> None:
    with pytest.raises(ValueError, match="NEWS_FETCH_USER_AGENT"):
        load_config({"NEWS_FETCH_USER_AGENT": value})


def test_fetch_defaults_match_the_accepted_provisional_limits() -> None:
    assert load_config({}).fetch_limits == FetchLimits(
        per_site=2,
        total=8,
        timeout_seconds=10,
        max_bytes=5242880,
        max_redirects=5,
        min_delay_seconds=1,
        max_retry_after_seconds=300,
        robots_cache_seconds=86400,
    )


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("NEWS_FETCH_PER_SITE", "per_site", 3),
        ("NEWS_FETCH_TOTAL", "total", 12),
        ("NEWS_FETCH_TIMEOUT_SECONDS", "timeout_seconds", 2.5),
        ("NEWS_FETCH_MAX_BYTES", "max_bytes", 1024),
        ("NEWS_FETCH_MAX_REDIRECTS", "max_redirects", 0),
        ("NEWS_FETCH_MIN_DELAY_SECONDS", "min_delay_seconds", 0.5),
        ("NEWS_FETCH_MAX_RETRY_AFTER_SECONDS", "max_retry_after_seconds", 60),
        ("NEWS_ROBOTS_CACHE_SECONDS", "robots_cache_seconds", 3600),
    ],
)
def test_each_fetch_limit_is_configurable(name: str, field: str, value: float) -> None:
    config = load_config({name: str(value)})
    expected = describe_config(load_config({}))
    expected[name] = value
    assert describe_config(config) == expected
    assert getattr(config.fetch_limits, field) == value


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEWS_FETCH_TOTAL", "0"),
        ("NEWS_FETCH_PER_SITE", "-1"),
        ("NEWS_FETCH_TOTAL", "1.5"),
        ("NEWS_FETCH_MAX_BYTES", "0"),
        ("NEWS_FETCH_MAX_REDIRECTS", "-1"),
        ("NEWS_FETCH_TIMEOUT_SECONDS", "0"),
        ("NEWS_FETCH_TIMEOUT_SECONDS", "nan"),
        ("NEWS_FETCH_MIN_DELAY_SECONDS", "inf"),
        ("NEWS_FETCH_MAX_RETRY_AFTER_SECONDS", "bad"),
        ("NEWS_ROBOTS_CACHE_SECONDS", "86401"),
        ("NEWS_ROBOTS_CACHE_SECONDS", ""),
    ],
)
def test_invalid_fetch_limits_explain_the_setting(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        load_config({name: value})


def test_worker_settings_are_configurable() -> None:
    config = load_config(
        {
            "NEWS_DATABASE_URL": "postgresql://u:p@localhost/db",
            "NEWS_FEED_URLS": "https://one.test/rss,https://two.test/atom",
            "NEWS_POLL_SECONDS": "60",
            "NEWS_WORKER_CONCURRENCY": "3",
            "NEWS_DB_TIMEOUT_SECONDS": "4",
        }
    )
    assert config.database_url == "postgresql://u:p@localhost/db"
    assert config.search_database_url == config.database_url
    assert config.feed_urls == ("https://one.test/rss", "https://two.test/atom")
    assert (
        config.poll_seconds,
        config.worker_concurrency,
        config.db_timeout_seconds,
    ) == (60, 3, 4)
    assert "p@" not in str(describe_config(config))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEWS_DATABASE_URL", ""),
        ("NEWS_DATABASE_URL", "sqlite:///db"),
        ("NEWS_FEED_URLS", "bad"),
        ("NEWS_FEED_URLS", "https://x.test:bad/feed"),
        ("NEWS_POLL_SECONDS", "0"),
        ("NEWS_WORKER_CONCURRENCY", "0"),
        ("NEWS_DB_TIMEOUT_SECONDS", "nan"),
    ],
)
def test_bad_worker_settings_explain_the_remedy(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        load_config({name: value})


def test_configuration_report_hides_libpq_query_credentials() -> None:
    config = load_config(
        {
            "NEWS_DATABASE_URL": "postgresql://localhost/news?user=reader&password=example-test-secret#private"
        }
    )
    report = describe_config(config)
    assert report["NEWS_DATABASE_URL"] == "postgresql://localhost/news"
    assert report["NEWS_SEARCH_DATABASE_URL"] == "postgresql://localhost/news"
    assert "example-test-secret" not in str(report)


def test_reliability_settings_are_configurable() -> None:
    defaults = load_config({})
    assert (
        defaults.retry_attempts,
        defaults.retry_base_seconds,
        defaults.retry_max_seconds,
        defaults.stalled_seconds,
    ) == (5, 5, 300, 60)
    config = load_config(
        {
            "NEWS_RETRY_ATTEMPTS": "2",
            "NEWS_RETRY_BASE_SECONDS": "0.5",
            "NEWS_RETRY_MAX_SECONDS": "10",
            "NEWS_STALLED_SECONDS": "3",
        }
    )
    assert (
        config.retry_attempts,
        config.retry_base_seconds,
        config.retry_max_seconds,
        config.stalled_seconds,
    ) == (2, 0.5, 10, 3)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEWS_RETRY_ATTEMPTS", "0"),
        ("NEWS_RETRY_BASE_SECONDS", "nan"),
        ("NEWS_RETRY_MAX_SECONDS", "-1"),
        ("NEWS_STALLED_SECONDS", "0"),
    ],
)
def test_bad_reliability_settings_have_a_remedy(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        load_config({name: value})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEWS_RETRY_BASE_SECONDS", "1e308"),
        ("NEWS_RETRY_MAX_SECONDS", "1e308"),
        ("NEWS_STALLED_SECONDS", "5e-324"),
    ],
)
def test_unrepresentable_reliability_durations_fail_at_config_load(
    name: str, value: str
) -> None:
    with pytest.raises(ValueError, match=name):
        load_config({name: value})
