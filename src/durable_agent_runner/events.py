"""The JSONL event protocol between the runner (inside the sandbox) and the host.

The runner prints exactly one JSON object per line on stdout and nothing else.
Each event has ``seq``, ``ts``, ``kind`` and ``data``; the required ``data`` keys
depend on the kind (see ``REQUIRED_DATA``). The host validates every line, so a
protocol violation is caught at the boundary instead of deep inside the workflow.

Runner exit codes: 0 = finished (a ``result`` event was written last),
2 = rate limited (a ``rate_limited`` event was written last), 1 = anything else.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

EventKind = Literal[
    "started",
    "assistant_text",
    "tool_use",
    "tool_result",
    "rate_limited",
    "result",
    "error",
]
EVENT_KINDS: tuple[str, ...] = get_args(EventKind)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_RATE_LIMITED = 2

REQUIRED_DATA: dict[str, tuple[str, ...]] = {
    "started": ("model", "max_turns"),
    "assistant_text": ("text",),
    "tool_use": ("tool_use_id", "name", "input"),
    "tool_result": ("tool_use_id", "is_error", "content"),
    "rate_limited": ("resets_at",),
    "result": ("is_error", "num_turns", "input_tokens", "output_tokens", "session_id"),
    "error": ("message",),
}

TOOL_RESULT_MAX_CHARS = 4000


class EventFormatError(ValueError):
    """A line from the runner is not a valid event."""

    def __init__(self, line_number: int, message: str) -> None:
        super().__init__(f"line {line_number}: {message}")
        self.line_number = line_number


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Event(BaseModel):
    """One line of the protocol."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seq: int = Field(ge=0)
    ts: str
    kind: EventKind
    data: dict[str, Any]

    @model_validator(mode="after")
    def _check_required_data(self) -> Event:
        missing = [key for key in REQUIRED_DATA[self.kind] if key not in self.data]
        if missing:
            raise ValueError(f"{self.kind} event is missing data keys: {', '.join(missing)}")
        return self

    @classmethod
    def now(cls, seq: int, kind: EventKind, data: dict[str, Any]) -> Event:
        return cls(seq=seq, ts=utc_now_iso(), kind=kind, data=data)

    def to_line(self) -> str:
        return json.dumps(self.model_dump(), separators=(",", ":"), ensure_ascii=False)

    @property
    def session_id(self) -> str | None:
        value = self.data.get("session_id")
        return value if isinstance(value, str) and value else None


def parse_line(line: str, line_number: int = 1) -> Event:
    """Parse one protocol line, raising ``EventFormatError`` with the line number."""
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise EventFormatError(line_number, f"not JSON: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise EventFormatError(line_number, "not a JSON object")
    try:
        return Event.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise EventFormatError(line_number, f"{first['loc']}: {first['msg']}") from exc


def append_event(path: Path, event: Event) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event.to_line() + "\n")
        handle.flush()


def read_events(path: Path) -> list[Event]:
    if not path.exists():
        return []
    events: list[Event] = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if line.strip():
                events.append(parse_line(line, number))
    return events


def truncate(text: str, limit: int = TOOL_RESULT_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"
