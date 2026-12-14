"""The agent process, the quality gate, and sandbox argument building."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from durable_agent_runner import gate, paths, sandbox
from durable_agent_runner.agent_process import run_agent
from durable_agent_runner.events import Event, read_events

SETTINGS = {"DAR_TASK": "Add file", "DAR_GATE": "true", "DAR_MODEL": "sonnet", "DAR_MAX_TURNS": "7"}


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    os.system(f"git -C {repo} init -q && git -C {repo} commit -q --allow-empty -m init")
    return repo


async def test_streams_events_in_order_and_calls_back(
    tmp_path: Path, fake_agent_cmd: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "success")
    repo, run_dir = _git_repo(tmp_path), paths.run_dir("r-1")
    seen: list[Event] = []

    async def on_event(event: Event) -> None:
        seen.append(event)

    out = await run_agent(
        run_id="r-1",
        repo=repo,
        run_dir=run_dir,
        settings=SETTINGS,
        sandboxed=False,
        runner_cmd=fake_agent_cmd,
        on_event=on_event,
    )
    assert out.exit_code == 0
    assert out.session_id == "fake-session"
    events = read_events(run_dir / paths.EVENTS_FILE)
    assert [e.kind for e in events] == ["started", "result"] == [e.kind for e in seen]
    assert events[0].data == {"model": "sonnet", "max_turns": 7}


async def test_keeps_invalid_stdout_out_of_the_event_log(tmp_path: Path) -> None:
    script = tmp_path / "noisy.py"
    valid = Event.now(0, "error", {"message": "x"}).to_line()
    script.write_text(f"print('debug noise')\nprint({valid!r})\n")
    run_dir = paths.run_dir("r-2")
    out = await run_agent(
        run_id="r-2",
        repo=tmp_path,
        run_dir=run_dir,
        settings=SETTINGS,
        sandboxed=False,
        runner_cmd=[sys.executable, str(script)],
    )
    assert out.events_written == 1
    assert "debug noise" in (run_dir / paths.GARBAGE_LOG).read_text()


async def test_reports_rate_limit_exit_and_session(
    tmp_path: Path, fake_agent_cmd: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAR_FAKE_SCENARIO", "rate_limited")
    out = await run_agent(
        run_id="r-3",
        repo=_git_repo(tmp_path),
        run_dir=paths.run_dir("r-3"),
        settings=SETTINGS,
        sandboxed=False,
        runner_cmd=fake_agent_cmd,
    )
    assert (out.exit_code, out.session_id) == (2, "fake-session")


async def test_sandboxed_run_requires_a_claude_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(sandbox.SandboxError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        await run_agent(
            run_id="r-4",
            repo=tmp_path,
            run_dir=paths.run_dir("r-4"),
            settings=SETTINGS,
            sandboxed=True,
        )


async def test_gate_passes_fails_and_logs(tmp_path: Path) -> None:
    log = tmp_path / "gate.log"
    ok = await gate.run_gate(
        run_id="r", repo=tmp_path, command="echo checked", log_path=log, sandboxed=False
    )
    assert ok == 0 and "checked" in log.read_text()
    failed = await gate.run_gate(
        run_id="r", repo=tmp_path, command="exit 3", log_path=log, sandboxed=False
    )
    assert failed == 3


async def test_gate_times_out_with_exit_124(tmp_path: Path) -> None:
    log = tmp_path / "gate.log"
    code = await gate.run_gate(
        run_id="r", repo=tmp_path, command="sleep 5", log_path=log, sandboxed=False, timeout_s=0.5
    )
    assert code == gate.TIMEOUT_EXIT_CODE
    assert "timed out" in log.read_text()


def test_filter_env_keeps_only_dar_settings_and_claude_credential() -> None:
    env = {
        "DAR_TASK": "t", "CLAUDE_CODE_OAUTH_TOKEN": "c", "GITHUB_TOKEN": "g", "GH_TOKEN": "g",
        "SSH_AUTH_SOCK": "s", "HOME": "/home/me", "AWS_SECRET_ACCESS_KEY": "a",
    }  # fmt: skip
    assert sandbox.filter_env(env) == {"DAR_TASK": "t", "CLAUDE_CODE_OAUTH_TOKEN": "c"}


def test_docker_args_isolate_the_run(tmp_path: Path) -> None:
    argv = sandbox.docker_run_argv("r-9", tmp_path, ["DAR_TASK", "CLAUDE_CODE_OAUTH_TOKEN"])
    joined = " ".join(argv)
    assert f"{tmp_path.resolve()}:/work" in joined
    assert "--cap-drop ALL" in joined and "--memory 4g" in joined
    assert "durable-agent-runner.run_id=r-9" in joined
    assert argv[-1] == sandbox.IMAGE
    assert "-e CLAUDE_CODE_OAUTH_TOKEN" in joined and "c=" not in joined  # names only, no values


def test_docker_args_for_gate_override_entrypoint(tmp_path: Path) -> None:
    argv = sandbox.docker_run_argv("r-9", tmp_path, [], command="pytest -q", suffix="gate")
    assert argv[-4:] == ["bash", sandbox.IMAGE, "-lc", "pytest -q"]
    assert "dar-r-9-gate" in argv


def test_build_image_args(tmp_path: Path) -> None:
    assert sandbox.build_image_argv(tmp_path)[:4] == ["docker", "build", "-t", sandbox.IMAGE]
