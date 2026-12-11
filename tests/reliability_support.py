import asyncio
from collections.abc import Callable, Coroutine
from typing import cast

from procrastinate import App
from procrastinate.worker import Worker


async def consume_until(app: App, condition: Callable[[], bool]) -> None:
    worker = Worker(
        app=app,
        queues=["feed_poll", "article_ingestion", "maintenance"],
        concurrency=2,
        install_signal_handlers=False,
        fetch_job_polling_interval=0.01,
        worker_middleware=app.worker_defaults.get("worker_middleware", []),
    )
    run = cast(Callable[[], Coroutine[object, object, None]], worker.run)
    stop = cast(Callable[[], None], worker.stop)
    running = asyncio.create_task(run())
    try:
        async with asyncio.timeout(5):
            while True:
                if await asyncio.to_thread(condition):
                    break
                await asyncio.sleep(0.01)
    finally:
        stop()
        await running
