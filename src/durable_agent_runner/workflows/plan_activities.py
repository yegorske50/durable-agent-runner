"""Activities for plans: run ids, the integration branch, progress, and the final PR."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from temporalio import activity

from .. import delivery, gitops, ids
from ..plan import plan_branch


class PlanActivities:
    @activity.defn(name="new_run_id")
    async def new_run_id(self) -> str:
        # Workflows must be deterministic, so randomness lives in an activity.
        return ids.new_run_id()

    @activity.defn(name="ensure_plan_branch")
    async def ensure_plan_branch(self, source: str, base_branch: str, plan_id: str) -> str:
        return await asyncio.to_thread(delivery.ensure_plan_branch, source, base_branch, plan_id)

    @activity.defn(name="completed_steps")
    async def completed_steps(self, source: str, plan_id: str) -> list[str]:
        return await asyncio.to_thread(delivery.completed_steps, source, plan_id)

    @activity.defn(name="open_plan_pr")
    async def open_plan_pr(self, source: str, base_branch: str, plan_id: str, title: str) -> str:
        def _open() -> str:
            with gitops.temporary_clone(source, plan_branch(plan_id)) as repo:
                with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as body:
                    body.write(
                        f"All steps of plan `{plan_id}` completed by durable-agent-runner.\n"
                    )
                return delivery.open_pr(
                    repo, base_branch, plan_branch(plan_id), title, Path(body.name)
                )

        return await asyncio.to_thread(_open)
