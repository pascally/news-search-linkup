"""Exercise native indexing jobs before vector writes and before acknowledgement."""

import asyncio
import os

from news_search.config import load_config
from news_search.wiring.doctor import setup_logging
from scripts.replay_ingestion import main

if __name__ == "__main__":
    setup_logging(load_config(os.environ).log_level)
    asyncio.run(main(indexing=True))
