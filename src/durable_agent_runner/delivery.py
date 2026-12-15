"""Host-side delivery of a successful run. Only this module pushes.

Two modes:
- ``pr``: push the run branch and open a pull request with ``gh``.
- ``plan_branch``: merge the run branch into the plan's integration branch and
  close the step's seeds issue in the same push, so code and progress can
  never disagree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel

from . import seeds
from .gitops import GitError, porcelain, remote_branch_exists, run_git, temporary_clone


class DeliveryError(RuntimeError):
    """Opening a pull request failed."""


class MergeResult(BaseModel):
    ok: bool
    reason: str


def plan_branch(plan: str) -> str:
    return f"dar-plan/{plan}"


def push_branch(repo: Path, branch: str) -> None:
    run_git(["push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"], cwd=repo)


def pr_command(base: str, head: str, title: str, body_path: Path) -> list[str]:
    return [
        "gh", "pr", "create",
        "--base", base, "--head", head,
        "--title", title, "--body-file", str(body_path),
    ]  # fmt: skip


def open_pr(repo: Path, base: str, head: str, title: str, body_path: Path) -> str:
    proc = subprocess.run(
        pr_command(base, head, title, body_path),
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise DeliveryError(f"gh pr create failed: {proc.stderr.strip()}")
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def ensure_plan_branch(source: str, base_branch: str, plan: str) -> str:
    """Create the plan's integration branch from ``base_branch`` if it doesn't exist."""
    branch = plan_branch(plan)
    if not remote_branch_exists(source, branch):
        with temporary_clone(source, base_branch) as repo:
            push_branch(repo, branch)
    return branch


def merge_into_plan_branch(
    repo: Path, *, run_id: str, run_branch: str, plan: str, seed_id: str
) -> MergeResult:
    """Merge the run into the plan branch and close its issue, in one push.

    Safe to retry: re-merging a merged branch and re-closing a closed issue
    are both no-ops.
    """
    branch = plan_branch(plan)
    run_git(["fetch", "--quiet", "origin", f"{branch}:refs/remotes/origin/{branch}"], cwd=repo)
    run_git(["switch", "--quiet", "-C", "dar-merge", f"origin/{branch}"], cwd=repo)
    try:
        message = f"{seed_id}: merge {run_id}"
        run_git(["merge", "--no-ff", "--quiet", run_branch, "-m", message], cwd=repo)
    except GitError:
        conflicts = run_git(["diff", "--name-only", "--diff-filter=U"], cwd=repo, check=False)
        run_git(["merge", "--abort"], cwd=repo, check=False)
        run_git(["switch", "--quiet", run_branch], cwd=repo)
        paths = ", ".join(conflicts.split()) or "unknown paths"
        return MergeResult(ok=False, reason=f"merge conflict in {paths}")

    seeds.close(repo, seed_id, f"merged run {run_id}")
    if porcelain(repo):
        run_git(["add", ".seeds"], cwd=repo)
        run_git(["commit", "--quiet", "-m", f"{seed_id}: close step"], cwd=repo)
    push_branch(repo, branch)
    return MergeResult(ok=True, reason=f"merged into {branch}")
