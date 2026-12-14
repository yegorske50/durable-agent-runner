"""AgentRunWorkflow against a real Temporal dev server, real git, and the fake agent."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio.testing import WorkflowEnvironment

from durable_agent_runner import paths
from durable_agent_runner.outcomes import RunResult
from durable_agent_runner.worker import build_worker
from durable_agent_runner.workflows.models import RunInput, RunOutput
from durable_agent_runner.workflows.run_workflow import AgentRunWorkflow


def _input(origin: str, run_id: str, task: str = "Add a file", **kw: object) -> RunInput:
    return RunInput(
        run_id=run_id,
        source=origin,
        task=task,
        sandboxed=False,
        deliver="none",
        **kw,  # type: ignore[arg-type]
    )


async def _run(env: WorkflowEnvironment, queue: str, cmd: list[str], inp: RunInput) -> RunOutput:
    worker = build_worker(
        env.client,
        task_queue=queue,
        runner_cmd=cmd,
        min_rate_limit_delay=timedelta(seconds=1),
        unknown_reset_delay=timedelta(seconds=1),
    )
    async with worker:
        return await env.client.execute_workflow(
            AgentRunWorkflow.run, inp, id=f"run-{inp.run_id}", task_queue=queue
        )


def _calls(home: Path) -> list[str]:
    log = home / "fake_calls.log"
    return log.read_text().splitlines() if log.exists() else []


async def test_completes_successful_run_and_writes_result(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    dar_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "success")
    out = await _run(temporal_env, task_queue, fake_agent_cmd, _input(origin, "r-1"))
    assert out.outcome == "succeeded"
    result = RunResult.read(paths.runs_dir() / "r-1" / paths.RESULT_FILE)
    assert result.commits_ahead == 1
    assert result.input_tokens == 100
    assert result.gate_exit_code == 0
    assert not (paths.runs_dir() / "r-1" / paths.REPO_DIR).exists()  # cleaned up on success


async def test_crash_is_classified_not_retried(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    dar_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "crash")
    out = await _run(temporal_env, task_queue, fake_agent_cmd, _input(origin, "r-2"))
    assert out.outcome == "crashed"
    assert len(_calls(dar_home)) == 1
    assert (paths.runs_dir() / "r-2" / paths.REPO_DIR).exists()  # kept for debugging


async def test_waits_out_rate_limit_and_resumes_session(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    dar_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "rate_limited_once")
    out = await _run(temporal_env, task_queue, fake_agent_cmd, _input(origin, "r-3"))
    assert out.outcome == "succeeded"
    calls = _calls(dar_home)
    assert calls == ["rate_limited_once resume=-", "rate_limited_once resume=fake-session"]
    result = RunResult.read(paths.runs_dir() / "r-3" / paths.RESULT_FILE)
    assert result.attempts == 2


async def test_gate_failure_is_reported(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "gate_fail")
    out = await _run(temporal_env, task_queue, fake_agent_cmd, _input(origin, "r-4"))
    assert out.outcome == "gate_failed"
    gate_log = paths.runs_dir() / "r-4" / paths.GATE_LOG
    assert gate_log.exists()


async def test_uncommitted_work_is_dropped(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "dropped")
    out = await _run(temporal_env, task_queue, fake_agent_cmd, _input(origin, "r-5"))
    assert out.outcome == "dropped"
    assert "uncommitted" in out.reason


async def test_cancel_stops_the_agent(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "slow")
    worker = build_worker(temporal_env.client, task_queue=task_queue, runner_cmd=fake_agent_cmd)
    async with worker:
        handle = await temporal_env.client.start_workflow(
            AgentRunWorkflow.run, _input(origin, "r-6"), id="run-r-6", task_queue=task_queue
        )
        events = paths.runs_dir() / "r-6" / paths.EVENTS_FILE
        for _ in range(60):
            if events.exists() and len(events.read_text().splitlines()) >= 3:
                break
            await asyncio.sleep(0.25)
        await handle.cancel()
        out = await handle.result()
    assert out.outcome == "cancelled"
    lines = [json.loads(line) for line in events.read_text().splitlines()]
    assert lines[-1]["kind"] != "result"


async def test_plan_branch_delivery_merges_and_records_step(
    temporal_env: WorkflowEnvironment,
    task_queue: str,
    origin: str,
    fake_agent_cmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from durable_agent_runner import delivery

    monkeypatch.setenv("DAR_FAKE_SCENARIO", "success")
    branch = delivery.ensure_plan_branch(origin, "main", "demo")
    inp = RunInput(
        run_id="r-7",
        source=origin,
        task="Step one",
        base_branch=branch,
        sandboxed=False,
        deliver="plan_branch",
        plan_id="demo",
        step_id="one",
    )
    out = await _run(temporal_env, task_queue, fake_agent_cmd, inp)
    assert out.outcome == "succeeded"
    assert out.delivered and out.merged_into == "dar-plan/demo"
    assert delivery.completed_steps(origin, "demo") == ["one"]
