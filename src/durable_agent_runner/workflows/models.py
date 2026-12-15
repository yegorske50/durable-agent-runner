"""Inputs and outputs that cross the Temporal boundary. Plain dataclasses, JSON-safe."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..config import ProjectConfig
from ..seeds import PlanStep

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
    plan: str | None = None
    seed_id: str | None = None


@dataclass(frozen=True)
class Prepared:
    repo: str
    run_dir: str
    base_sha: str
    branch: str
    config: ProjectConfig
    started_at: str


@dataclass(frozen=True)
class AgentOutcome:
    exit_code: int
    session_id: str | None
    attempts: int


@dataclass(frozen=True)
class Delivered:
    ok: bool
    reason: str
    pr_url: str | None = None
    merged_into: str | None = None


@dataclass(frozen=True)
class RunOutput:
    run_id: str
    outcome: str
    reason: str
    branch: str
    delivered: bool = False
    pr_url: str | None = None
    merged_into: str | None = None


@dataclass(frozen=True)
class PlanInput:
    plan: str
    source: str
    base_branch: str = "main"
    sandboxed: bool = True
    open_pr: bool = True


@dataclass(frozen=True)
class NextStep:
    """What the plan should do next: run ``step``, or stop with ``open_left`` issues."""

    step: PlanStep | None
    open_left: int


@dataclass
class StepStatus:
    seed_id: str
    title: str
    run_id: str
    state: Literal["running", "completed", "blocked"] = "running"
    reason: str = ""


@dataclass(frozen=True)
class PlanOutput:
    plan: str
    status: Literal["succeeded", "blocked"]
    reason: str
    pr_url: str | None = None
    steps: list[StepStatus] = field(default_factory=list)
