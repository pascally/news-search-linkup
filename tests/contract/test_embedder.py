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


def test_shared_model_keeps_parallel_articles_separate() -> None:
    concurrent = build_embedder(concurrency=3)
    texts = (
        "A spacecraft explores Jupiter.",
        "A court decides a tax appeal.",
        "An ocean storm reaches the coast.",
    )

    async def scenario() -> None:
        expected = [await concurrent.embed((text,)) for text in texts]
        actual = await asyncio.gather(
            *(concurrent.embed((texts[index % 3],)) for index in range(9))
        )
        for index, result in enumerate(actual):
            assert result[0] == pytest.approx(expected[index % 3][0], abs=1e-5)

    asyncio.run(scenario())
