from __future__ import annotations

from typing import Any

from durable_agent_runner.classify import ClassifyInputs, classify
from durable_agent_runner.events import Event
from durable_agent_runner.outcomes import Outcome

RESULT = Event.now(
    1,
    "result",
    {"is_error": False, "num_turns": 1, "input_tokens": 1, "output_tokens": 1, "session_id": "s"},
)


def _inputs(**overrides: Any) -> ClassifyInputs:
    base: dict[str, Any] = {
        "cancelled": False,
        "runner_exit_code": 0,
        "events": [RESULT],
        "porcelain": "",
        "commits_ahead": 1,
        "gate_exit_code": 0,
    }
    base.update(overrides)
    return ClassifyInputs(**base)


def test_classifies_success() -> None:
    verdict = classify(_inputs())
    assert verdict.outcome == Outcome.SUCCEEDED
    assert verdict.reason == "1 commit(s), quality gate passed"


def test_classifies_cancelled_before_everything() -> None:
    assert classify(_inputs(cancelled=True, runner_exit_code=1)).outcome == Outcome.CANCELLED


def test_classifies_rate_limited_from_event_with_reset_time() -> None:
    limited = Event.now(0, "rate_limited", {"resets_at": "2026-12-14T10:00:00Z"})
    verdict = classify(_inputs(events=[limited], runner_exit_code=2))
    assert verdict.outcome == Outcome.RATE_LIMITED
    assert "2026-12-14T10:00:00Z" in verdict.reason


def test_rate_limit_beats_crash_when_exit_code_says_so() -> None:
    assert classify(_inputs(events=[], runner_exit_code=2)).outcome == Outcome.RATE_LIMITED


def test_classifies_nonzero_exit_as_crashed() -> None:
    verdict = classify(_inputs(runner_exit_code=1))
    assert verdict.outcome == Outcome.CRASHED
    assert verdict.reason == "runner exited with code 1"


def test_classifies_missing_result_as_crashed() -> None:
    verdict = classify(_inputs(events=[]))
    assert verdict.reason == "runner wrote no result event"


def test_dirty_tree_beats_commits() -> None:
    verdict = classify(_inputs(porcelain=" M a.py\n?? b.py\n", commits_ahead=3))
    assert verdict.outcome == Outcome.DROPPED
    assert verdict.reason == "2 uncommitted path(s): a.py"


def test_classifies_no_commits_as_no_changes() -> None:
    assert classify(_inputs(commits_ahead=0)).outcome == Outcome.NO_CHANGES


def test_classifies_failing_gate() -> None:
    verdict = classify(_inputs(gate_exit_code=124))
    assert verdict.outcome == Outcome.GATE_FAILED
    assert "124" in verdict.reason
