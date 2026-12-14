"""PlanRunWorkflow: steps in order, block on failure, resume without re-running finished steps."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import WorkflowEnvironment

from durable_agent_runner import delivery
from durable_agent_runner.worker import build_worker
from durable_agent_runner.workflows.models import PlanInput, PlanOutput, PlanStepInput
from durable_agent_runner.workflows.plan_workflow import PlanRunWorkflow

from .conftest import git

STEPS = [
    PlanStepInput("model", "Data model", "Create the data model."),
    PlanStepInput("storage", "Storage layer", "Persist the model."),
    PlanStepInput("cli", "Command line", "Add the CLI."),
]


def _scenarios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: dict[str, str]) -> Path:
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps(table))
    monkeypatch.setenv("DAR_FAKE_SCENARIOS_FILE", str(path))
    return path


async def _run_plan(
    env: WorkflowEnvironment, queue: str, cmd: list[str], origin: str
) -> PlanOutput:
    worker = build_worker(
        env.client,
        task_queue=queue,
        runner_cmd=cmd,
        min_rate_limit_delay=timedelta(seconds=1),
        unknown_reset_delay=timedelta(seconds=1),
    )
    inp = PlanInput(
        plan_id="demo",
        title="Demo plan",
        source=origin,
        steps=STEPS,
        sandboxed=False,
        open_pr=False,
    )
    async with worker:
        return await env.client.execute_workflow(
            PlanRunWorkflow.run,
            inp,
            id="plan-demo",
            task_queue=queue,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
        )


def _calls(home: Path) -> list[str]:
    return (home / "fake_calls.log").read_text().splitlines()


def _plan_log(origin: str) -> str:
    return git("log", "--oneline", "dar-plan/demo", cwd=Path(origin))


async def test_runs_every_step_and_merges_into_plan_branch(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "success")
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "succeeded"
    assert [s.state for s in out.steps] == ["completed"] * 3
    assert delivery.completed_steps(origin, "demo") == ["cli", "model", "storage"]
    log = _plan_log(origin)
    assert log.count("mark step completed") == 3


async def test_blocks_on_failed_step_and_keeps_earlier_work(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scenarios(tmp_path, monkeypatch, {"Data model": "success", "Storage layer": "crash"})
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "blocked"
    assert out.blocked_step == "storage"
    assert [s.state for s in out.steps] == ["completed", "blocked", "pending"]
    assert delivery.completed_steps(origin, "demo") == ["model"]


async def test_resume_skips_finished_steps(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dar_home: Path,
) -> None:
    table = _scenarios(tmp_path, monkeypatch, {"Data model": "success", "Storage layer": "crash"})
    first = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert first.status == "blocked"

    table.write_text(json.dumps({"Data model": "success", "Storage layer": "success"}))
    second = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert second.status == "succeeded"
    assert [s.state for s in second.steps] == ["skipped", "completed", "completed"]
    # model ran once; storage crashed once then succeeded; cli ran once.
    assert _calls(dar_home) == [
        "success resume=-",
        "crash resume=-",
        "success resume=-",
        "success resume=-",
    ]
