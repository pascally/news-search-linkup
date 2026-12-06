import asyncio
from collections.abc import Iterator
from contextvars import ContextVar
from threading import Event

import pytest
from fastembed import TextEmbedding

from news_search.wiring.embedding import build_embedder


@pytest.mark.parametrize(
    "vectors",
    [
        (),
        ((1.0,) * 384, (1.0,) * 384),
        ((1.0,),),
        ((0.0,) * 384,),
        ((float("nan"),) * 384,),
        ((float("inf"),) * 384,),
    ],
)
def test_invalid_model_output_is_rejected_at_the_embedder_boundary(
    monkeypatch: pytest.MonkeyPatch, vectors: tuple[tuple[float, ...], ...]
) -> None:
    def output(
        model: object, documents: list[str], **kwargs: object
    ) -> Iterator[tuple[float, ...]]:
        yield from vectors

    monkeypatch.setattr(TextEmbedding, "embed", output)
    embedder = build_embedder()
    with pytest.raises(ValueError):
        asyncio.run(embedder.embed(("An article",)))


def test_cancelled_lazy_embedding_keeps_its_slot_and_trace_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, following, release = Event(), Event(), Event()
    context: ContextVar[str] = ContextVar("embedding_context")

    def lazy(
        model: object, documents: list[str], **kwargs: object
    ) -> Iterator[tuple[float, ...]]:
        assert context.get() == "trace-context"
        if documents == ["held"]:
            entered.set()
            if not release.wait(2):
                raise RuntimeError("The event loop did not release embedding")
        else:
            following.set()
        yield (1.0,) + (0.0,) * 383

    monkeypatch.setattr(TextEmbedding, "embed", lazy)

    async def scenario() -> None:
        context.set("trace-context")
        embedder = build_embedder()
        held = asyncio.create_task(embedder.embed(("held",)))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            held.cancel()
            await asyncio.sleep(0)
            held.cancel()
            next_call = asyncio.create_task(embedder.embed(("next",)))
            assert not await asyncio.to_thread(following.wait, 0.05)
            assert not held.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await held
        assert len((await next_call)[0]) == 384

    asyncio.run(scenario())
