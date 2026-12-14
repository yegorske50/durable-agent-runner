"""Computed retry delays for usage limits.

When the runner hits a usage limit it reports when the window resets. The
agent activity then fails with a ``RateLimited`` error whose
``next_retry_delay`` is this computed value, so Temporal sleeps until the
limit resets instead of retrying on a fixed backoff and burning attempts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

RESET_MARGIN = timedelta(seconds=60)
DEFAULT_MIN_DELAY = timedelta(minutes=5)
UNKNOWN_RESET_DELAY = timedelta(minutes=30)
MAX_DELAY = timedelta(hours=6)


def parse_resets_at(value: object) -> datetime | None:
    """Accept an ISO-8601 string or a Unix timestamp; return an aware UTC datetime."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, tz=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def rate_limit_delay(
    resets_at: object,
    now: datetime,
    min_delay: timedelta = DEFAULT_MIN_DELAY,
    unknown_delay: timedelta = UNKNOWN_RESET_DELAY,
) -> timedelta:
    """How long to wait before retrying the agent.

    Known reset time: wait until it passes, plus a margin, but never less
    than ``min_delay`` nor more than ``MAX_DELAY``. Unknown: ``unknown_delay``.
    """
    reset = parse_resets_at(resets_at)
    if reset is None:
        return max(unknown_delay, min_delay)
    wait = reset - now + RESET_MARGIN
    return min(max(wait, min_delay), MAX_DELAY)
