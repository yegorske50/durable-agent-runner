"""Activities for one run: prepare, run the agent, gate, classify, deliver, clean up.

All I/O lives here; the workflow only orchestrates. Each activity is safe to
retry: ``prepare`` reuses an existing clone, ``classify`` overwrites
``result.json``, and ``deliver`` pushes idempotently.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .. import agent_process, delivery, gate, gitops, paths
from ..classify import ClassifyInputs, classify
from ..config import load_config
from ..events import EXIT_RATE_LIMITED, Event, read_events, utc_now_iso
from ..outcomes import Outcome, RunResult
from ..plan import plan_branch
from ..retry import DEFAULT_MIN_DELAY, UNKNOWN_RESET_DELAY, rate_limit_delay
from .models import AgentOutcome, Delivered, Prepared, RunInput

RATE_LIMITED_ERROR = "RateLimited"
HEARTBEAT_EVERY_S = 15.0


@dataclass
class RunActivities:
    """Activity implementations. ``runner_cmd`` lets tests run a scripted fake agent."""

    runner_cmd: list[str] | None = None
    min_rate_limit_delay: timedelta = DEFAULT_MIN_DELAY
    unknown_reset_delay: timedelta = UNKNOWN_RESET_DELAY

    @activity.defn(name="prepare")
    async def prepare(self, inp: RunInput) -> Prepared:
        run_dir = paths.run_dir(inp.run_id)
        repo = run_dir / paths.REPO_DIR
        base_sha = await asyncio.to_thread(
            gitops.clone_for_run, inp.source, inp.base_branch, inp.run_id, repo
        )
        config = load_config(repo)
        return Prepared(
            repo=str(repo),
            run_dir=str(run_dir),
            base_sha=base_sha,
            branch=gitops.run_branch(inp.run_id),
            quality_gate=config.quality_gate,
            model=config.model,
            max_turns=config.max_turns,
            max_budget_usd=config.max_budget_usd,
            extra_instructions=config.extra_instructions,
            started_at=utc_now_iso(),
        )

    @activity.defn(name="run_agent")
    async def run_agent(self, inp: RunInput, prep: Prepared) -> AgentOutcome:
        info = activity.info()
        details = info.heartbeat_details
        resume = str(details[0]) if details and details[0] else None
        latest: dict[str, str | None] = {"session": resume}

        async def on_event(event: Event) -> None:
            latest["session"] = event.session_id or latest["session"]
            activity.heartbeat(latest["session"])

        settings = {
            "DAR_TASK": inp.task,
            "DAR_GATE": prep.quality_gate,
            "DAR_MODEL": prep.model,
            "DAR_MAX_TURNS": str(prep.max_turns),
            "DAR_EXTRA_INSTRUCTIONS": prep.extra_instructions,
            "DAR_SANDBOXED": "1" if inp.sandboxed else "0",
        }
        if prep.max_budget_usd is not None:
            settings["DAR_MAX_BUDGET_USD"] = str(prep.max_budget_usd)
        if resume:
            settings["DAR_RESUME_SESSION"] = resume

        ticker = asyncio.create_task(_heartbeat_forever(latest))
        try:
            result = await agent_process.run_agent(
                run_id=inp.run_id,
                repo=Path(prep.repo),
                run_dir=Path(prep.run_dir),
                settings=settings,
                sandboxed=inp.sandboxed,
                runner_cmd=self.runner_cmd,
                on_event=on_event,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ApplicationError(
                f"could not run the agent: {exc}", type="AgentInfraError", non_retryable=True
            ) from exc
        finally:
            ticker.cancel()

        if result.exit_code == EXIT_RATE_LIMITED:
            delay = rate_limit_delay(
                result.resets_at,
                datetime.now(UTC),
                min_delay=self.min_rate_limit_delay,
                unknown_delay=self.unknown_reset_delay,
            )
            activity.logger.info("rate limited; retrying in %s", delay)
            raise ApplicationError(
                f"usage limit reached; retrying in {delay}",
                result.session_id,
                type=RATE_LIMITED_ERROR,
                next_retry_delay=delay,
            )
        return AgentOutcome(result.exit_code, result.session_id, info.attempt)

    @activity.defn(name="run_gate")
    async def run_gate(self, inp: RunInput, prep: Prepared) -> int:
        return await gate.run_gate(
            run_id=inp.run_id,
            repo=Path(prep.repo),
            command=prep.quality_gate,
            log_path=Path(prep.run_dir) / paths.GATE_LOG,
            sandboxed=inp.sandboxed,
        )

    @activity.defn(name="classify")
    async def classify_run(
        self,
        inp: RunInput,
        prep: Prepared,
        agent: AgentOutcome | None,
        gate_exit_code: int | None,
        cancelled: bool,
    ) -> RunResult:
        repo, run_dir = Path(prep.repo), Path(prep.run_dir)
        events = read_events(run_dir / paths.EVENTS_FILE)
        verdict = classify(
            ClassifyInputs(
                cancelled=cancelled,
                runner_exit_code=agent.exit_code if agent else EXIT_RATE_LIMITED,
                events=events,
                porcelain=gitops.porcelain(repo),
                commits_ahead=gitops.commits_ahead(repo, prep.base_sha),
                gate_exit_code=gate_exit_code,
            )
        )
        usage = next((e.data for e in reversed(events) if e.kind == "result"), {})
        finished = utc_now_iso()
        result = RunResult(
            run_id=inp.run_id,
            task=inp.task,
            source=inp.source,
            plan_id=inp.plan_id,
            step_id=inp.step_id,
            outcome=verdict.outcome,
            reason=verdict.reason,
            base_branch=inp.base_branch,
            base_sha=prep.base_sha,
            branch=prep.branch,
            head_sha=gitops.head_sha(repo),
            commits_ahead=gitops.commits_ahead(repo, prep.base_sha),
            gate_exit_code=gate_exit_code,
            runner_exit_code=agent.exit_code if agent else None,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            cost_usd=usage.get("total_cost_usd"),
            session_id=agent.session_id if agent else None,
            attempts=agent.attempts if agent else 1,
            started_at=prep.started_at,
            finished_at=finished,
            duration_s=_seconds_between(prep.started_at, finished),
        )
        result.write(run_dir / paths.RESULT_FILE)
        return result

    @activity.defn(name="deliver")
    async def deliver(self, inp: RunInput, prep: Prepared, result: RunResult) -> Delivered:
        repo = Path(prep.repo)
        if inp.deliver == "plan_branch":
            assert inp.plan_id and inp.step_id, "plan_branch delivery needs plan_id and step_id"
            merge = await asyncio.to_thread(
                delivery.merge_into_plan_branch,
                repo,
                run_id=inp.run_id,
                run_branch=prep.branch,
                plan_id=inp.plan_id,
                step_id=inp.step_id,
            )
            delivered = Delivered(
                merged_into=plan_branch(inp.plan_id) if merge.ok else None,
                ok=merge.ok,
                reason=merge.reason,
            )
        else:
            await asyncio.to_thread(delivery.push_branch, repo, prep.branch)
            body = Path(prep.run_dir) / paths.PR_BODY_FILE
            body.write_text(_pr_body(inp, result), encoding="utf-8")
            title = inp.title or inp.task.splitlines()[0][:72]
            url = await asyncio.to_thread(
                delivery.open_pr, repo, inp.base_branch, prep.branch, title, body
            )
            delivered = Delivered(pr_url=url, reason="pull request opened")
        updated = result.model_copy(
            update={"pr_url": delivered.pr_url, "merged_into": delivered.merged_into}
        )
        updated.write(Path(prep.run_dir) / paths.RESULT_FILE)
        return delivered

    @activity.defn(name="cleanup")
    async def cleanup(self, prep: Prepared, outcome: str) -> None:
        """Remove the clone after success; keep it after a failure for debugging."""
        if outcome == Outcome.SUCCEEDED:
            await asyncio.to_thread(shutil.rmtree, prep.repo, True)


async def _heartbeat_forever(latest: dict[str, str | None]) -> None:
    """Heartbeat while the agent is quiet, so a long think isn't mistaken for a dead worker."""
    while True:
        await asyncio.sleep(HEARTBEAT_EVERY_S)
        activity.heartbeat(latest["session"])


def _seconds_between(start: str, end: str) -> float:
    def parse(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    return round((parse(end) - parse(start)).total_seconds(), 3)


def _pr_body(inp: RunInput, result: RunResult) -> str:
    return (
        f"Automated change by durable-agent-runner, run `{inp.run_id}`.\n\n"
        f"**Task**\n\n{inp.task}\n\n"
        f"**Outcome:** {result.outcome} ({result.reason})\n\n"
        f"Commits: {result.commits_ahead} · Quality gate exit code: {result.gate_exit_code} · "
        f"Tokens: {result.input_tokens} in / {result.output_tokens} out\n"
    )
