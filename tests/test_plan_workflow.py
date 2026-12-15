"""PlanRunWorkflow on a real seeds plan: order, blocking, resume, and mulch lessons."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import WorkflowEnvironment

from durable_agent_runner.worker import build_worker
from durable_agent_runner.workflows.models import PlanInput, PlanOutput
from durable_agent_runner.workflows.plan_workflow import PlanRunWorkflow

from .conftest import PLAN_STEPS, git, plan_issues, sd

pytestmark = pytest.mark.usefixtures("plan_origin")


def _scenarios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: dict[str, str]) -> Path:
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps(table))
    monkeypatch.setenv("DAR_FAKE_SCENARIOS_FILE", str(path))
    return path


async def _run_plan(
    env: WorkflowEnvironment, queue: str, cmd: list[str], origin: str
) -> PlanOutput:
    worker = build_worker(env.client, task_queue=queue, runner_cmd=cmd)
    inp = PlanInput(plan="demo", source=origin, sandboxed=False, open_pr=False)
    async with worker:
        return await env.client.execute_workflow(
            PlanRunWorkflow.run,
            inp,
            id="plan-demo",
            task_queue=queue,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            execution_timeout=timedelta(minutes=5),
        )


async def test_runs_steps_in_dependency_order_and_closes_them(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
) -> None:
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "succeeded", out.reason
    assert [s.title for s in out.steps] == list(PLAN_STEPS)
    assert plan_issues(origin, tmp_path, "closed") == list(PLAN_STEPS)
    log = git("log", "--oneline", "dar-plan/demo", cwd=Path(origin))
    assert log.count("close step") == 3


async def test_blocks_on_failed_step_and_keeps_earlier_work(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scenarios(tmp_path, monkeypatch, {"Storage layer": "crash"})
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "blocked"
    assert out.reason.endswith("crashed: runner exited with code 1")
    assert [(s.title, s.state) for s in out.steps] == [
        ("Data model", "completed"),
        ("Storage layer", "blocked"),
    ]
    assert plan_issues(origin, tmp_path, "closed") == ["Data model"]


async def test_resume_skips_closed_steps(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dar_home: Path,
) -> None:
    table = _scenarios(tmp_path, monkeypatch, {"Storage layer": "crash"})
    assert (await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)).status == "blocked"

    table.write_text("{}")
    second = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert second.status == "succeeded"
    assert [s.title for s in second.steps] == ["Storage layer", "Command line"]
    calls = (dar_home / "fake_calls.log").read_text().splitlines()
    assert calls == ["success resume=-", "crash resume=-", "success resume=-", "success resume=-"]


async def test_blocks_when_open_steps_are_never_ready(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
) -> None:
    work = tmp_path / "extra"
    git("clone", "--quiet", origin, str(work))
    outside = sd("create", "--title", "Someone else's work", "--labels", "other", cwd=work)
    waiting = sd("create", "--title", "Waits on it", "--labels", "demo", cwd=work)
    sd("dep", "add", waiting["id"], outside["id"], cwd=work)
    git("commit", "--quiet", "-am", "a step that can't start", cwd=work)
    git("push", "--quiet", "origin", "HEAD:main", cwd=work)

    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "blocked"
    assert len(out.steps) == 3
    assert "1 open issue(s) left but none is ready" in out.reason


async def test_lessons_recorded_in_one_step_reach_the_next(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scenarios(tmp_path, monkeypatch, {"Data model": "learn", "Storage layer": "recall"})
    out = await _run_plan(temporal_env, task_queue, fake_agent_cmd, origin)
    assert out.status == "succeeded", out.reason
    recalled = git("show", "dar-plan/demo:recalled.txt", cwd=Path(origin))
    assert "Run pytest with -q in this repo" in recalled
