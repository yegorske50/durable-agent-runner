"""Fail unless AGENTS.md has its required sections and CLAUDE.md links to it.

AGENTS.md is the instruction file coding agents read before touching this repo.
Keeping its structure fixed means every agent run gets the same rules.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

REQUIRED = (
    "What this project is",
    "Commands",
    "Quality gate",
    "Architecture",
    "Conventions",
    "Testing rules",
    "Git rules",
)


def problems(root: Path) -> list[str]:
    agents, claude = root / "AGENTS.md", root / "CLAUDE.md"
    if not agents.is_file():
        return ["AGENTS.md is missing"]
    found = []
    if not claude.is_symlink() or claude.readlink().as_posix() != "AGENTS.md":
        found.append("CLAUDE.md must be a symlink to AGENTS.md")
    headings = re.findall(r"^## (.+)$", agents.read_text(encoding="utf-8"), flags=re.MULTILINE)
    positions = []
    for name in REQUIRED:
        if name not in headings:
            found.append(f"AGENTS.md is missing the section: ## {name}")
        else:
            positions.append(headings.index(name))
    if positions != sorted(positions):
        found.append("AGENTS.md sections are out of order: " + ", ".join(REQUIRED))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    found = problems(args.root)
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
