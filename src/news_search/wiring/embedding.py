from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from news_search.embed.contract import Embedder

if TYPE_CHECKING:
    from news_search.index.postgres import PostgresIndex

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DIMENSION = 384
REVISION = "d13954661f83248295ba75c1ed411eef3b7b936e"
FILES = {
    "config.json": "1b4d8e2a3988377ed8b519a31d8d31025a25f1c5f8606998e8014111438efcd7",
    "model.onnx": "bbd7b466f6d58e646fdc2bd5fd67b2f5e93c0b687011bd4548c420f7bd46f0c5",
    "special_tokens_map.json": "5d5b662e421ea9fac075174bb0688ee0d9431699900b90662acd44b2a350503a",
    "tokenizer.json": "851ca67100d372ca3ae031a6abd168f53489eebfd7d89523f35c5c9b4d372c3c",
    "tokenizer_config.json": "abda01c8c14c5151ae498aceb30db406d6b91242c394fd88d3b6fd5a63a101e6",
    "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
}


def check_assets(path: Path) -> None:
    for name, expected in FILES.items():
        try:
            with (path / name).open("rb") as asset:
                actual = file_digest(asset, "sha256").hexdigest()
        except OSError as exc:
            raise RuntimeError(
                f"Missing model asset {path / name}. Run make setup."
            ) from exc
        if actual != expected:
            raise RuntimeError(
                f"Changed model asset {path / name}. Run make setup to restore pinned files."
            )


def prepare_assets(path: Path) -> None:
    import httpx

    path.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        for name, expected in FILES.items():
            target = path / name
            if target.exists():
                with target.open("rb") as asset:
                    if file_digest(asset, "sha256").hexdigest() == expected:
                        continue
            with NamedTemporaryFile(dir=path, delete=False) as pending:
                temporary = Path(pending.name)
                try:
                    # Qdrant hosts the ONNX export of sentence-transformers/all-MiniLM-L6-v2.
                    url = f"https://huggingface.co/Qdrant/all-MiniLM-L6-v2-onnx/resolve/{REVISION}/{name}"
                    with client.stream("GET", url) as response:
                        response.raise_for_status()
                        for block in response.iter_bytes(65536):
                            pending.write(block)
                    pending.flush()
                    with temporary.open("rb") as asset:
                        if file_digest(asset, "sha256").hexdigest() != expected:
                            raise RuntimeError(f"Model checksum failed for {name}")
                    temporary.chmod(0o644)
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)


def build_embedder(
    path: Path = Path("models/minilm"), *, threads: int = 1, concurrency: int = 1
) -> Embedder:
    from news_search.embed.local import LocalEmbedder

    check_assets(path)
    return LocalEmbedder(
        path, model=MODEL, dimension=DIMENSION, threads=threads, concurrency=concurrency
    )


def build_index(
    pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]],
) -> PostgresIndex:
    from news_search.index.postgres import PostgresIndex

    return PostgresIndex(pool, model=MODEL, dimension=DIMENSION)
