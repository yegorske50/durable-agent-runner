"""Shared fixtures: real git repositories and a real Temporal dev server. No mocks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

FAKE_AGENT = Path(__file__).parent / "fake_agent.py"
GATE = "test ! -e GATE_FAIL"


@pytest.fixture(autouse=True)
def dar_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "dar-home"
    monkeypatch.setenv("DAR_HOME", str(home))
    for key, value in {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(key, value)
    return home


def git(*args: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> str:
    """A bare repo with one commit on main containing README.md and .dar.yaml."""
    bare = tmp_path / "origin.git"
    git("init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    seed = tmp_path / "seed"
    git("clone", "--quiet", str(bare), str(seed))
    (seed / "README.md").write_text("hello\n")
    (seed / ".dar.yaml").write_text(f"quality_gate: '{GATE}'\nmodel: sonnet\nmax_turns: 5\n")
    git("add", "-A", cwd=seed)
    git("commit", "--quiet", "-m", "init", cwd=seed)
    git("push", "--quiet", "origin", "HEAD:main", cwd=seed)
    return str(bare)


@pytest.fixture
def fake_agent_cmd() -> list[str]:
    return [sys.executable, str(FAKE_AGENT)]


@pytest.fixture
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    """A real Temporal dev server (the `temporal` CLI if installed, else downloaded)."""
    existing = shutil.which("temporal")
    env = await WorkflowEnvironment.start_local(
        data_converter=pydantic_data_converter,
        dev_server_existing_path=existing,
        dev_server_extra_args=["--log-level", "error"],
    )
    try:
        yield env
    finally:
        await env.shutdown()


@pytest.fixture
def task_queue() -> Iterator[str]:
    yield f"test-{uuid.uuid4().hex[:8]}"
