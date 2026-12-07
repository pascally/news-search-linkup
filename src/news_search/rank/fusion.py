from fractions import Fraction


def fuse(
    words: tuple[int, ...], vectors: tuple[int, ...], *, limit: int, rank_constant: int
) -> tuple[int, ...]:
    # Keep mathematical ties exact so article ID decides their order.
    scores: dict[int, Fraction] = {}
    for ranked in (words, vectors):
        for position, article_id in enumerate(ranked, start=1):
            scores[article_id] = scores.get(article_id, Fraction(0)) + Fraction(
                1, rank_constant + position
            )
    return tuple(
        sorted(scores, key=lambda article_id: (-scores[article_id], article_id))[:limit]
    )
