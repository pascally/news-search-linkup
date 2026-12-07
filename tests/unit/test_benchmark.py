from pytest import approx, raises

from news_search.wiring.bench_search import histogram_delta, percentile
from news_search.wiring.benchmark import projected_finish
from scripts.serve_corpus import released_articles


def test_two_minute_forecast_reserves_recovery_and_steady_phase() -> None:
    assert (
        projected_finish(elapsed=180, observed_for=120, indexed=0, expected=100_000)
        is None
    )
    assert projected_finish(
        elapsed=180, observed_for=120, indexed=6_000, expected=100_000
    ) == approx(3020)
    assert projected_finish(
        elapsed=180, observed_for=120, indexed=2_400, expected=100_000
    ) == approx(6020)


def test_steady_feed_releases_at_day_target_without_exceeding_corpus() -> None:
    assert [released_articles(t, 1000) for t in (-0.1, 0, 0.8, 0.864, 60)] == [
        0,
        1,
        1,
        2,
        70,
    ]
    assert released_articles(1200, 1000) == 1000


def test_server_percentiles_use_only_the_hold_after_warmup() -> None:
    warmup = {0.05: 2, 0.1: 4, 0.2: 5, float("inf"): 5}
    after = {0.05: 52, 0.1: 94, 0.2: 105, float("inf"): 105}
    window = histogram_delta(warmup, after, expected=100)
    assert percentile(window, 0.5) == approx(0.05)
    assert percentile(window, 0.95) == approx(0.15)
    with raises(ValueError, match="99 successful requests"):
        histogram_delta(warmup, after, expected=99)
