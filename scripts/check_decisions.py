"""Check docs/decisions.tsv: six non-empty cells per row, and evidence that resolves."""

import re
import sys
from pathlib import Path

LOG = Path("docs/decisions.tsv")
HEADER = ["ts", "phase", "decision", "why", "evidence", "result"]
REMOTE_EVIDENCE = re.compile(r"https://\S+|PR [1-9][0-9]*|commit [0-9a-f]{7,40}")


def row_error(cells: list[str]) -> str | None:
    if len(cells) != len(HEADER):
        return f"expected {len(HEADER)} columns, got {len(cells)}"
    for column, cell in zip(HEADER, cells, strict=True):
        if not cell.strip():
            return f"{column} is blank"
    evidence = cells[4]
    if REMOTE_EVIDENCE.fullmatch(evidence) or Path(evidence).is_file():
        return None
    return (
        f"evidence is not a file, PR <number>, commit <sha> or https link: {evidence}"
    )


def main() -> int:
    lines = LOG.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].split("\t") != HEADER:
        print(f"{LOG}:1: expected header {' '.join(HEADER)}", file=sys.stderr)
        return 1
    errors = [
        f"{LOG}:{number}: {error}"
        for number, line in enumerate(lines[1:], start=2)
        if (error := row_error(line.split("\t")))
    ]
    print(
        "\n".join(errors) or f"{LOG}: valid", file=sys.stderr if errors else sys.stdout
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
