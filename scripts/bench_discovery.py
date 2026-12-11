"""Run the initial RSS polls before the benchmark worker claims fetch jobs."""

import asyncio
import os

from news_search.config import Config, load_config
from news_search.wiring.doctor import setup_logging
from news_search.wiring.worker import open_worker


async def discover(config: Config) -> None:
    async with open_worker(config) as app:
        await app.run_worker_async(queues=["feed_poll"], wait=False)


if __name__ == "__main__":
    config = load_config(os.environ)
    setup_logging(config.log_level)
    asyncio.run(discover(config))
