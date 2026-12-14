from __future__ import annotations

from pathlib import Path

import pytest

from durable_agent_runner.events import (
    EVENT_KINDS,
    REQUIRED_DATA,
    Event,
    EventFormatError,
    append_event,
    parse_line,
    read_events,
    truncate,
)

SAMPLE: dict[str, dict[str, object]] = {
    "started": {"model": "sonnet", "max_turns": 5},
    "assistant_text": {"text": "hi"},
    "tool_use": {"tool_use_id": "t1", "name": "Bash", "input": {"command": "ls"}},
    "tool_result": {"tool_use_id": "t1", "is_error": False, "content": "ok"},
    "rate_limited": {"resets_at": None},
    "result": {
        "is_error": False,
        "num_turns": 1,
        "input_tokens": 1,
        "output_tokens": 2,
        "session_id": "s",
    },
    "error": {"message": "boom"},
}


def test_every_kind_has_required_fields_defined() -> None:
    assert set(REQUIRED_DATA) == set(EVENT_KINDS)


@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_round_trips_every_event_kind(kind: str, tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    event = Event.now(0, kind, SAMPLE[kind])  # type: ignore[arg-type]
    append_event(path, event)
    assert read_events(path) == [event]


def test_rejects_missing_data_keys() -> None:
    with pytest.raises(EventFormatError, match="missing data keys: text"):
        parse_line('{"seq":0,"ts":"x","kind":"assistant_text","data":{}}', 7)


def test_reports_line_number_of_malformed_event(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(Event.now(0, "error", {"message": "a"}).to_line() + "\nnot json\n")
    with pytest.raises(EventFormatError) as info:
        read_events(path)
    assert info.value.line_number == 2


def test_rejects_unknown_kind_and_non_objects() -> None:
    with pytest.raises(EventFormatError):
        parse_line('{"seq":0,"ts":"x","kind":"nope","data":{}}')
    with pytest.raises(EventFormatError, match="not a JSON object"):
        parse_line("[1, 2]")


def test_reads_missing_file_as_empty(tmp_path: Path) -> None:
    assert read_events(tmp_path / "absent.jsonl") == []


def test_exposes_session_id_only_when_present() -> None:
    assert (
        Event.now(0, "rate_limited", {"resets_at": None, "session_id": "abc"}).session_id == "abc"
    )
    assert Event.now(0, "error", {"message": "x"}).session_id is None


def test_truncates_long_text() -> None:
    assert truncate("abc", 5) == "abc"
    assert truncate("x" * 10, 4).startswith("xxxx... [6 more chars]")
