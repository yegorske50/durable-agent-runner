# AGENTS.md

Instructions for AI coding agents working on this repository. `CLAUDE.md` is a
symlink to this file, so every agent harness reads the same rules.

## What this project is

Durable Agent Runner runs multi-step coding plans with Claude Code. Each step
runs in its own Docker container against its own clone of the target repo.
Temporal workflows make runs survive worker crashes and API usage limits, and
resume a plan at the failed step without re-running finished ones. Plans are
seeds issues (`sd`); lessons that carry between steps are mulch records (`ml`).

## Commands

```bash
bun install -g @os-eco/seeds-cli@0.7.0 @os-eco/mulch-cli@0.11.0   # sd, ml
uv sync                                   # install from uv.lock
uv run python scripts/check_all.py        # the quality gate: run before every commit
uv run pytest -q tests/test_<area>.py     # one area's tests while working
uv run pytest -m docker                   # Docker tests (need the runner image)
git config core.hooksPath scripts/hooks   # arm the pre-commit gate once per clone
```

## Quality gate

`scripts/check_all.py` runs nine checks: ruff lint, ruff format, mypy --strict,
pytest with a coverage floor (`budgets/coverage.json`), file-size limit,
debt-marker limit, pylint duplicate-code, deptry, and this file's structure.
Warnings count as failures. Budgets only get stricter: never lower one to pass.
When a check fails, read `.check-logs/<check>.log` instead of rerunning blind.

## Architecture

- `runner.py` runs inside the container and is the only code that talks to the
  Claude Agent SDK. It writes the JSONL event protocol (`events.py`) to stdout.
- `agent_process.py` starts the runner (locally or via `sandbox.py`) and
  validates every event line at the boundary.
- `workflows/` holds the Temporal workflows (orchestration only, no I/O) and
  activities (all I/O). Workflow code must stay deterministic: no clock, no
  randomness, no file or network access.
- `classify.py` is a pure function from run facts to an outcome.
- `delivery.py` is the only module that pushes; agents never get push credentials.
  It merges a finished step into the plan branch and closes its issue in one push.
- `seeds.py` is the only module that runs `sd`. A plan is a seeds label; its
  steps are the label's open issues, ordered by `sd dep`. Never store plan
  progress anywhere else.
- `runner.py` is the only code that runs `ml`: it adds `ml prime` to the
  system prompt when the target repo has `.mulch/`.

## Conventions

- Python 3.12+, `mypy --strict`, full type hints on every public function.
- Every value crossing a boundary (events, result.json, .dar.yaml)
  is one pydantic model defined in one module. Import it; never redeclare it.
- Fail loudly: each module raises its own named error; no bare `except`, no
  silent fallback.
- At most 400 lines per file. No debt markers in code: open an issue instead.

## Testing rules

- No mocks of this project's code. Tests use real git repositories in
  `tmp_path`, the real `sd` and `ml` CLIs, a real Temporal dev server, and
  `tests/fake_agent.py`, a scripted program that speaks the same protocol as
  the real runner.
- Tests never call the Anthropic API or GitHub.
- Name tests by behaviour: `test_<verb>_<what>`.

## Git rules

- Commit messages: imperative summary, one logical change per commit.
- Never run `git push` from an agent session; the host pushes.
- Run the full quality gate once on the final state before committing.
