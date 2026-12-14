"""Fail if debt markers exceed budgets/debt_markers.json (zero by default).

Unfinished work belongs in the issue tracker, not in comments the next agent
run will read as instructions.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

SCANNED = ("src", "tests", "scripts")
MARKERS = ("TO" + "DO", "FIX" + "ME", "HA" + "CK", "X" + "XX")
PATTERN = re.compile(r"\b(" + "|".join(MARKERS) + r")\b")


def find_markers(root: Path) -> list[str]:
    found = []
    for folder in SCANNED:
        for path in sorted((root / folder).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                for match in PATTERN.finditer(line):
                    found.append(f"{path.relative_to(root).as_posix()}:{number}: {match.group(1)}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    budget = int(
        json.loads((args.root / "budgets" / "debt_markers.json").read_text())["max_markers"]
    )
    found = find_markers(args.root)
    for line in found:
        print(line)
    if len(found) > budget:
        print(f"{len(found)} debt markers (budget {budget})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
