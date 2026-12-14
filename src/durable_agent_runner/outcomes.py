"""How a run ended, and the record written to ``result.json``."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"
    NO_CHANGES = "no_changes"
    DROPPED = "dropped"
    GATE_FAILED = "gate_failed"
    CRASHED = "crashed"
    RATE_LIMITED = "rate_limited"
    CANCELLED = "cancelled"


class RunResult(BaseModel):
    """Everything known about a finished run. Written once by the classify step."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    task: str
    source: str
    plan_id: str | None = None
    step_id: str | None = None
    outcome: Outcome
    reason: str
    base_branch: str
    base_sha: str
    branch: str
    head_sha: str | None = None
    commits_ahead: int = 0
    gate_exit_code: int | None = None
    runner_exit_code: int | None = None
    pr_url: str | None = None
    merged_into: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    session_id: str | None = None
    attempts: int = 1
    started_at: str
    finished_at: str
    duration_s: float

    def write(self, path: Path) -> None:
        path.write_text(self.model_dump_json(indent=2) + "\n", encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> RunResult:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
