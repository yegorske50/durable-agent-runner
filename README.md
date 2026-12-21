# Durable Agent Runner

Fault-tolerant orchestration for AI coding agents. Hand it a repo and a
multi-step plan; it runs each step with Claude Code in its own Docker
container, checks the result, and merges it into one branch for review.
Temporal makes the whole thing durable: a crashed worker, a closed laptop or
an API usage limit pauses the work instead of losing it, and a failed plan
resumes at the failed step without re-running finished ones.

```
dar plan run examples/plan.yaml ~/code/my-repo --wait
blocked: step storage (crashed): runner exited with code 1
# fix the step, run the same command again:
dar plan run examples/plan.yaml ~/code/my-repo --wait
succeeded: all 3 steps completed
https://github.com/you/my-repo/pull/12
```

## How it works

```mermaid
flowchart LR
    CLI["dar CLI"] -->|start workflow| T[(Temporal)]
    T --> W["worker service"]
    subgraph W2 ["per step: AgentRunWorkflow"]
      P[prepare<br/>fresh clone] --> A[run_agent<br/>Docker + Claude Code]
      A --> G[run_gate<br/>repo's checks]
      G --> C[classify<br/>7 outcomes]
      C --> D[deliver<br/>merge / PR]
    end
    W --> W2
    A -. JSONL events .-> E[(events.jsonl)]
    A -. heartbeat: session id .-> T
```

| Piece | Job |
|---|---|
| `PlanRunWorkflow` | Runs steps in order as child workflows; stops at the first failure; skips steps already merged |
| `AgentRunWorkflow` | One step: prepare → agent → quality gate → classify → deliver → clean up |
| `runner.py` | Runs inside the container; drives Claude Code via the Agent SDK; prints one JSON event per line |
| `classify.py` | Pure function from git state + events to one of seven outcomes |
| `delivery.py` | The only code that pushes: merges into `dar-plan/<id>` or opens a PR |

### Durability, concretely

- **Worker crash mid-step.** The agent activity heartbeats every event, and every 15 seconds while the agent is quiet. If the worker dies, the heartbeat times out (2 min) and Temporal retries the activity elsewhere. The heartbeat carries the Claude **session id**, so the retry resumes the same conversation in the same clone instead of starting over.
- **API usage limit.** The runner turns the SDK's `RateLimitEvent` (status `rejected`, with a reset time) into a `rate_limited` event and exits 2. The activity raises a retryable `RateLimited` error whose `next_retry_delay` is **computed from the reset time** (plus a margin, clamped between a minimum and 6 hours), so Temporal sleeps until the limit resets instead of burning retries on a fixed backoff.
- **Every other failure is non-retryable.** A crash, a failing gate or uncommitted work is classified, not retried, so a broken task can't loop and burn tokens.
- **Parallel steps.** A step can declare `depends_on: [ids]` (earlier steps only). Every step whose dependencies have finished starts at once as its own child workflow and container, up to `--max-parallel` (default 4). Steps without `depends_on` wait for the step before them, so older plans still run in order. Parallel steps merge into the plan branch independently; if another step pushed first, the merge is redone on the new tip. Two parallel steps that edit the same lines produce a merge conflict, which blocks the later one like any other failure. When a step fails, no new steps start, running ones finish and keep their work, and the plan ends `blocked`.
- **Plan resume.** Each finished step's merge commit and its entry in `.dar/plans/<id>.json` are pushed together to the plan branch. Re-running the plan reads that file and skips those steps.
- **Cancel.** `dar cancel <run>` reaches the activity through its next heartbeat (throttled to at most 5 s), which stops the container. The outcome is `cancelled`.

### Outcomes

| Outcome | Meaning |
|---|---|
| `succeeded` | Committed, and the repo's quality gate passed |
| `no_changes` | The agent made no commits |
| `dropped` | Files changed but were never committed |
| `gate_failed` | Committed, but the quality gate failed (see `gate.log`) |
| `crashed` | The runner exited non-zero or never wrote a result |
| `rate_limited` | The usage limit was still hit after all retries |
| `cancelled` | Cancelled by the user |

### Isolation

Each step gets a fresh `git clone` (not a worktree, whose `.git` points at a
host path and breaks in a container), mounted at `/work`. The container runs
as your user with all capabilities dropped, `no-new-privileges`, 4 GB memory
and 2 CPUs. Only `DAR_*` settings and the Claude credential are passed in;
GitHub tokens, SSH agents and your home directory are not. The agent commits;
the host pushes.

### The event protocol

The runner writes one JSON object per line to stdout:
`{"seq": 3, "ts": "...", "kind": "tool_use", "data": {...}}`. There are seven
kinds (`started`, `assistant_text`, `tool_use`, `tool_result`, `rate_limited`,
`result`, `error`), each with required data keys. The host validates every line
at the boundary; invalid lines go to a separate log and never stop the run.
Exit codes: 0 finished, 2 rate limited, 1 anything else.

## Quick start

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Docker, git,
the [Temporal CLI](https://docs.temporal.io/cli), the GitHub CLI (`gh`, logged in),
and a Claude credential (`claude setup-token` → `CLAUDE_CODE_OAUTH_TOKEN`).

```bash
uv sync
docker build -t durable-agent-runner:local .
temporal server start-dev --db-filename ~/.durable-agent-runner/temporal.db   # terminal 1
export CLAUDE_CODE_OAUTH_TOKEN=...                                        # terminal 2
uv run dar worker
```

In the target repo, add a `.dar.yaml` (see `examples/dar.yaml`) naming its quality gate. Then:

```bash
uv run dar run ~/code/my-repo "Add input validation to the signup handler" --wait
uv run dar plan run examples/plan.yaml ~/code/my-repo --wait
uv run dar plan status expense-cli
uv run dar list | dar show <run-id> | dar tail <run-id> -f | dar stats | dar cancel <run-id>
```

Add `--no-sandbox` to run the agent directly on your machine (no Docker), and
`--no-pr` to skip pushing.

## Development

```bash
uv sync
git config core.hooksPath scripts/hooks   # run the quality gate before every commit
uv run python scripts/check_all.py
```

The quality gate runs nine checks: ruff lint, ruff format, mypy `--strict`,
pytest with an 85% coverage floor, a 400-line file limit, zero debt markers,
pylint duplicate-code, deptry, and the structure of `AGENTS.md`. CI runs the
same script on every push and pull request.

Tests use no mocks of this project's code: real git repositories, a real
Temporal dev server, and `tests/fake_agent.py`, a scripted program that speaks
the same JSONL protocol as the real runner (success, crash, rate limit, slow,
merge conflict and more), so the process handling, git state and workflows
are all exercised for real without calling the API.

## Limitations

- Parallelism is per plan and capped by `--max-parallel`; there is no global limit across plans on one worker.
- No live steering: cancel and re-run.
- If the worker is killed with `SIGKILL`, an orphaned container can outlive it
  until the retry starts a new one; containers are labelled
  `durable-agent-runner.run_id=<id>` for cleanup.
