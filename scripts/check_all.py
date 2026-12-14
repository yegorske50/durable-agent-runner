"""The quality gate: nine checks, one line each, full logs in .check-logs/.

Run with ``uv run python scripts/check_all.py``. Every check runs even if an
earlier one fails, so one run shows everything that is wrong. Exit code 1 if
any check failed. CI and the pre-commit hook run exactly this script.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / ".check-logs"
PY = sys.executable


def coverage_floor() -> int:
    return int(json.loads((ROOT / "budgets" / "coverage.json").read_text())["min_percent"])


def gates() -> list[tuple[str, list[str]]]:
    return [
        ("ruff_check", [PY, "-m", "ruff", "check", "."]),
        ("ruff_format", [PY, "-m", "ruff", "format", "--check", "."]),
        ("mypy", [PY, "-m", "mypy", "--strict", "src"]),
        (
            "tests",
            [
                PY, "-m", "pytest", "-q", "-m", "not docker",
                "--cov=durable_agent_runner", f"--cov-fail-under={coverage_floor()}",
            ],
        ),
        ("file_sizes", [PY, "scripts/check_file_sizes.py"]),
        ("debt_markers", [PY, "scripts/check_debt_markers.py"]),
        (
            "duplicates",
            [
                PY, "-m", "pylint", "--disable=all", "--enable=duplicate-code",
                "--min-similarity-lines=8", "src",
            ],
        ),
        ("deps", [PY, "-m", "deptry", "src"]),
        ("agents_md", [PY, "scripts/validate_agents_md.py"]),
    ]  # fmt: skip


def main() -> int:
    LOGS.mkdir(exist_ok=True)
    passed = 0
    checks = gates()
    for name, argv in checks:
        proc = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, check=False)
        (LOGS / f"{name}.log").write_text(proc.stdout + proc.stderr)
        if proc.returncode == 0:
            passed += 1
            print(f"PASS {name}")
        else:
            print(f"FAIL {name} (see .check-logs/{name}.log)")
    print(f"{passed}/{len(checks)} checks passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
