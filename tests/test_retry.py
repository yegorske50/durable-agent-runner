from __future__ import annotations

from datetime import UTC, datetime, timedelta

from durable_agent_runner.retry import (
    MAX_DELAY,
    RESET_MARGIN,
    UNKNOWN_RESET_DELAY,
    parse_resets_at,
    rate_limit_delay,
)

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def test_waits_until_reset_plus_margin() -> None:
    reset = NOW + timedelta(hours=2)
    assert rate_limit_delay(reset.isoformat(), NOW) == timedelta(hours=2) + RESET_MARGIN


def test_accepts_unix_timestamp_from_the_sdk() -> None:
    reset = NOW + timedelta(minutes=40)
    assert rate_limit_delay(int(reset.timestamp()), NOW) == timedelta(minutes=40) + RESET_MARGIN


def test_never_waits_less_than_the_minimum() -> None:
    past = (NOW - timedelta(minutes=10)).isoformat()
    assert rate_limit_delay(past, NOW, min_delay=timedelta(minutes=5)) == timedelta(minutes=5)


def test_caps_very_long_waits() -> None:
    far = (NOW + timedelta(days=3)).isoformat()
    assert rate_limit_delay(far, NOW) == MAX_DELAY


def test_unknown_reset_uses_default() -> None:
    assert rate_limit_delay(None, NOW) == UNKNOWN_RESET_DELAY
    assert rate_limit_delay("not a date", NOW) == UNKNOWN_RESET_DELAY


def test_parses_naive_and_zulu_strings_as_utc() -> None:
    assert parse_resets_at("2026-12-14T10:00:00") == datetime(2026, 12, 14, 10, tzinfo=UTC)
    assert parse_resets_at("2026-12-14T10:00:00Z") == datetime(2026, 12, 14, 10, tzinfo=UTC)
    assert parse_resets_at(True) is None
