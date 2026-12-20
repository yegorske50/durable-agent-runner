"""Multi-step plans: what to run, in what order, and what has finished.

A plan is a YAML file::

    id: add-auth
    title: Add login to the API
    steps:
      - id: model
        title: User model and password hashing
        task: Create ...
      - id: routes
        title: Login and logout routes
        task: Add ...
      - id: docs
        title: API docs
        task: Document ...
        depends_on: [model]   # runs in parallel with routes

A step without ``depends_on`` waits for the step before it, so a plan with no
``depends_on`` runs strictly in order. See ``schedule.py``.

Progress lives in git, on the plan's integration branch, in
``.dar/plans/<plan_id>.json``. Each finished step's merge commit and its
state update are pushed together, so a plan resumed later always sees
exactly the steps whose code landed.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .schedule import ScheduleError, resolve

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
STATE_DIR = ".dar/plans"


class PlanError(ValueError):
    """A plan file is missing or invalid."""


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str = Field(min_length=1)
    task: str = Field(min_length=1)
    depends_on: list[str] | None = None

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not SLUG.match(value):
            raise ValueError("must be lowercase letters, digits and dashes")
        return value

    @property
    def prompt(self) -> str:
        return f"{self.title}\n\n{self.task}"


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str = Field(min_length=1)
    steps: list[PlanStep] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not SLUG.match(value):
            raise ValueError("must be lowercase letters, digits and dashes")
        return value

    @field_validator("steps")
    @classmethod
    def _unique_steps(cls, steps: list[PlanStep]) -> list[PlanStep]:
        seen: set[str] = set()
        for step in steps:
            if step.id in seen:
                raise ValueError(f"duplicate step id: {step.id}")
            seen.add(step.id)
        try:
            resolve([(step.id, step.depends_on) for step in steps])
        except ScheduleError as exc:
            raise ValueError(str(exc)) from exc
        return steps

    @property
    def branch(self) -> str:
        return plan_branch(self.id)


class CompletedStep(BaseModel):
    step_id: str
    run_id: str
    merge_sha: str


class PlanState(BaseModel):
    plan_id: str
    completed: list[CompletedStep] = Field(default_factory=list)

    def completed_ids(self) -> set[str]:
        return {step.step_id for step in self.completed}


def plan_branch(plan_id: str) -> str:
    return f"dar-plan/{plan_id}"


def state_path(repo: Path, plan_id: str) -> Path:
    return repo / STATE_DIR / f"{plan_id}.json"


def load_plan(path: Path) -> Plan:
    if not path.is_file():
        raise PlanError(f"plan file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Plan.model_validate(raw)
    except yaml.YAMLError as exc:
        raise PlanError(f"{path} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        key = ".".join(str(part) for part in first["loc"]) or "(root)"
        raise PlanError(f"{path}: {key}: {first['msg']}") from exc


def read_state(repo: Path, plan_id: str) -> PlanState:
    path = state_path(repo, plan_id)
    if not path.is_file():
        return PlanState(plan_id=plan_id)
    return PlanState.model_validate_json(path.read_text(encoding="utf-8"))


def write_state(repo: Path, state: PlanState) -> Path:
    path = state_path(repo, state.plan_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path
