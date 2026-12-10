"""Run these promises against each index implementation using a seeded article."""

from news_search.index.contract import Index


async def check_index(index: Index, article_id: int, expected_hash: str) -> None:
    assert await index.search_words("RUNNING satellite", limit=10) == (article_id,)
    assert await index.search_words("missingword", limit=10) == ()
    vector = (1.0,) + (0.0,) * 383
    assert not await index.write_embedding(article_id, "outdated-hash", vector)
    assert await index.write_embedding(article_id, expected_hash, vector)
    assert not await index.write_embedding(article_id, expected_hash, vector)
    assert await index.search_vectors(vector, limit=1) == (article_id,)


async def check_ranked_lists(
    index: Index, ids: tuple[int, int, int], expected_hash: str
) -> None:
    vectors = (
        (1.0, 0.0) + (0.0,) * 382,
        (0.8, 0.6) + (0.0,) * 382,
        (0.0, 1.0) + (0.0,) * 382,
    )
    for article_id, vector in zip(ids, vectors, strict=True):
        assert await index.write_embedding(article_id, expected_hash, vector)
    assert await index.search_words("weather", limit=3) == (ids[1], ids[0], ids[2])
    assert await index.search_words("weather", limit=2) == (ids[1], ids[0])
    assert await index.search_words("the WEATHER sky sky", limit=3) == (ids[0],)
    assert await index.search_words("sky clouds clouds", limit=2) == ()
    assert await index.search_words('"weather sky"', limit=3) == (ids[0],)
    assert await index.search_words("the and ?!", limit=3) == ()
    assert await index.search_vectors(vectors[0], limit=3) == ids
    assert await index.search_vectors(vectors[0], limit=2) == ids[:2]
