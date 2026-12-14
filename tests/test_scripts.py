"""The quality-gate scripts, run as subprocesses against small trees."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _run(script: str, root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), "--root", str(root)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def _tree(root: Path, files: dict[str, str]) -> Path:
    (root / "budgets").mkdir(parents=True)
    (root / "budgets" / "file_sizes.json").write_text(
        json.dumps({"max_lines": 3, "exceptions": {}})
    )
    (root / "budgets" / "debt_markers.json").write_text(json.dumps({"max_markers": 0}))
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_file_sizes_pass_and_fail(tmp_path: Path) -> None:
    ok = _tree(tmp_path / "ok", {"src/a.py": "x = 1\n"})
    assert _run("check_file_sizes.py", ok).returncode == 0
    big = _tree(tmp_path / "big", {"src/a.py": "x = 1\n" * 5})
    out = _run("check_file_sizes.py", big)
    assert out.returncode == 1
    assert "src/a.py: 5 lines (max 3)" in out.stdout


def test_debt_markers_are_reported_with_line(tmp_path: Path) -> None:
    marker = "TO" + "DO"
    root = _tree(tmp_path, {"src/a.py": f"x = 1\n# {marker}: later\n"})
    out = _run("check_debt_markers.py", root)
    assert out.returncode == 1
    assert f"src/a.py:2: {marker}" in out.stdout


def test_agents_md_validation(tmp_path: Path) -> None:
    repo_root = SCRIPTS.parent
    assert _run("validate_agents_md.py", repo_root).returncode == 0
    (tmp_path / "AGENTS.md").write_text("# AGENTS\n\n## Commands\n")
    (tmp_path / "CLAUDE.md").write_text("copy, not a link")
    out = _run("validate_agents_md.py", tmp_path)
    assert out.returncode == 1
    assert "CLAUDE.md must be a symlink" in out.stdout
    assert "missing the section: ## What this project is" in out.stdout
