"""Run the target repo's quality gate after the agent finishes.

The gate is whatever command the repo's ``.dar.yaml`` names (tests, lint,
type check). It runs in the same sandbox as the agent, against the agent's
committed work. Exit code 124 means it timed out.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from pathlib import Path

from . import sandbox

TIMEOUT_EXIT_CODE = 124
DEFAULT_TIMEOUT_S = 30 * 60


async def run_gate(
    *,
    run_id: str,
    repo: Path,
    command: str,
    log_path: Path,
    sandboxed: bool,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> int:
    if sandboxed:
        env = dict(os.environ)
        argv = sandbox.docker_run_argv(
            run_id, repo, sorted(sandbox.filter_env(env)), command=command, suffix="gate"
        )
        cwd = None
    else:
        argv = ["bash", "-lc", command]
        cwd = repo

    with log_path.open("wb") as log:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            return await asyncio.wait_for(proc.wait(), timeout=timeout_s)
        except TimeoutError:
            _kill_group(proc)
            if sandboxed:
                await asyncio.to_thread(sandbox.stop, run_id, "gate")
            await proc.wait()
            log.write(f"\n[gate timed out after {timeout_s:.0f}s]\n".encode())
            return TIMEOUT_EXIT_CODE
        except asyncio.CancelledError:
            _kill_group(proc)
            raise


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
