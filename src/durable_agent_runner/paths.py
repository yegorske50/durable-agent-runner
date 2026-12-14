"""Where runs keep their files on the host.

Layout under ``DAR_HOME`` (default ``~/.durable-agent-runner``)::

    runs/<run_id>/repo/                 the run's own clone of the target repo
    runs/<run_id>/events.jsonl          every event the agent emitted, in order
    runs/<run_id>/result.json           the final RunResult
    runs/<run_id>/gate.log              quality-gate output
    runs/<run_id>/runner_stderr.log     the runner's stderr
    runs/<run_id>/runner_garbage.log    stdout lines that were not valid events
"""

from __future__ import annotations

import os
from pathlib import Path

EVENTS_FILE = "events.jsonl"
RESULT_FILE = "result.json"
GATE_LOG = "gate.log"
STDERR_LOG = "runner_stderr.log"
GARBAGE_LOG = "runner_garbage.log"
PR_BODY_FILE = "pr_body.md"
REPO_DIR = "repo"


def home() -> Path:
    """Root folder for all run data. Read from the environment on every call."""
    return Path(os.environ.get("DAR_HOME", "~/.durable-agent-runner")).expanduser()


def runs_dir() -> Path:
    return home() / "runs"


def run_dir(run_id: str) -> Path:
    """Directory for one run, created on first use."""
    path = runs_dir() / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path
