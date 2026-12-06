"""Open Procrastinate's native administration shell without a global client."""

import asyncio
import logging
import os
import sys

from news_search.config import load_config
from news_search.wiring.admin import run_shell

if __name__ == "__main__":
    config = load_config(os.environ)
    logging.basicConfig(level=config.log_level)
    asyncio.run(run_shell(config, sys.argv[1:]))
