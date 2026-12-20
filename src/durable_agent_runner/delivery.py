"""Host-side delivery of a successful run. Only this module pushes.

Two modes:
- ``pr``: push the run branch and open a pull request with ``gh``.
- ``plan_branch``: merge the run branch into the plan's integration branch and,
  in the same push, record the step as completed in the plan's state file.
  Parallel steps can race to push; the loser re-merges on the new tip.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel

from .gitops import GitError, head_sha, remote_branch_exists, run_git, temporary_clone
from .plan import CompletedStep, plan_branch, read_state, write_state


class DeliveryError(RuntimeError):
    """Pushing or opening a pull request failed."""


class MergeResult(BaseModel):
    ok: bool
    reason: str
    merge_sha: str | None = None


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


def ensure_plan_branch(source: str, base_branch: str, plan_id: str) -> str:
    """Create the plan's integration branch from ``base_branch`` if it doesn't exist."""
    branch = plan_branch(plan_id)
    if not remote_branch_exists(source, branch):
        with temporary_clone(source, base_branch) as repo:
            push_branch(repo, branch)
    return branch


def completed_steps(source: str, plan_id: str) -> list[str]:
    branch = plan_branch(plan_id)
    if not remote_branch_exists(source, branch):
        return []
    with temporary_clone(source, branch) as repo:
        return sorted(read_state(repo, plan_id).completed_ids())


PUSH_ATTEMPTS = 10


def merge_into_plan_branch(
    repo: Path, *, run_id: str, run_branch: str, plan_id: str, step_id: str
) -> MergeResult:
    """Merge the run into the plan branch and mark the step done, in one push.

    Parallel steps merge into the same branch. When another step pushed between
    our fetch and our push, the push is rejected; the merge is then redone on
    the new tip, up to ``PUSH_ATTEMPTS`` times.
    """
    branch = plan_branch(plan_id)
    attempt = 1
    while True:
        merged = _merge_and_record(
            repo, run_id=run_id, run_branch=run_branch, plan_id=plan_id, step_id=step_id
        )
        if not merged.ok:
            return merged
        try:
            push_branch(repo, branch)
            return merged
        except GitError as exc:
            if attempt >= PUSH_ATTEMPTS:
                raise DeliveryError(
                    f"push to {branch} rejected {PUSH_ATTEMPTS} times: {exc}"
                ) from exc
            attempt += 1


def _merge_and_record(
    repo: Path, *, run_id: str, run_branch: str, plan_id: str, step_id: str
) -> MergeResult:
    """Merge the run into the latest plan branch and commit the state update, locally."""
    branch = plan_branch(plan_id)
    run_git(["fetch", "--quiet", "origin", f"+{branch}:refs/remotes/origin/{branch}"], cwd=repo)
    run_git(["switch", "--quiet", "-C", "dar-merge", f"origin/{branch}"], cwd=repo)
    try:
        run_git(
            ["merge", "--no-ff", "--quiet", run_branch, "-m", f"{step_id}: merge {run_id}"],
            cwd=repo,
        )
    except GitError:
        conflicts = run_git(["diff", "--name-only", "--diff-filter=U"], cwd=repo, check=False)
        run_git(["merge", "--abort"], cwd=repo, check=False)
        run_git(["switch", "--quiet", run_branch], cwd=repo)
        paths = ", ".join(conflicts.split()) or "unknown paths"
        return MergeResult(ok=False, reason=f"merge conflict in {paths}")

    merge_sha = head_sha(repo)
    state = read_state(repo, plan_id)
    if step_id not in state.completed_ids():
        state.completed.append(CompletedStep(step_id=step_id, run_id=run_id, merge_sha=merge_sha))
    written = write_state(repo, state)
    run_git(["add", str(written.relative_to(repo))], cwd=repo)
    run_git(["commit", "--quiet", "-m", f"{step_id}: mark step completed"], cwd=repo)
    return MergeResult(ok=True, reason=f"merged into {branch}", merge_sha=merge_sha)
