"""Git operations for runs. Every call goes through ``run_git`` so failures are loud.

Each run gets its own full clone (never a ``git worktree``: a worktree's ``.git``
file points at an absolute host path, which breaks once mounted in a container).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

AGENT_NAME = "durable-agent-runner"
AGENT_EMAIL = "agent@durable-agent-runner.local"


class GitError(RuntimeError):
    """A git command exited non-zero."""

    def __init__(self, args: list[str], cwd: Path | None, stderr: str) -> None:
        where = f" (in {cwd})" if cwd else ""
        super().__init__(f"git {' '.join(args)} failed{where}: {stderr.strip()}")
        self.stderr = stderr


def run_git(args: list[str], cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise GitError(args, cwd, proc.stderr or proc.stdout)
    return proc.stdout.strip()


def run_branch(run_id: str) -> str:
    return f"dar/{run_id}"


def clone_for_run(source: str, base_branch: str, run_id: str, dest: Path) -> str:
    """Clone ``source`` at ``base_branch`` into ``dest`` on a new run branch.

    Returns the base commit sha. Safe to call again for the same run: an
    existing clone is reused, which keeps activity retries idempotent.
    """
    if not (dest / ".git").exists():
        if dest.exists():
            shutil.rmtree(dest)
        run_git(["clone", "--quiet", "--branch", base_branch, source, str(dest)])
        run_git(["config", "user.name", AGENT_NAME], cwd=dest)
        run_git(["config", "user.email", AGENT_EMAIL], cwd=dest)
        run_git(["switch", "--quiet", "-c", run_branch(run_id)], cwd=dest)
    return run_git(["rev-parse", f"origin/{base_branch}"], cwd=dest)


def commits_ahead(repo: Path, base_sha: str) -> int:
    return int(run_git(["rev-list", "--count", f"{base_sha}..HEAD"], cwd=repo))


def porcelain(repo: Path) -> str:
    return run_git(["status", "--porcelain"], cwd=repo)


def head_sha(repo: Path) -> str:
    return run_git(["rev-parse", "HEAD"], cwd=repo)


def remote_branch_exists(source: str, branch: str) -> bool:
    return bool(run_git(["ls-remote", "--heads", source, branch]))


@contextmanager
def temporary_clone(source: str, branch: str) -> Iterator[Path]:
    """A throwaway clone of one branch, for host-side bookkeeping commits."""
    with tempfile.TemporaryDirectory(prefix="dar-") as tmp:
        dest = Path(tmp) / "repo"
        run_git(["clone", "--quiet", "--branch", branch, source, str(dest)])
        run_git(["config", "user.name", AGENT_NAME], cwd=dest)
        run_git(["config", "user.email", AGENT_EMAIL], cwd=dest)
        yield dest
