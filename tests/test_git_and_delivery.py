"""Workspace clones and delivery, against real git repositories."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from durable_agent_runner import delivery, gitops

from .conftest import git


def test_clones_on_a_new_run_branch(origin: str, tmp_path: Path) -> None:
    repo = tmp_path / "run"
    base_sha = gitops.clone_for_run(origin, "main", "r-1", repo)
    assert git("branch", "--show-current", cwd=repo) == "dar/r-1"
    assert base_sha == git("rev-parse", "main", cwd=Path(origin))
    assert gitops.commits_ahead(repo, base_sha) == 0


def test_clone_is_idempotent_for_retries(origin: str, tmp_path: Path) -> None:
    repo = tmp_path / "run"
    gitops.clone_for_run(origin, "main", "r-1", repo)
    (repo / "work.txt").write_text("in progress\n")
    gitops.clone_for_run(origin, "main", "r-1", repo)
    assert (repo / "work.txt").exists()


def test_reports_commits_and_dirty_tree(origin: str, tmp_path: Path) -> None:
    repo = tmp_path / "run"
    base = gitops.clone_for_run(origin, "main", "r-1", repo)
    (repo / "a.txt").write_text("a\n")
    assert gitops.porcelain(repo) == "?? a.txt"
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "a", cwd=repo)
    assert gitops.commits_ahead(repo, base) == 1
    assert gitops.head_sha(repo) != base


def test_git_error_names_command_and_stderr(tmp_path: Path) -> None:
    with pytest.raises(gitops.GitError, match="git clone"):
        gitops.clone_for_run(str(tmp_path / "missing"), "main", "r-1", tmp_path / "run")


def test_pushes_run_branch(origin: str, tmp_path: Path) -> None:
    repo = tmp_path / "run"
    gitops.clone_for_run(origin, "main", "r-1", repo)
    delivery.push_branch(repo, "dar/r-1")
    assert gitops.remote_branch_exists(origin, "dar/r-1")


def test_builds_exact_gh_command(tmp_path: Path) -> None:
    body = tmp_path / "body.md"
    assert delivery.pr_command("main", "dar/r-1", "Title", body) == [
        "gh", "pr", "create", "--base", "main", "--head", "dar/r-1",
        "--title", "Title", "--body-file", str(body),
    ]  # fmt: skip


def _commit_on_run(origin: str, tmp_path: Path, run_id: str, content: str) -> Path:
    repo = tmp_path / run_id
    gitops.clone_for_run(origin, delivery.plan_branch("demo"), run_id, repo)
    (repo / "README.md").write_text(content)
    git("commit", "-qam", f"{run_id} edit", cwd=repo)
    return repo


def test_merges_into_plan_branch_and_records_step(origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(origin, "main", "demo")
    repo = _commit_on_run(origin, tmp_path, "r-1", "from run one\n")
    result = delivery.merge_into_plan_branch(
        repo, run_id="r-1", run_branch="dar/r-1", plan_id="demo", step_id="one"
    )
    assert result.ok and result.merge_sha
    assert delivery.completed_steps(origin, "demo") == ["one"]


def test_reports_conflict_and_leaves_plan_branch_unchanged(origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(origin, "main", "demo")
    first = _commit_on_run(origin, tmp_path, "r-1", "version one\n")
    second = _commit_on_run(origin, tmp_path, "r-2", "version two\n")
    assert delivery.merge_into_plan_branch(
        first, run_id="r-1", run_branch="dar/r-1", plan_id="demo", step_id="one"
    ).ok
    before = git("rev-parse", "dar-plan/demo", cwd=Path(origin))

    result = delivery.merge_into_plan_branch(
        second, run_id="r-2", run_branch="dar/r-2", plan_id="demo", step_id="two"
    )
    assert not result.ok
    assert result.reason == "merge conflict in README.md"
    assert git("rev-parse", "dar-plan/demo", cwd=Path(origin)) == before
    assert delivery.completed_steps(origin, "demo") == ["one"]


def test_completed_steps_is_empty_without_plan_branch(origin: str) -> None:
    assert delivery.completed_steps(origin, "never-started") == []


def _commit_file_on_run(origin: str, tmp_path: Path, run_id: str) -> Path:
    repo = tmp_path / run_id
    gitops.clone_for_run(origin, delivery.plan_branch("demo"), run_id, repo)
    (repo / f"{run_id}.txt").write_text(f"from {run_id}\n")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", f"{run_id} work", cwd=repo)
    return repo


def test_parallel_merges_all_land_on_plan_branch(origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(origin, "main", "demo")
    runs = [f"r-{i}" for i in range(4)]
    repos = [_commit_file_on_run(origin, tmp_path, run_id) for run_id in runs]

    def merge(item: tuple[str, Path]) -> delivery.MergeResult:
        run_id, repo = item
        return delivery.merge_into_plan_branch(
            repo, run_id=run_id, run_branch=f"dar/{run_id}", plan_id="demo", step_id=run_id
        )

    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        results = list(pool.map(merge, zip(runs, repos, strict=True)))

    assert all(result.ok for result in results)
    assert delivery.completed_steps(origin, "demo") == runs
    tree = git("ls-tree", "--name-only", "dar-plan/demo", cwd=Path(origin)).split()
    assert {f"{run_id}.txt" for run_id in runs} <= set(tree)


def _reject_plan_pushes(origin: str, times: int) -> Path:
    counter = Path(origin) / "rejections"
    hook = Path(origin) / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\n"
        f'n=$(cat "{counter}" 2>/dev/null || echo 0)\n'
        f'if [ "$n" -lt {times} ]; then echo $((n + 1)) > "{counter}"; '
        'echo "rejected for test" >&2; exit 1; fi\n'
    )
    hook.chmod(0o755)
    return counter


def test_retries_rejected_push_on_fresh_tip(origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(origin, "main", "demo")
    repo = _commit_file_on_run(origin, tmp_path, "r-1")
    counter = _reject_plan_pushes(origin, times=2)
    result = delivery.merge_into_plan_branch(
        repo, run_id="r-1", run_branch="dar/r-1", plan_id="demo", step_id="one"
    )
    assert result.ok
    assert counter.read_text().strip() == "2"
    assert delivery.completed_steps(origin, "demo") == ["one"]


def test_gives_up_after_repeated_push_rejections(origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(origin, "main", "demo")
    repo = _commit_file_on_run(origin, tmp_path, "r-1")
    _reject_plan_pushes(origin, times=delivery.PUSH_ATTEMPTS)
    with pytest.raises(delivery.DeliveryError, match=f"rejected {delivery.PUSH_ATTEMPTS} times"):
        delivery.merge_into_plan_branch(
            repo, run_id="r-1", run_branch="dar/r-1", plan_id="demo", step_id="one"
        )
    assert delivery.completed_steps(origin, "demo") == []
