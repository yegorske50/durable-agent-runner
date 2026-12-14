"""The `dar` CLI commands that read local run data, and its error handling."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from durable_agent_runner import paths
from durable_agent_runner.cli import app
from durable_agent_runner.events import Event, append_event
from durable_agent_runner.outcomes import Outcome, RunResult

runner = CliRunner()


def _result(run_id: str, outcome: Outcome, tokens: int = 10) -> RunResult:
    result = RunResult(
        run_id=run_id,
        task="t",
        source="s",
        outcome=outcome,
        reason="r",
        base_branch="main",
        base_sha="a",
        branch=f"dar/{run_id}",
        input_tokens=tokens,
        output_tokens=tokens,
        cost_usd=0.5,
        started_at="2026-12-14T00:00:00Z",
        finished_at="2026-12-14T00:01:00Z",
        duration_s=60.0,
    )
    result.write(paths.run_dir(run_id) / paths.RESULT_FILE)
    return result


def test_list_shows_finished_and_running_runs() -> None:
    _result("r-1", Outcome.SUCCEEDED)
    paths.run_dir("r-2")
    out = runner.invoke(app, ["list"])
    assert out.exit_code == 0
    assert "r-2  running" in out.stdout
    assert "r-1  succeeded" in out.stdout


def test_show_prints_result_and_reports_missing_runs() -> None:
    _result("r-1", Outcome.GATE_FAILED)
    assert '"outcome": "gate_failed"' in runner.invoke(app, ["show", "r-1"]).stdout
    missing = runner.invoke(app, ["show", "r-404"])
    assert missing.exit_code == 1
    assert "no result yet for r-404" in missing.stderr


def test_tail_prints_one_line_per_event() -> None:
    events = paths.run_dir("r-1") / paths.EVENTS_FILE
    append_event(events, Event.now(0, "assistant_text", {"text": "looking at the repo\nmore"}))
    append_event(
        events, Event.now(1, "tool_use", {"tool_use_id": "t", "name": "Bash", "input": {}})
    )
    out = runner.invoke(app, ["tail", "r-1"])
    assert out.stdout.splitlines() == [
        "   0 assistant_text  looking at the repo",
        "   1 tool_use        Bash",
    ]


def test_stats_counts_outcomes_and_tokens() -> None:
    _result("r-1", Outcome.SUCCEEDED, tokens=5)
    _result("r-2", Outcome.SUCCEEDED, tokens=5)
    _result("r-3", Outcome.CRASHED, tokens=5)
    out = runner.invoke(app, ["stats"]).stdout
    assert "succeeded      2" in out
    assert "runs: 3  tokens: 30  estimated cost: $1.50" in out


def test_plan_run_reports_invalid_plan_in_one_line(tmp_path: Path) -> None:
    out = runner.invoke(app, ["plan", "run", str(tmp_path / "missing.yaml"), "repo"])
    assert out.exit_code == 1
    assert out.stderr.startswith("error: plan file not found")


def test_reports_unreachable_temporal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAR_TEMPORAL_ADDRESS", "localhost:1")
    out = runner.invoke(app, ["cancel", "r-1"])
    assert out.exit_code == 1
    assert "cannot reach Temporal" in out.stderr
