from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial

from fastapi import FastAPI, HTTPException

from news_search.config import Config
from news_search.model import InvalidQuery
from news_search.wiring.search import Result, SearchCall, open_search, result_fields


def create_app(
    resources: Callable[[], AbstractAsyncContextManager[SearchCall]],
    *,
    concurrency: int,
) -> FastAPI:
    search: SearchCall
    active = 0

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal search
        async with resources() as search:
            yield

    app = FastAPI(lifespan=lifespan)

    @app.get("/search")
    async def get_search(q: str | None = None) -> list[Result]:
        nonlocal active
        if active >= concurrency:
            raise HTTPException(503, "Search is busy.")
        active += 1
        try:
            return result_fields(await search(q))
        except InvalidQuery as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(500, "Search failed.") from exc
        finally:
            active -= 1

    return app


def serve(config: Config, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(
        create_app(partial(open_search, config), concurrency=config.search_concurrency),
        host=host,
        port=port,
        workers=1,
        log_config=None,
        access_log=False,
    )
