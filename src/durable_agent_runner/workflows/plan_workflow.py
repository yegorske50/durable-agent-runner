"""PlanRunWorkflow: run a plan's steps in order, each as an AgentRunWorkflow.

Each step runs in its own container, branched from the plan's integration
branch, and is merged back into it on success. The first failed step stops the
plan as ``blocked``. Starting the plan again resumes it: steps already recorded
as completed on the integration branch are skipped, so finished work is never
re-run.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ..outcomes import Outcome
    from .models import PlanInput, PlanOutput, RunInput, StepStatus
    from .plan_activities import PlanActivities
    from .run_workflow import AgentRunWorkflow

RETRY = RetryPolicy(maximum_attempts=3)
TIMEOUT = timedelta(minutes=10)


@workflow.defn
class PlanRunWorkflow:
    def __init__(self) -> None:
        self._steps: list[StepStatus] = []

    @workflow.query
    def status(self) -> list[StepStatus]:
        return self._steps

    @workflow.run
    async def run(self, inp: PlanInput) -> PlanOutput:
        self._steps = [StepStatus(step_id=s.id, title=s.title) for s in inp.steps]
        branch = await workflow.execute_activity_method(
            PlanActivities.ensure_plan_branch,
            args=[inp.source, inp.base_branch, inp.plan_id],
            start_to_close_timeout=TIMEOUT,
            retry_policy=RETRY,
        )
        done = set(
            await workflow.execute_activity_method(
                PlanActivities.completed_steps,
                args=[inp.source, inp.plan_id],
                start_to_close_timeout=TIMEOUT,
                retry_policy=RETRY,
            )
        )

        for step, status in zip(inp.steps, self._steps, strict=True):
            if step.id in done:
                status.state = "skipped"
                status.reason = "already completed"
                continue
            run_id = await workflow.execute_activity_method(
                PlanActivities.new_run_id, start_to_close_timeout=TIMEOUT, retry_policy=RETRY
            )
            status.state, status.run_id = "running", run_id
            result = await workflow.execute_child_workflow(
                AgentRunWorkflow.run,
                RunInput(
                    run_id=run_id,
                    source=inp.source,
                    task=f"{step.title}\n\n{step.task}",
                    base_branch=branch,
                    sandboxed=inp.sandboxed,
                    deliver="plan_branch",
                    plan_id=inp.plan_id,
                    step_id=step.id,
                    title=step.title,
                ),
                id=f"run-{run_id}",
            )
            status.reason = result.reason
            if result.outcome != Outcome.SUCCEEDED or not result.delivered:
                status.state = "blocked"
                return PlanOutput(
                    plan_id=inp.plan_id,
                    status="blocked",
                    reason=f"step {step.id} ({result.outcome}): {result.reason}",
                    blocked_step=step.id,
                    steps=self._steps,
                )
            status.state = "completed"

        pr_url = None
        if inp.open_pr:
            pr_url = await workflow.execute_activity_method(
                PlanActivities.open_plan_pr,
                args=[inp.source, inp.base_branch, inp.plan_id, inp.title],
                start_to_close_timeout=TIMEOUT,
                retry_policy=RETRY,
            )
        return PlanOutput(
            plan_id=inp.plan_id,
            status="succeeded",
            reason=f"all {len(inp.steps)} steps completed",
            pr_url=pr_url,
            steps=self._steps,
        )
