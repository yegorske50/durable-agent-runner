"""The seeds wrapper, against the real ``sd`` CLI in a real git repository."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from durable_agent_runner import seeds

from .conftest import git, sd


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git("init", "--quiet", cwd=path)
    subprocess.run(["sd", "init"], cwd=path, check=True, capture_output=True)
    return path


def _create(repo: Path, title: str, priority: int = 2) -> str:
    created = sd("create", "--title", title, "--labels", "p", "--priority", str(priority), cwd=repo)
    return str(created["id"])


def test_picks_highest_priority_then_oldest(repo: Path) -> None:
    _create(repo, "older, low priority", priority=3)
    _create(repo, "older")
    _create(repo, "newer")
    step = seeds.next_step(repo, "p")
    assert step is not None and step.title == "older"
    assert step.task == "older"


def test_skips_blocked_and_closed_issues(repo: Path) -> None:
    first = _create(repo, "first")
    second = _create(repo, "second")
    sd("dep", "add", first, second, cwd=repo)
    step = seeds.next_step(repo, "p")
    assert step is not None and step.title == "second"
    seeds.close(repo, second, "done")
    step = seeds.next_step(repo, "p")
    assert step is not None and step.title == "first"
    seeds.close(repo, first, "done")
    assert seeds.next_step(repo, "p") is None
    assert seeds.open_count(repo, "p") == 0


def test_counts_open_issues_even_when_blocked(repo: Path) -> None:
    first = _create(repo, "first")
    sd("dep", "add", first, _create(repo, "blocker outside the plan"), cwd=repo)
    sd("label", "remove", first, "p", cwd=repo)
    sd("label", "add", first, "q", cwd=repo)
    assert seeds.next_step(repo, "q") is None
    assert seeds.open_count(repo, "q") == 1


def test_task_puts_title_above_description() -> None:
    assert seeds.PlanStep("s-1", "Title", "Body").task == "Title\n\nBody"


def test_raises_with_sd_error_outside_a_seeds_project(tmp_path: Path) -> None:
    with pytest.raises(seeds.SeedsError, match="Not in a seeds project"):
        seeds.next_step(tmp_path, "p")
