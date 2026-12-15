"""The in-sandbox runner: drive Claude Code via the Agent SDK, print JSONL events.

Run as ``python -m durable_agent_runner.runner`` with the working directory set to
the run's clone. Settings come from ``DAR_*`` environment variables. stdout carries
only protocol events (see ``events.py``); diagnostics go to stderr.

Rate limits are detected from the SDK's typed ``RateLimitEvent`` (status
``rejected``), which carries the reset time, with a text match on error results
as a fallback. Either way the runner prints a ``rate_limited`` event and exits 2.

If the repo uses mulch (it has a ``.mulch/`` folder), the output of ``ml prime``
is added to the system prompt, so the agent starts with the lessons earlier
steps recorded, and is asked to record its own before it commits.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    RateLimitEvent,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .events import EXIT_FAILED, EXIT_OK, EXIT_RATE_LIMITED, Event, truncate

RUNNER_RULES = """\
You are working in an isolated copy of a git repository.
1. Do the task you were given, and nothing outside it.
2. Before you finish, run the quality gate and make it pass: {gate}
3. Commit all of your changes with git before you finish. Uncommitted work is discarded.
4. Never run git push.
5. If the task is ambiguous or impossible as written, make no changes and explain why
   in your final message.
"""

LESSONS_HEADER = """
## Lessons from earlier work (mulch)
Use these. Before you commit, record anything the next step should know with
`ml record`, as described below, and commit the .mulch changes with your work.

"""

RATE_LIMIT_PHRASES = ("usage limit", "rate limit")


class RunnerConfigError(ValueError):
    """A required ``DAR_*`` setting is missing or invalid."""


class RunnerSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task: str = Field(min_length=1)
    gate: str = Field(min_length=1)
    model: str = Field(min_length=1)
    max_turns: int = Field(ge=1, le=200)
    extra_instructions: str = ""
    resume_session: str | None = None
    sandboxed: bool = False
    max_budget_usd: float | None = None


def read_settings(environ: Mapping[str, str]) -> RunnerSettings:
    raw: dict[str, object] = {
        key[4:].lower(): value for key, value in environ.items() if key.startswith("DAR_")
    }
    raw["sandboxed"] = environ.get("DAR_SANDBOXED") == "1"
    for key in ("task", "gate", "model", "max_turns"):
        if not raw.get(key):
            raise RunnerConfigError(f"DAR_{key.upper()} is required")
    try:
        return RunnerSettings.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise RunnerConfigError(f"DAR_{str(first['loc'][0]).upper()}: {first['msg']}") from exc


def mulch_lessons(cwd: str) -> str:
    """``ml prime`` output for this repo, or "" if the repo doesn't use mulch."""
    mulch = Path(cwd) / ".mulch"
    if not mulch.is_dir():
        return ""
    # git doesn't keep empty folders, so a fresh clone of a repo with no lessons
    # yet lacks this one, and `ml record` fails without it.
    (mulch / "expertise").mkdir(exist_ok=True)
    proc = subprocess.run(
        ["ml", "prime"], cwd=cwd, capture_output=True, text=True, timeout=60, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ml prime failed: {proc.stderr.strip()}")
    return proc.stdout


def build_options(settings: RunnerSettings, cwd: str, lessons: str = "") -> ClaudeAgentOptions:
    rules = RUNNER_RULES.format(gate=settings.gate)
    if settings.extra_instructions:
        rules += "\n" + settings.extra_instructions
    if lessons:
        rules += LESSONS_HEADER + lessons
    return ClaudeAgentOptions(
        cwd=cwd,
        model=settings.model,
        max_turns=settings.max_turns,
        max_budget_usd=settings.max_budget_usd,
        resume=settings.resume_session,
        permission_mode="bypassPermissions" if settings.sandboxed else "acceptEdits",
        system_prompt={"type": "preset", "preset": "claude_code", "append": rules},
    )


def detect_rate_limit_text(text: str | None) -> bool:
    lowered = (text or "").lower()
    return any(phrase in lowered for phrase in RATE_LIMIT_PHRASES)


def _flatten(content: str | list[dict[str, Any]] | None) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = [str(item.get("text", item)) for item in content]
    return "\n".join(parts)


def to_events(message: object, next_seq: int) -> list[Event]:
    """Map one SDK message to zero or more protocol events. Pure."""
    out: list[Event] = []

    def add(kind: Any, data: dict[str, Any]) -> None:
        out.append(Event.now(next_seq + len(out), kind, data))

    if isinstance(message, AssistantMessage):
        for block in message.content:
            if isinstance(block, TextBlock):
                add("assistant_text", {"text": block.text})
            elif isinstance(block, ToolUseBlock):
                add("tool_use", {"tool_use_id": block.id, "name": block.name, "input": block.input})
    elif isinstance(message, UserMessage) and isinstance(message.content, list):
        for block in message.content:
            if isinstance(block, ToolResultBlock):
                add(
                    "tool_result",
                    {
                        "tool_use_id": block.tool_use_id,
                        "is_error": bool(block.is_error),
                        "content": truncate(_flatten(block.content)),
                    },
                )
    elif isinstance(message, RateLimitEvent) and message.rate_limit_info.status == "rejected":
        add(
            "rate_limited",
            {"resets_at": message.rate_limit_info.resets_at, "session_id": message.session_id},
        )
    elif isinstance(message, ResultMessage):
        usage = message.usage or {}
        add(
            "result",
            {
                "is_error": message.is_error,
                "num_turns": message.num_turns,
                "input_tokens": int(usage.get("input_tokens", 0)),
                "output_tokens": int(usage.get("output_tokens", 0)),
                "total_cost_usd": message.total_cost_usd,
                "session_id": message.session_id,
                "text": message.result or "",
            },
        )
    return out


class _Emitter:
    def __init__(self) -> None:
        self.seq = 0
        self.last_kind: str | None = None

    def emit(self, events: list[Event]) -> None:
        for event in events:
            sys.stdout.write(event.to_line() + "\n")
            sys.stdout.flush()
            self.seq = event.seq + 1
            self.last_kind = event.kind


async def run(settings: RunnerSettings, cwd: str) -> int:
    out = _Emitter()
    out.emit(
        [
            Event.now(
                0,
                "started",
                {
                    "model": settings.model,
                    "max_turns": settings.max_turns,
                    "resumed": settings.resume_session is not None,
                },
            )
        ]
    )
    try:
        options = build_options(settings, cwd, mulch_lessons(cwd))
        async for message in query(prompt=settings.task, options=options):
            events = to_events(message, out.seq)
            out.emit(events)
            if out.last_kind == "rate_limited":
                return EXIT_RATE_LIMITED
            if isinstance(message, ResultMessage) and message.is_error:
                if detect_rate_limit_text(message.result):
                    out.emit([Event.now(out.seq, "rate_limited", {"resets_at": None})])
                    return EXIT_RATE_LIMITED
                return EXIT_FAILED
    except Exception as exc:
        if detect_rate_limit_text(str(exc)):
            out.emit([Event.now(out.seq, "rate_limited", {"resets_at": None})])
            return EXIT_RATE_LIMITED
        out.emit([Event.now(out.seq, "error", {"message": f"{type(exc).__name__}: {exc}"})])
        return EXIT_FAILED
    return EXIT_OK if out.last_kind == "result" else EXIT_FAILED


def main() -> int:
    try:
        settings = read_settings(os.environ)
    except RunnerConfigError as exc:
        print(f"runner: {exc}", file=sys.stderr)
        return EXIT_FAILED
    return asyncio.run(run(settings, os.getcwd()))


if __name__ == "__main__":
    raise SystemExit(main())
