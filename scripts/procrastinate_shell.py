"""Open Procrastinate's native administration shell without a global client."""

import asyncio
import os
import sys

from news_search.config import load_config
from news_search.wiring.admin import run_shell
from news_search.wiring.doctor import setup_logging

if __name__ == "__main__":
    config = load_config(os.environ)
    setup_logging(config.log_level)
    asyncio.run(run_shell(config, sys.argv[1:]))
