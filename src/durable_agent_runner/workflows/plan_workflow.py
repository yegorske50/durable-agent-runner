"""PlanRunWorkflow: run a plan's steps, each as an AgentRunWorkflow.

Steps form a dependency graph (see ``schedule.py``). Every step whose
dependencies have finished starts at once as its own child workflow, up to
``max_parallel`` at a time, each in its own container and branched from the
plan's integration branch as it stood when the step started. A successful step
is merged back into that branch; the merge retries against the latest tip when
a parallel step pushed first.

When a step fails, no new steps start. Steps already running are allowed to
finish, so their work still lands, and the plan ends ``blocked``. Starting the
plan again resumes it: steps recorded as completed on the integration branch
are skipped, so finished work is never re-run.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from .. import schedule
    from ..outcomes import Outcome
    from .models import PlanInput, PlanOutput, PlanStepInput, RunInput, RunOutput, StepStatus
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
        deps = schedule.resolve([(s.id, s.depends_on) for s in inp.steps])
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

        steps = {s.id: s for s in inp.steps}
        status = {s.step_id: s for s in self._steps}
        finished: set[str] = set()
        for step_id in deps:
            if step_id in done:
                status[step_id].state = "skipped"
                status[step_id].reason = "already completed"
                finished.add(step_id)

        failures: dict[str, str] = {}
        running: dict[str, asyncio.Task[RunOutput]] = {}
        limit = max(1, inp.max_parallel)
        while True:
            if not failures:
                started = finished | running.keys()
                for step_id in schedule.ready(deps, finished, started)[: limit - len(running)]:
                    running[step_id] = asyncio.create_task(
                        self._run_step(inp, branch, steps[step_id], status[step_id])
                    )
            if not running:
                break
            await workflow.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            # Walk the dict, not the set wait returns, so replay order is deterministic.
            for step_id, task in list(running.items()):
                if not task.done():
                    continue
                del running[step_id]
                result = task.result()
                if result.outcome == Outcome.SUCCEEDED and result.delivered:
                    status[step_id].state = "completed"
                    finished.add(step_id)
                else:
                    status[step_id].state = "blocked"
                    failures[step_id] = f"step {step_id} ({result.outcome}): {result.reason}"

        if failures:
            blocked = [s.id for s in inp.steps if s.id in failures]
            return PlanOutput(
                plan_id=inp.plan_id,
                status="blocked",
                reason="; ".join(failures[step_id] for step_id in blocked),
                blocked_step=blocked[0],
                blocked_steps=blocked,
                steps=self._steps,
            )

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

    async def _run_step(
        self, inp: PlanInput, branch: str, step: PlanStepInput, status: StepStatus
    ) -> RunOutput:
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
        return result
