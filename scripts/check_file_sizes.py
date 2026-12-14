"""Fail if any Python file grows past the line budget in budgets/file_sizes.json.

Small files keep each module reviewable, which matters most when an agent
wrote the code. Budgets only ever get stricter.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

SCANNED = ("src", "tests", "scripts")


def violations(root: Path) -> list[str]:
    budget = json.loads((root / "budgets" / "file_sizes.json").read_text())
    limit, exceptions = int(budget["max_lines"]), budget.get("exceptions", {})
    found = []
    for folder in SCANNED:
        for path in sorted((root / folder).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            allowed = int(exceptions.get(rel, limit))
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if lines > allowed:
                found.append(f"{rel}: {lines} lines (max {allowed})")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    found = violations(args.root)
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
