"""Run identifiers."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime

RUN_ID_PATTERN = re.compile(r"^r-\d{14}-[0-9a-f]{8}$")


def new_run_id(now: datetime | None = None) -> str:
    """Return a sortable, unique run id like ``r-20261214093000-a1b2c3d4``.

    Eight hex characters (32 bits) of randomness: with only four, 500 ids made in
    the same second collided by the birthday paradox (caught by a test).
    """
    moment = now or datetime.now(UTC)
    return f"r-{moment.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"


def is_run_id(value: str) -> bool:
    return bool(RUN_ID_PATTERN.match(value))
