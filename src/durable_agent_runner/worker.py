"""The worker service: hosts both workflows and all activities on one task queue."""

from __future__ import annotations

import os
from datetime import timedelta

from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

from .retry import DEFAULT_MIN_DELAY, UNKNOWN_RESET_DELAY
from .workflows.models import TASK_QUEUE
from .workflows.plan_activities import PlanActivities
from .workflows.plan_workflow import PlanRunWorkflow
from .workflows.run_activities import RunActivities
from .workflows.run_workflow import AgentRunWorkflow

DEFAULT_ADDRESS = "localhost:7233"
# Cancellation reaches an activity only on a heartbeat that is actually sent to the
# server. Capping the throttle keeps `dar cancel` latency to a few seconds.
HEARTBEAT_THROTTLE = timedelta(seconds=5)


def temporal_address() -> str:
    return os.environ.get("DAR_TEMPORAL_ADDRESS", DEFAULT_ADDRESS)


async def connect(address: str | None = None) -> Client:
    # The pydantic converter carries both dataclasses and pydantic models (RunResult).
    return await Client.connect(
        address or temporal_address(), data_converter=pydantic_data_converter
    )


def build_worker(
    client: Client,
    *,
    task_queue: str = TASK_QUEUE,
    runner_cmd: list[str] | None = None,
    min_rate_limit_delay: timedelta = DEFAULT_MIN_DELAY,
    unknown_reset_delay: timedelta = UNKNOWN_RESET_DELAY,
) -> Worker:
    runs = RunActivities(
        runner_cmd=runner_cmd,
        min_rate_limit_delay=min_rate_limit_delay,
        unknown_reset_delay=unknown_reset_delay,
    )
    plans = PlanActivities()
    return Worker(
        client,
        task_queue=task_queue,
        max_heartbeat_throttle_interval=HEARTBEAT_THROTTLE,
        workflows=[AgentRunWorkflow, PlanRunWorkflow],
        activities=[
            runs.prepare,
            runs.run_agent,
            runs.run_gate,
            runs.classify_run,
            runs.deliver,
            runs.cleanup,
            plans.new_run_id,
            plans.ensure_plan_branch,
            plans.completed_steps,
            plans.open_plan_pr,
        ],
    )


async def run_worker(address: str | None = None) -> None:
    client = await connect(address)
    await build_worker(client).run()
