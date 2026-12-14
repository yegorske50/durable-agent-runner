"""The Docker sandbox: one container per step, seeing only that step's clone.

Argument building is pure (and unit-tested); only ``stop`` touches Docker.
The container gets the run's clone at ``/work`` and an allow-listed set of
environment variables. GitHub tokens, SSH agents and the host home directory
never enter it: the agent commits inside, and the host pushes.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

IMAGE = "durable-agent-runner:local"
LABEL = "durable-agent-runner.run_id"
MEMORY = "4g"
CPUS = "2"
ALLOWED_ENV = frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"})
ALLOWED_PREFIX = "DAR_"


class SandboxError(RuntimeError):
    """The sandbox cannot be started as configured."""


def filter_env(env: Mapping[str, str]) -> dict[str, str]:
    """Keep only what the agent may see: ``DAR_*`` settings and the Claude credential."""
    return {
        key: value
        for key, value in env.items()
        if key.startswith(ALLOWED_PREFIX) or key in ALLOWED_ENV
    }


def require_credential(env: Mapping[str, str]) -> None:
    if not any(env.get(key) for key in ALLOWED_ENV):
        raise SandboxError(
            "no Claude credential for the container: export CLAUDE_CODE_OAUTH_TOKEN "
            "(from `claude setup-token`) or ANTHROPIC_API_KEY"
        )


def container_name(run_id: str, suffix: str = "agent") -> str:
    return f"dar-{run_id}-{suffix}"


def docker_run_argv(
    run_id: str,
    repo: Path,
    env_keys: list[str],
    *,
    command: str | None = None,
    suffix: str = "agent",
    image: str = IMAGE,
) -> list[str]:
    """``docker run`` arguments for the agent (``command=None``) or a gate command.

    Env vars are passed by name only (``-e KEY``) so values never appear in
    the process list; the docker CLI reads them from its own environment.
    """
    argv = [
        "docker", "run", "--rm", "-i",
        "--name", container_name(run_id, suffix),
        "--label", f"{LABEL}={run_id}",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--memory", MEMORY,
        "--cpus", CPUS,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-v", f"{repo.resolve()}:/work",
        "-w", "/work",
        "-e", "HOME=/tmp",
    ]  # fmt: skip
    for key in sorted(env_keys):
        argv += ["-e", key]
    if command is not None:
        argv += ["--entrypoint", "bash", image, "-lc", command]
    else:
        argv.append(image)
    return argv


def build_image_argv(context: Path, image: str = IMAGE) -> list[str]:
    return ["docker", "build", "-t", image, "-f", str(context / "Dockerfile"), str(context)]


def stop(run_id: str, suffix: str = "agent", timeout_s: int = 10) -> None:
    """Stop a running container; a container that is already gone is not an error."""
    subprocess.run(
        ["docker", "stop", "-t", str(timeout_s), container_name(run_id, suffix)],
        capture_output=True,
        check=False,
    )
