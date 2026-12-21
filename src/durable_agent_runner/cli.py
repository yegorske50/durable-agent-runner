"""``dar``: start runs and plans, watch them, cancel them."""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from typing import Annotated, Any

import typer
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.service import RPCError

from . import ids, paths
from .config import ConfigError
from .events import EventFormatError, read_events
from .gitops import GitError
from .outcomes import RunResult
from .plan import PlanError, load_plan
from .workflows.models import TASK_QUEUE, PlanInput, PlanOutput, PlanStepInput, RunInput, RunOutput
from .workflows.plan_workflow import PlanRunWorkflow
from .workflows.run_workflow import AgentRunWorkflow

app = typer.Typer(help="Fault-tolerant orchestration for AI coding agents.", no_args_is_help=True)
plan_app = typer.Typer(help="Multi-step plans.", no_args_is_help=True)
app.add_typer(plan_app, name="plan")

KNOWN_ERRORS = (ConfigError, PlanError, GitError, EventFormatError, RPCError, RuntimeError, OSError)


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code=1)


def _client() -> Client:
    from .worker import connect

    try:
        return asyncio.run(connect())
    except (RuntimeError, OSError, RPCError) as exc:
        raise _fail(
            f"cannot reach Temporal ({exc}); is `temporal server start-dev` running?"
        ) from None


def _source(value: str) -> str:
    path = Path(value).expanduser()
    return str(path.resolve()) if path.exists() else value


@app.command()
def worker() -> None:
    """Run the worker service (needs a Temporal server)."""
    from .worker import run_worker

    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass
    except KNOWN_ERRORS as exc:
        raise _fail(str(exc)) from None


@app.command()
def run(
    source: Annotated[str, typer.Argument(help="Git URL or local path of the target repo")],
    task: Annotated[str, typer.Argument(help="What the agent should do")],
    base: Annotated[str, typer.Option(help="Branch to start from")] = "main",
    no_sandbox: Annotated[bool, typer.Option("--no-sandbox", help="Run without Docker")] = False,
    no_pr: Annotated[bool, typer.Option("--no-pr", help="Don't push or open a PR")] = False,
    wait: Annotated[bool, typer.Option(help="Wait for the result")] = False,
) -> None:
    """Run one task in an isolated clone and deliver it as a pull request."""
    run_id = ids.new_run_id()
    inp = RunInput(
        run_id=run_id,
        source=_source(source),
        task=task,
        base_branch=base,
        sandboxed=not no_sandbox,
        deliver="none" if no_pr else "pr",
    )
    client = _client()

    async def go() -> RunOutput | None:
        handle = await client.start_workflow(
            AgentRunWorkflow.run, inp, id=f"run-{run_id}", task_queue=TASK_QUEUE
        )
        return await handle.result() if wait else None

    typer.echo(run_id)
    try:
        out = asyncio.run(go())
    except WorkflowFailureError as exc:
        raise _fail(f"run failed: {exc.cause}") from None
    if out is not None:
        typer.echo(f"{out.outcome}: {out.reason}" + (f"\n{out.pr_url}" if out.pr_url else ""))


