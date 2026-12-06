import asyncio
from collections.abc import Callable


async def run_in_thread[T](limit: asyncio.Semaphore, call: Callable[[], T]) -> T:
    async with limit:
        work = asyncio.create_task(asyncio.to_thread(call))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # Cancellation cannot stop the thread. Keep its permit until it exits.
            finished = asyncio.gather(work, return_exceptions=True)
            while not finished.done():
                try:
                    await asyncio.shield(finished)
                except asyncio.CancelledError:
                    continue
            raise
