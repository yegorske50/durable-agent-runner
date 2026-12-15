"""Workspace clones and delivery, against real git repositories."""

from __future__ import annotations

from pathlib import Path

import pytest

from durable_agent_runner import delivery, gitops, seeds

from .conftest import git, plan_issues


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


def _first_step(origin: str) -> str:
    with gitops.temporary_clone(origin, "main") as repo:
        step = seeds.next_step(repo, "demo")
    assert step is not None
    return step.seed_id


def _merge(repo: Path, run_id: str, seed_id: str) -> delivery.MergeResult:
    return delivery.merge_into_plan_branch(
        repo, run_id=run_id, run_branch=f"dar/{run_id}", plan="demo", seed_id=seed_id
    )


def test_merges_into_plan_branch_and_closes_the_issue(plan_origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(plan_origin, "main", "demo")
    repo = _commit_on_run(plan_origin, tmp_path, "r-1", "from run one\n")
    result = _merge(repo, "r-1", _first_step(plan_origin))
    assert result.ok, result.reason
    assert plan_issues(plan_origin, tmp_path, "closed") == ["Data model"]


def test_merge_is_safe_to_retry(plan_origin: str, tmp_path: Path) -> None:
    delivery.ensure_plan_branch(plan_origin, "main", "demo")
    repo = _commit_on_run(plan_origin, tmp_path, "r-1", "from run one\n")
    seed_id = _first_step(plan_origin)
    assert _merge(repo, "r-1", seed_id).ok
    head = git("rev-parse", "dar-plan/demo", cwd=Path(plan_origin))
    assert _merge(repo, "r-1", seed_id).ok
    assert git("rev-parse", "dar-plan/demo", cwd=Path(plan_origin)) == head


def test_reports_conflict_and_leaves_plan_branch_unchanged(
    plan_origin: str, tmp_path: Path
) -> None:
    delivery.ensure_plan_branch(plan_origin, "main", "demo")
    first = _commit_on_run(plan_origin, tmp_path, "r-1", "version one\n")
    second = _commit_on_run(plan_origin, tmp_path, "r-2", "version two\n")
    seed_id = _first_step(plan_origin)
    assert _merge(first, "r-1", seed_id).ok
    before = git("rev-parse", "dar-plan/demo", cwd=Path(plan_origin))

    result = _merge(second, "r-2", seed_id)
    assert not result.ok
    assert result.reason == "merge conflict in README.md"
    assert git("rev-parse", "dar-plan/demo", cwd=Path(plan_origin)) == before
