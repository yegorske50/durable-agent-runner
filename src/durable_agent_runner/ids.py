"""Run identifiers."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime


def new_run_id(now: datetime | None = None) -> str:
    """Return a sortable, unique run id like ``r-20261214093000-a1b2c3d4``.

    Eight hex characters (32 bits) of randomness: with only four, 500 ids made in
    the same second collided by the birthday paradox (caught by a test).
    """
    moment = now or datetime.now(UTC)
    return f"r-{moment.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"
