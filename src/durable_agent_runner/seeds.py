"""Plans live in seeds, the git-native issue tracker (the ``sd`` CLI).

A plan is a seeds label. Its steps are the open issues with that label, and
``sd dep add`` orders them. Progress is just issue status: when a step's code
is merged into the plan branch, its issue is closed in the same commit. So the
plan's state is always in git, next to the code it describes.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class SeedsError(RuntimeError):
    """An ``sd`` command failed."""


@dataclass(frozen=True)
class PlanStep:
    seed_id: str
    title: str
    description: str

    @property
    def task(self) -> str:
        """The prompt the agent gets for this step."""
        return f"{self.title}\n\n{self.description}".strip()


def sd(args: list[str], repo: Path) -> dict[str, Any]:
    """Run ``sd <args> --json`` in ``repo`` and return its JSON payload."""
    proc = subprocess.run(
        ["sd", *args, "--json"], cwd=repo, capture_output=True, text=True, check=False
    )
    try:
        payload: dict[str, Any] = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"success": False, "error": proc.stderr.strip() or proc.stdout.strip()}
    if proc.returncode != 0 or not payload.get("success"):
        raise SeedsError(f"sd {' '.join(args)} failed: {payload.get('error')}")
    return payload


def next_step(repo: Path, plan: str) -> PlanStep | None:
    """The next unblocked open issue of the plan: highest priority, then oldest."""
    issues = sd(["ready", "--label", plan, "--limit", "0"], repo)["issues"]
    if not issues:
        return None
    first = min(issues, key=lambda issue: (issue["priority"], issue["createdAt"]))
    return PlanStep(first["id"], first["title"], first.get("description", ""))


def open_count(repo: Path, plan: str) -> int:
    """Open or in-progress issues left in the plan, blocked or not."""
    return len(sd(["list", "--label", plan, "--limit", "0"], repo)["issues"])


def close(repo: Path, seed_id: str, reason: str) -> None:
    sd(["close", seed_id, "--reason", reason], repo)
