"""PlanRunWorkflow: run a seeds plan one step at a time until nothing is left.

The loop is simple: ask seeds for the next ready issue, run it as an
AgentRunWorkflow (its own clone and container, branched from the plan branch),
and on success merge it back and close the issue. The first failed step stops
the plan as ``blocked``. Starting the plan again resumes it for free: closed
issues are never "ready", so finished steps are never re-run.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, Literal

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ..seeds import PlanStep
    from .models import PlanInput, PlanOutput, RunInput, StepStatus
    from .plan_activities import PlanActivities
    from .run_workflow import AgentRunWorkflow

MAX_STEPS = 100  # a guard against a plan that never runs out of ready issues


@workflow.defn
class PlanRunWorkflow:
    def __init__(self) -> None:
        self._steps: list[StepStatus] = []

    @workflow.query
    def status(self) -> list[StepStatus]:
        return self._steps

    @workflow.run
    async def run(self, inp: PlanInput) -> PlanOutput:
        branch = await _call(
            PlanActivities.ensure_plan_branch, inp.source, inp.base_branch, inp.plan
        )
        for _ in range(MAX_STEPS):
            nxt = await _call(PlanActivities.next_step, inp.source, inp.plan)
            if nxt.step is None:
                break
            status = await self._run_step(inp, branch, nxt.step)
            if status.state == "blocked":
                return self._done(inp, "blocked", f"{status.seed_id}: {status.reason}")
        else:
            return self._done(inp, "blocked", f"stopped after {MAX_STEPS} steps")

        if nxt.open_left:
            reason = f"{nxt.open_left} open issue(s) left but none is ready; check their deps"
            return self._done(inp, "blocked", reason)
        pr_url = None
        if inp.open_pr and self._steps:
            pr_url = await _call(PlanActivities.open_plan_pr, inp.source, inp.base_branch, inp.plan)
        return self._done(inp, "succeeded", f"{len(self._steps)} step(s) merged", pr_url)

    async def _run_step(self, inp: PlanInput, branch: str, step: PlanStep) -> StepStatus:
        run_id = await _call(PlanActivities.new_run_id)
        status = StepStatus(seed_id=step.seed_id, title=step.title, run_id=run_id)
        self._steps.append(status)
        result = await workflow.execute_child_workflow(
            AgentRunWorkflow.run,
            RunInput(
                run_id=run_id,
                source=inp.source,
                task=step.task,
                base_branch=branch,
                sandboxed=inp.sandboxed,
                deliver="plan_branch",
                plan=inp.plan,
                seed_id=step.seed_id,
            ),
            id=f"run-{run_id}",
        )
        status.state = "completed" if result.delivered else "blocked"
        status.reason = f"{result.outcome}: {result.reason}"
        return status

    def _done(
        self,
        inp: PlanInput,
        status: Literal["succeeded", "blocked"],
        reason: str,
        pr_url: str | None = None,
    ) -> PlanOutput:
        return PlanOutput(inp.plan, status, reason, pr_url, self._steps)


async def _call[T](activity: Callable[..., Awaitable[T]], *args: Any) -> T:
    """Run a short plan activity with the shared timeout and retry policy."""
    return await workflow.execute_activity_method(
        activity,
        args=list(args),
        start_to_close_timeout=timedelta(minutes=10),
        retry_policy=RetryPolicy(maximum_attempts=3),
    )
