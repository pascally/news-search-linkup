import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_decisions.py"
HEADER = "ts\tphase\tdecision\twhy\tevidence\tresult\n"


def check(tmp_path: Path, row: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/decisions.tsv").write_text(HEADER + row + "\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").touch()
    return subprocess.run(
        [sys.executable, SCRIPT], cwd=tmp_path, capture_output=True, text=True
    )


@pytest.mark.parametrize("evidence", ["AGENTS.md", "PR 12", "https://example.com/x"])
def test_accepts_a_complete_row(tmp_path: Path, evidence: str) -> None:
    result = check(
        tmp_path, f"2026-12-05T00:00:00Z\tScope\tText only\tWhy\t{evidence}\tdecided"
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("row", "error"),
    [
        (
            "2026-12-05T00:00:00Z\tScope\tText only\t\tAGENTS.md\tdecided",
            "why is blank",
        ),
        (
            "2026-12-05T00:00:00Z\tScope\tText only\tWhy\tAGENTS.md",
            "expected 6 columns",
        ),
        (
            "2026-12-05T00:00:00Z\tScope\tText only\tWhy\tmissing.md\tdecided",
            "evidence is not",
        ),
        ("2026-12-05T00:00:00Z\tScope\tText only\tWhy\t.\tdecided", "evidence is not"),
    ],
)
def test_reports_an_incomplete_row(tmp_path: Path, row: str, error: str) -> None:
    result = check(tmp_path, row)

    assert result.returncode == 1
    assert "docs/decisions.tsv:2:" in result.stderr
    assert error in result.stderr
