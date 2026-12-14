"""AgentRunWorkflow: one task, one container, one outcome.

prepare -> run_agent -> run_gate -> classify -> deliver -> cleanup

Durability comes from Temporal: if the worker dies mid-step, the step is
retried on another worker. ``run_agent`` heartbeats the agent's session id, so
a retry resumes the same Claude session in the same clone instead of starting
over. A usage limit is a retryable ``RateLimited`` error whose retry delay is
computed from the limit's reset time. Every other agent failure is
non-retryable and is classified instead of retried, so a broken task can't
loop and burn tokens.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from ..outcomes import Outcome
    from .models import AgentOutcome, Delivered, RunInput, RunOutput
    from .run_activities import RATE_LIMITED_ERROR, RunActivities

SHORT_RETRY = RetryPolicy(maximum_attempts=3)
NO_RETRY = RetryPolicy(maximum_attempts=1)
AGENT_RETRY = RetryPolicy(
    maximum_attempts=10,
    initial_interval=timedelta(seconds=5),
    non_retryable_error_types=["AgentInfraError"],
)


@workflow.defn
class AgentRunWorkflow:
    def __init__(self) -> None:
        self._stage = "pending"

    @workflow.query
    def stage(self) -> str:
        return self._stage

    @workflow.run
    async def run(self, inp: RunInput) -> RunOutput:
        self._stage = "preparing"
        prep = await workflow.execute_activity_method(
            RunActivities.prepare,
            inp,
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=SHORT_RETRY,
        )

        agent: AgentOutcome | None = None
        gate_exit: int | None = None
        cancelled = False
        try:
            self._stage = "agent"
            agent = await workflow.execute_activity_method(
                RunActivities.run_agent,
                args=[inp, prep],
                start_to_close_timeout=timedelta(hours=3),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=AGENT_RETRY,
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            if agent.exit_code == 0:
                self._stage = "gate"
                gate_exit = await workflow.execute_activity_method(
                    RunActivities.run_gate,
                    args=[inp, prep],
                    start_to_close_timeout=timedelta(minutes=35),
                    retry_policy=NO_RETRY,
                )
        except asyncio.CancelledError:
            cancelled = True
        except ActivityError as err:
            if isinstance(err.cause, ApplicationError) and err.cause.type == RATE_LIMITED_ERROR:
                agent = None  # retries exhausted while rate limited; classify says so
            elif _is_cancellation(err):
                cancelled = True
            else:
                raise

        self._stage = "classifying"
        result = await workflow.execute_activity_method(
            RunActivities.classify_run,
            args=[inp, prep, agent, gate_exit, cancelled],
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=SHORT_RETRY,
        )

        delivered = Delivered(ok=False, reason="not delivered")
        if result.outcome == Outcome.SUCCEEDED and inp.deliver != "none":
            self._stage = "delivering"
            delivered = await workflow.execute_activity_method(
                RunActivities.deliver,
                args=[inp, prep, result],
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=SHORT_RETRY,
            )

        await workflow.execute_activity_method(
            RunActivities.cleanup,
            args=[prep, str(result.outcome)],
            start_to_close_timeout=timedelta(minutes=5),
            retry_policy=SHORT_RETRY,
        )
        self._stage = "done"
        reason = (
            result.reason
            if delivered.ok or result.outcome != Outcome.SUCCEEDED
            else (delivered.reason)
        )
        return RunOutput(
            run_id=inp.run_id,
            outcome=str(result.outcome),
            reason=reason,
            branch=prep.branch,
            pr_url=delivered.pr_url,
            merged_into=delivered.merged_into,
            delivered=delivered.ok and result.outcome == Outcome.SUCCEEDED,
        )


def _is_cancellation(err: ActivityError) -> bool:
    from temporalio.exceptions import CancelledError as TemporalCancelled

    return isinstance(err.cause, TemporalCancelled)
