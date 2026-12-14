"""Per-repository settings, read from ``.dar.yaml`` at the target repo's root."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONFIG_FILENAME = ".dar.yaml"


class ConfigError(ValueError):
    """The target repo's ``.dar.yaml`` is missing or invalid."""


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality_gate: str = Field(min_length=1)
    base_branch: str = Field(default="main", min_length=1)
    model: str = Field(default="sonnet", min_length=1)
    max_turns: int = Field(default=40, ge=1, le=200)
    max_budget_usd: float | None = Field(default=None, gt=0)
    extra_instructions: str = Field(default="", max_length=4000)


def load_config(repo: Path) -> ProjectConfig:
    path = repo / CONFIG_FILENAME
    if not path.is_file():
        raise ConfigError(f"no {CONFIG_FILENAME} found at {path}; add one with a quality_gate")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a mapping of keys to values")
    try:
        return ProjectConfig.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        key = ".".join(str(part) for part in first["loc"]) or "(root)"
        raise ConfigError(f"{path}: {key}: {first['msg']}") from exc
