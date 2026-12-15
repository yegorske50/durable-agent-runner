"""Per-repo config and run ids."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from durable_agent_runner.config import ConfigError, load_config
from durable_agent_runner.ids import new_run_id


def test_applies_config_defaults(tmp_path: Path) -> None:
    (tmp_path / ".dar.yaml").write_text("quality_gate: pytest\n")
    config = load_config(tmp_path)
    assert (config.model, config.max_turns, config.max_budget_usd) == ("sonnet", 40, None)


def test_names_path_when_config_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"no \.dar\.yaml found"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("quality_gate: pytest\nunknown: 1\n", "unknown"),
        ("quality_gate: pytest\nmax_turns: 500\n", "max_turns"),
        ("quality_gate: ''\n", "quality_gate"),
        ("- a list\n", "mapping"),
        ("quality_gate: [\n", "not valid YAML"),
    ],
)
def test_rejects_invalid_config(tmp_path: Path, body: str, message: str) -> None:
    (tmp_path / ".dar.yaml").write_text(body)
    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


def test_generates_valid_unique_run_ids() -> None:
    run_ids = {new_run_id() for _ in range(500)}
    assert len(run_ids) == 500
    assert all(re.fullmatch(r"r-\d{14}-[0-9a-f]{8}", r) for r in run_ids)
