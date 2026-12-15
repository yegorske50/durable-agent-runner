"""Activities for plans: run ids, the integration branch, the next step, the final PR."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from temporalio import activity

from .. import delivery, gitops, ids, seeds
from .models import NextStep


class PlanActivities:
    @activity.defn(name="new_run_id")
    async def new_run_id(self) -> str:
        # Workflows must be deterministic, so randomness lives in an activity.
        return ids.new_run_id()

    @activity.defn(name="ensure_plan_branch")
    async def ensure_plan_branch(self, source: str, base_branch: str, plan: str) -> str:
        return await asyncio.to_thread(delivery.ensure_plan_branch, source, base_branch, plan)

    @activity.defn(name="next_step")
    async def next_step(self, source: str, plan: str) -> NextStep:
        """Ask seeds, on the plan branch, which step is ready next."""

        def _read() -> NextStep:
            with gitops.temporary_clone(source, delivery.plan_branch(plan)) as repo:
                return NextStep(seeds.next_step(repo, plan), seeds.open_count(repo, plan))

        return await asyncio.to_thread(_read)

    @activity.defn(name="open_plan_pr")
    async def open_plan_pr(self, source: str, base_branch: str, plan: str) -> str:
        def _open() -> str:
            branch = delivery.plan_branch(plan)
            with gitops.temporary_clone(source, branch) as repo:
                with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as body:
                    body.write(f"Every step of plan `{plan}` was merged by durable-agent-runner.\n")
                return delivery.open_pr(repo, base_branch, branch, f"Plan: {plan}", Path(body.name))

        return await asyncio.to_thread(_open)