@plan_app.command("run")
def plan_run(
    plan_file: Annotated[Path, typer.Argument(help="Plan YAML file")],
    source: Annotated[str, typer.Argument(help="Git URL or local path of the target repo")],
    base: Annotated[str, typer.Option(help="Branch the plan starts from")] = "main",
    no_sandbox: Annotated[bool, typer.Option("--no-sandbox")] = False,
    no_pr: Annotated[bool, typer.Option("--no-pr", help="Don't open the final PR")] = False,
    max_parallel: Annotated[
        int, typer.Option(min=1, help="Most steps (containers) running at once")
    ] = 4,
    wait: Annotated[bool, typer.Option(help="Wait for the result")] = False,
) -> None:
    """Start a plan, or resume a blocked one (finished steps are skipped)."""
    try:
        plan = load_plan(plan_file)
    except PlanError as exc:
        raise _fail(str(exc)) from None
    inp = PlanInput(
        plan_id=plan.id,
        title=plan.title,
        source=_source(source),
        steps=[PlanStepInput(s.id, s.title, s.task, s.depends_on) for s in plan.steps],
        base_branch=base,
        sandboxed=not no_sandbox,
        open_pr=not no_pr,
        max_parallel=max_parallel,
    )
    client = _client()

    async def go() -> PlanOutput | None:
        handle = await client.start_workflow(
            PlanRunWorkflow.run,
            inp,
            id=f"plan-{plan.id}",
            task_queue=TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
        )
        return await handle.result() if wait else None

    typer.echo(f"plan-{plan.id}")
    out = asyncio.run(go())
    if out is not None:
        typer.echo(f"{out.status}: {out.reason}" + (f"\n{out.pr_url}" if out.pr_url else ""))


@plan_app.command("status")
def plan_status(plan_id: str) -> None:
    """Show each step's state for a running or finished plan."""
    client = _client()

    async def go() -> list[Any]:
        handle = client.get_workflow_handle(f"plan-{plan_id}")
        return list(await handle.query(PlanRunWorkflow.status))

    for step in asyncio.run(go()):
        typer.echo(f"{step.step_id:<20} {step.state:<10} {step.run_id or '-':<24} {step.reason}")


@app.command()
def cancel(run_id: str) -> None:
    """Cancel a running run; its container is stopped and the outcome is `cancelled`."""
    client = _client()
    asyncio.run(client.get_workflow_handle(f"run-{run_id}").cancel())
    typer.echo(f"cancel requested for {run_id}")


@app.command("list")
def list_runs(limit: int = 20) -> None:
    """Recent runs, newest first."""
    if not paths.runs_dir().exists():
        return
    for run_dir in sorted(paths.runs_dir().iterdir(), reverse=True)[:limit]:
        result_file = run_dir / paths.RESULT_FILE
        if result_file.exists():
            r = RunResult.read(result_file)
            tokens = r.input_tokens + r.output_tokens
            typer.echo(f"{r.run_id}  {r.outcome:<12} {r.pr_url or r.merged_into or '-'}  {tokens}")
        else:
            typer.echo(f"{run_dir.name}  running")


@app.command()
def show(run_id: str) -> None:
    """Print a run's result.json."""
    result_file = paths.runs_dir() / run_id / paths.RESULT_FILE
    if not result_file.exists():
        raise _fail(f"no result yet for {run_id}")
    typer.echo(result_file.read_text(encoding="utf-8"))


@app.command()
def tail(run_id: str, follow: Annotated[bool, typer.Option("--follow", "-f")] = False) -> None:
    """Print a run's events, one line each."""
    events_file = paths.runs_dir() / run_id / paths.EVENTS_FILE
    shown = 0
    while True:
        events = read_events(events_file)
        for event in events[shown:]:
            typer.echo(f"{event.seq:>4} {event.kind:<15} {_summary(event.data)}")
        shown = len(events)
        if not follow or (events and events[-1].kind in ("result", "rate_limited", "error")):
            return
        time.sleep(1)


@app.command()
def stats() -> None:
    """Outcome counts and token totals across all runs."""
    results = [RunResult.read(p) for p in paths.runs_dir().glob(f"*/{paths.RESULT_FILE}")]
    counts = Counter(str(r.outcome) for r in results)
    for outcome, count in counts.most_common():
        typer.echo(f"{outcome:<14} {count}")
    tokens = sum(r.input_tokens + r.output_tokens for r in results)
    cost = sum(r.cost_usd or 0.0 for r in results)
    typer.echo(f"runs: {len(results)}  tokens: {tokens}  estimated cost: ${cost:.2f}")


def _summary(data: dict[str, Any]) -> str:
    for key in ("text", "name", "message", "content"):
        if data.get(key):
            return str(data[key]).splitlines()[0][:100]
    return json.dumps(data)[:100]
