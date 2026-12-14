"""Decide how a run ended. Pure: no git, no files, no clock.

The rules run in order and the first match wins. The order encodes priority:
a cancel beats everything; a rate limit beats a crash (the crash is a
symptom); a dirty tree beats commits (committed work is incomplete if
something was left uncommitted).
"""

from __future__ import annotations

from pydantic import BaseModel

from .events import EXIT_OK, EXIT_RATE_LIMITED, Event
from .outcomes import Outcome


class ClassifyInputs(BaseModel):
    cancelled: bool
    runner_exit_code: int | None
    events: list[Event]
    porcelain: str
    commits_ahead: int
    gate_exit_code: int | None


class Classification(BaseModel):
    outcome: Outcome
    reason: str


def classify(inputs: ClassifyInputs) -> Classification:
    last = inputs.events[-1] if inputs.events else None
    has_result = any(event.kind == "result" for event in inputs.events)

    if inputs.cancelled:
        return Classification(outcome=Outcome.CANCELLED, reason="cancelled by user")

    if (last is not None and last.kind == "rate_limited") or (
        inputs.runner_exit_code == EXIT_RATE_LIMITED
    ):
        resets = last.data.get("resets_at") if last and last.kind == "rate_limited" else None
        return Classification(
            outcome=Outcome.RATE_LIMITED,
            reason=f"usage limit reached; resets at {resets or 'unknown'}",
        )

    if inputs.runner_exit_code != EXIT_OK:
        return Classification(
            outcome=Outcome.CRASHED,
            reason=f"runner exited with code {inputs.runner_exit_code}",
        )
    if not has_result:
        return Classification(outcome=Outcome.CRASHED, reason="runner wrote no result event")

    dirty = [line[3:] for line in inputs.porcelain.splitlines() if line.strip()]
    if dirty:
        return Classification(
            outcome=Outcome.DROPPED,
            reason=f"{len(dirty)} uncommitted path(s): {dirty[0]}",
        )

    if inputs.commits_ahead == 0:
        return Classification(outcome=Outcome.NO_CHANGES, reason="agent made no commits")

    if inputs.gate_exit_code != 0:
        return Classification(
            outcome=Outcome.GATE_FAILED,
            reason=f"quality gate exited with code {inputs.gate_exit_code}; see gate.log",
        )

    return Classification(
        outcome=Outcome.SUCCEEDED,
        reason=f"{inputs.commits_ahead} commit(s), quality gate passed",
    )
