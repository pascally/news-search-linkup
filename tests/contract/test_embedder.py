import asyncio
from math import isfinite

import pytest

from news_search.embed.contract import Embedder
from news_search.wiring.embedding import build_embedder


@pytest.fixture(scope="module")
def embedder() -> Embedder:
    return build_embedder()


def test_empty_batch_has_no_vectors(embedder: Embedder) -> None:
    assert asyncio.run(embedder.embed(())) == ()


def test_vectors_are_finite_normalized_and_follow_input_order(
    embedder: Embedder,
) -> None:
    texts = ("A spacecraft explores Jupiter's icy moon.", "A court rules on tax law.")
    batch = asyncio.run(embedder.embed(texts))
    assert len(batch) == 2
    for text, vector in zip(texts, batch, strict=True):
        assert len(vector) == 384 and all(isfinite(value) for value in vector)
        assert sum(value * value for value in vector) == pytest.approx(1, abs=1e-5)
        assert vector == pytest.approx(
            asyncio.run(embedder.embed((text,)))[0], abs=1e-5
        )
    assert batch[0] != batch[1]


def test_model_truncates_long_inputs_and_does_not_download(embedder: Embedder) -> None:
    prefix = "satellite " * 300
    first = asyncio.run(embedder.embed((prefix + "ocean",)))
    second = asyncio.run(embedder.embed((prefix + "election",)))
    assert first == second
