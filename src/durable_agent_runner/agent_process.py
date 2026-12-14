"""Start the runner (locally or in Docker) and stream its events to disk.

Every stdout line is validated against the event protocol, appended to
``events.jsonl`` and handed to ``on_event`` (the Temporal activity uses that to
heartbeat). Lines that are not valid events go to a separate log and never
stop the run. Cancelling the coroutine stops the process or container.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import paths, sandbox
from .events import Event as Event
from .events import EventFormatError, append_event, parse_line

EventCallback = Callable[[Event], Awaitable[None]]
DEFAULT_RUNNER = [sys.executable, "-m", "durable_agent_runner.runner"]


@dataclass(frozen=True)
class AgentExit:
    exit_code: int
    session_id: str | None
    resets_at: object
    events_written: int


def runner_env(settings: Mapping[str, str]) -> dict[str, str]:
    """Host environment plus the ``DAR_*`` runner settings."""
    env = dict(os.environ)
    env.update(settings)
    return env


async def run_agent(
    *,
    run_id: str,
    repo: Path,
    run_dir: Path,
    settings: Mapping[str, str],
    sandboxed: bool,
    runner_cmd: list[str] | None = None,
    on_event: EventCallback | None = None,
) -> AgentExit:
    env = runner_env(settings)
    if sandboxed:
        sandbox.require_credential(env)
        argv = sandbox.docker_run_argv(run_id, repo, sorted(sandbox.filter_env(env)))
        cwd = None
    else:
        argv = list(runner_cmd or DEFAULT_RUNNER)
        cwd = repo

    events_path = run_dir / paths.EVENTS_FILE
    garbage_path = run_dir / paths.GARBAGE_LOG
    with (run_dir / paths.STDERR_LOG).open("ab") as stderr:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            return await _pump(proc, events_path, garbage_path, on_event)
        except asyncio.CancelledError:
            await _stop(proc, run_id, sandboxed)
            raise


async def _pump(
    proc: asyncio.subprocess.Process,
    events_path: Path,
    garbage_path: Path,
    on_event: EventCallback | None,
) -> AgentExit:
    assert proc.stdout is not None
    session_id: str | None = None
    resets_at: object = None
    written = 0
    line_number = 0
    async for raw in proc.stdout:
        line_number += 1
        text = raw.decode("utf-8", errors="replace").rstrip("\n")
        if not text.strip():
            continue
        try:
            event = parse_line(text, line_number)
        except EventFormatError as exc:
            with garbage_path.open("a", encoding="utf-8") as garbage:
                garbage.write(f"{exc}: {text}\n")
            continue
        append_event(events_path, event)
        written += 1
        session_id = event.session_id or session_id
        if event.kind == "rate_limited":
            resets_at = event.data.get("resets_at")
        if on_event is not None:
            await on_event(event)
    exit_code = await proc.wait()
    return AgentExit(exit_code, session_id, resets_at, written)


async def _stop(proc: asyncio.subprocess.Process, run_id: str, sandboxed: bool) -> None:
    if sandboxed:
        await asyncio.to_thread(sandbox.stop, run_id)
    if proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=10)
        except TimeoutError:
            proc.kill()
            await proc.wait()
