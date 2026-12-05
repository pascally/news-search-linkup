"""Imports point one way. Each new stage folder adds its rule here (see AGENTS.md)."""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src/news_search"

# Folder → news_search modules it may import. A folder absent here has no rule yet.
ALLOWED = {
    "cli": {"cli", "config", "wiring"},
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
                    assert parts[1] in allowed, f"{source.name} imports {name}"
