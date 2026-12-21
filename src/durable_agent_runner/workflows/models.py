"""Inputs and outputs that cross the Temporal boundary. Plain dataclasses, JSON-safe."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

TASK_QUEUE = "durable-agent-runner"
DeliverMode = Literal["pr", "plan_branch", "none"]


@dataclass(frozen=True)
class RunInput:
    run_id: str
    source: str
    task: str
    base_branch: str = "main"
    sandboxed: bool = True
    deliver: DeliverMode = "pr"
    plan_id: str | None = None
    step_id: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class Prepared:
    repo: str
    run_dir: str
    base_sha: str
    branch: str
    quality_gate: str
    model: str
    max_turns: int
    max_budget_usd: float | None
    extra_instructions: str
    started_at: str


@dataclass(frozen=True)
class AgentOutcome:
    exit_code: int
    session_id: str | None
    attempts: int


@dataclass(frozen=True)
class Delivered:
    pr_url: str | None = None
    merged_into: str | None = None
    ok: bool = True
    reason: str = ""


@dataclass(frozen=True)
class RunOutput:
    run_id: str
    outcome: str
    reason: str
    branch: str
    pr_url: str | None = None
    merged_into: str | None = None
    delivered: bool = False


@dataclass(frozen=True)
class PlanStepInput:
    id: str
    title: str
    task: str
    # None: wait for the previous step. A list (even empty) replaces that default.
    depends_on: list[str] | None = None


@dataclass(frozen=True)
class PlanInput:
    plan_id: str
    title: str
    source: str
    steps: list[PlanStepInput]
    base_branch: str = "main"
    sandboxed: bool = True
    open_pr: bool = True
    max_parallel: int = 4


@dataclass
class StepStatus:
    step_id: str
    title: str
    state: str = "pending"
    run_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class PlanOutput:
    plan_id: str
    status: Literal["succeeded", "blocked"]
    reason: str
    blocked_step: str | None = None
    blocked_steps: list[str] = field(default_factory=list)
    pr_url: str | None = None
    steps: list[StepStatus] = field(default_factory=list)
