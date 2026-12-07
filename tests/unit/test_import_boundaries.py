"""Imports point one way. Each new stage folder adds its rule here (see AGENTS.md)."""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src/news_search"

# Folder → news_search modules it may import. A folder absent here has no rule yet.
ALLOWED = {
    "cli": {"cli", "config", "wiring", "api.app", "model"},
    "api": {"config", "model", "wiring"},
    "query": {"model"},
    "rank": set(),
    "collect": {"model", "collect.contract", "threads", "urls"},
    "process": {"model", "process.canonical_url", "process.dedup", "urls"},
    "storage": {"model", "storage"},
    "embed": {"model", "embed.contract", "threads"},
    "index": {"model", "index.contract"},
    "pipelines": {
        "model",
        "storage",
        "collect.contract",
        "embed.contract",
        "index.contract",
        "query.parse",
        "rank.fusion",
        "telemetry",
    },
    "wiring": {
        "wiring",
        "collect",
        "config",
        "model",
        "process",
        "storage",
        "pipelines",
        "query.parse",
        "telemetry",
        "embed",
        "index",
        "threads",
    },
}


def imports(source: Path) -> Iterator[str]:
    package = ".".join(("news_search", *source.relative_to(ROOT).parts[:-1]))
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = resolve_name("." * node.level + (node.module or ""), package)
            yield name
            yield from (f"{name}.{alias.name}" for alias in node.names)


def test_imports_point_one_way() -> None:
    for folder, allowed in ALLOWED.items():
        for source in (ROOT / folder).rglob("*.py"):
            for name in imports(source):
                parts = name.split(".")
                if parts[0] == "news_search" and len(parts) > 1:
                    module = ".".join(parts[1:])
                    assert any(
                        module == prefix or module.startswith(prefix + ".")
                        for prefix in allowed
                    ), f"{source.name} imports {name}"


def test_shared_model_has_no_project_dependencies() -> None:
    for name in imports(ROOT / "model.py"):
        assert not name.startswith("news_search"), f"model.py imports {name}"


def test_opentelemetry_stays_in_telemetry_and_pipelines() -> None:
    for source in ROOT.rglob("*.py"):
        if (
            source.name == "telemetry.py"
            or source.relative_to(ROOT).parts[0] == "pipelines"
        ):
            continue
        assert not any(name.startswith("opentelemetry") for name in imports(source)), (
            source
        )


def test_processing_does_not_depend_on_feed_context() -> None:
    for source in (ROOT / "process").rglob("*.py"):
        for name in imports(source):
            assert name not in {
                "news_search.model.FeedItem",
                "news_search.model.Article",
            }, f"{source} imports {name}"


def test_only_wiring_imports_source_implementations() -> None:
    for source in ROOT.rglob("*.py"):
        if source.relative_to(ROOT).parts[0] == "wiring":
            continue
        for name in imports(source):
            assert name not in {
                "news_search.collect.rss",
                "news_search.collect.http_fetcher",
                "news_search.embed.local",
                "news_search.index.postgres",
            }, f"{source} imports {name}"
