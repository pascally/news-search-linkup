import os
from pathlib import Path

from news_search.wiring.embedding import prepare_assets

if __name__ == "__main__":
    prepare_assets(Path(os.environ.get("NEWS_MODEL_DIR", "models/minilm")))
