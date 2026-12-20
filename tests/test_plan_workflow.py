"""PlanRunWorkflow: ordered and parallel steps, block on failure, resume without re-running."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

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


# a and b are independent; c needs both.
PARALLEL = [
    PlanStepInput("a", "Step A", "Do A.", []),
    PlanStepInput("b", "Step B", "Do B.", []),
    PlanStepInput("c", "Step C", "Do C.", ["a", "b"]),
]


async def _run_plan(
    env: WorkflowEnvironment,
    queue: str,
    cmd: list[str],
    origin: str,
    steps: list[PlanStepInput] = STEPS,
    max_parallel: int = 4,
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
        steps=steps,
        sandboxed=False,
        open_pr=False,
        max_parallel=max_parallel,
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


async def test_runs_independent_steps_in_parallel(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a and b only succeed if both agents are alive at the same moment.
    _scenarios(tmp_path, monkeypatch, {"Step A": "rendezvous", "Step B": "rendezvous"})
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin, PARALLEL)
    assert out.status == "succeeded", out.reason
    assert [s.state for s in out.steps] == ["completed"] * 3
    assert delivery.completed_steps(origin, "demo") == ["a", "b", "c"]
    tree = git("ls-tree", "--name-only", "dar-plan/demo", cwd=Path(origin)).split()
    assert {"step-a.txt", "step-b.txt", "step-c.txt"} <= set(tree)
    # The recorded history replays without nondeterminism errors.
    history = await temporal_env.client.get_workflow_handle("plan-demo").fetch_history()
    await Replayer(
        workflows=[PlanRunWorkflow], data_converter=temporal_env.client.data_converter
    ).replay_workflow(history)


async def test_max_parallel_one_runs_one_step_at_a_time(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_RENDEZVOUS_TIMEOUT", "2")
    _scenarios(tmp_path, monkeypatch, {"Step A": "rendezvous", "Step B": "rendezvous"})
    out = await _run_plan(
        temporal_env, task_queue, fake_agent_cmd, origin, PARALLEL, max_parallel=1
    )
    # A waited alone for a peer and failed; B never started.
    assert out.status == "blocked"
    assert out.blocked_steps == ["a"]
    assert [s.state for s in out.steps] == ["blocked", "pending", "pending"]


async def test_failed_parallel_step_keeps_sibling_work_and_resumes(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dar_home: Path,
) -> None:
    table = _scenarios(tmp_path, monkeypatch, {"Step A": "crash", "Step B": "success"})
    first = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin, PARALLEL)
    assert first.status == "blocked"
    assert first.blocked_step == "a"
    assert first.reason.startswith("step a (crashed)")
    assert [s.state for s in first.steps] == ["blocked", "completed", "pending"]
    assert delivery.completed_steps(origin, "demo") == ["b"]

    table.write_text(json.dumps({"Step A": "success", "Step B": "success"}))
    second = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin, PARALLEL)
    assert second.status == "succeeded"
    assert [s.state for s in second.steps] == ["completed", "skipped", "completed"]
    # b ran once in total; a crashed once then succeeded; c ran once.
    assert sorted(_calls(dar_home)) == sorted(
        ["crash resume=-", "success resume=-", "success resume=-", "success resume=-"]
    )
