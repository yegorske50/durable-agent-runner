"""The in-sandbox runner, using the Agent SDK's real message classes (no API calls)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    RateLimitEvent,
    RateLimitInfo,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from durable_agent_runner.runner import (
    RUNNER_RULES,
    RunnerConfigError,
    build_options,
    detect_rate_limit_text,
    mulch_lessons,
    read_settings,
    to_events,
)

ENV = {"DAR_TASK": "do it", "DAR_GATE": "make test", "DAR_MODEL": "sonnet", "DAR_MAX_TURNS": "9"}


def test_maps_assistant_text_and_tool_use() -> None:
    message = AssistantMessage(
        content=[TextBlock(text="hello"), ToolUseBlock(id="t1", name="Bash", input={"cmd": "ls"})],
        model="sonnet",
    )
    events = to_events(message, next_seq=5)
    assert [(e.seq, e.kind) for e in events] == [(5, "assistant_text"), (6, "tool_use")]
    assert events[1].data == {"tool_use_id": "t1", "name": "Bash", "input": {"cmd": "ls"}}


def test_maps_tool_result_and_truncates_long_output() -> None:
    message = UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="x" * 5000)])
    (event,) = to_events(message, 0)
    assert event.kind == "tool_result"
    assert event.data["is_error"] is False
    assert len(event.data["content"]) < 4100


def test_flattens_structured_tool_result_content() -> None:
    message = UserMessage(
        content=[
            ToolResultBlock(tool_use_id="t", content=[{"type": "text", "text": "a"}], is_error=True)
        ]
    )
    (event,) = to_events(message, 0)
    assert event.data == {"tool_use_id": "t", "is_error": True, "content": "a"}


def test_maps_result_message_with_usage() -> None:
    message = ResultMessage(
        subtype="success",
        duration_ms=10,
        duration_api_ms=5,
        is_error=False,
        num_turns=3,
        session_id="sess",
        total_cost_usd=0.42,
        usage={"input_tokens": 11, "output_tokens": 22},
        result="done",
    )
    (event,) = to_events(message, 0)
    assert event.kind == "result"
    assert (event.data["input_tokens"], event.data["output_tokens"]) == (11, 22)
    assert event.session_id == "sess"


def test_maps_rejected_rate_limit_with_reset_time() -> None:
    info = RateLimitInfo(status="rejected", resets_at=1_800_000_000)
    (event,) = to_events(RateLimitEvent(rate_limit_info=info, uuid="u", session_id="sess"), 0)
    assert event.kind == "rate_limited"
    assert event.data["resets_at"] == 1_800_000_000


def test_ignores_rate_limit_warnings_and_plain_strings() -> None:
    warning = RateLimitInfo(status="allowed_warning")
    assert to_events(RateLimitEvent(rate_limit_info=warning, uuid="u", session_id="s"), 0) == []
    assert to_events(UserMessage(content="plain prompt"), 0) == []


def test_detects_rate_limit_text() -> None:
    assert detect_rate_limit_text("Claude AI usage limit reached")
    assert detect_rate_limit_text("Rate Limit exceeded")
    assert not detect_rate_limit_text("syntax error")
    assert not detect_rate_limit_text(None)


def test_reads_settings_and_builds_options() -> None:
    settings = read_settings({**ENV, "DAR_SANDBOXED": "1", "DAR_RESUME_SESSION": "s1"})
    options = build_options(settings, "/work")
    assert options.permission_mode == "bypassPermissions"
    assert (options.model, options.max_turns, options.resume) == ("sonnet", 9, "s1")
    assert isinstance(options.system_prompt, dict)
    assert "make test" in options.system_prompt.get("append", "")


def test_uses_accept_edits_outside_the_sandbox() -> None:
    options = build_options(read_settings({**ENV, "DAR_EXTRA_INSTRUCTIONS": "be brief"}), "/w")
    assert options.permission_mode == "acceptEdits"
    assert isinstance(options.system_prompt, dict)
    assert options.system_prompt.get("append", "").endswith("be brief")


@pytest.mark.parametrize("missing", ["DAR_TASK", "DAR_GATE", "DAR_MODEL", "DAR_MAX_TURNS"])
def test_names_missing_setting(missing: str) -> None:
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(RunnerConfigError, match=missing):
        read_settings(env)


def test_rejects_invalid_max_turns() -> None:
    with pytest.raises(RunnerConfigError, match="DAR_MAX_TURNS"):
        read_settings({**ENV, "DAR_MAX_TURNS": "0"})


def test_exits_one_when_misconfigured() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "durable_agent_runner.runner"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin"},
        check=False,
    )
    assert proc.returncode == 1
    assert "DAR_TASK is required" in proc.stderr
    assert proc.stdout == ""


def test_rules_quote_the_gate() -> None:
    assert "{gate}" in RUNNER_RULES


def test_no_lessons_when_the_repo_does_not_use_mulch(tmp_path: Path) -> None:
    assert mulch_lessons(str(tmp_path)) == ""


def test_primes_lessons_from_mulch_into_the_system_prompt(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["ml", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["ml", "record", "api", "--type", "convention", "Return 404 for unknown ids"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    lessons = mulch_lessons(str(tmp_path))
    assert "Return 404 for unknown ids" in lessons
    options = build_options(read_settings(ENV), str(tmp_path), lessons)
    assert isinstance(options.system_prompt, dict)
    prompt = options.system_prompt.get("append", "")
    assert "Lessons from earlier work (mulch)" in prompt and "Return 404" in prompt


def test_fails_loudly_when_mulch_is_broken(tmp_path: Path) -> None:
    (tmp_path / ".mulch").mkdir()
    with pytest.raises(RuntimeError, match="ml prime failed"):
        mulch_lessons(str(tmp_path))


def test_restores_the_expertise_folder_a_fresh_clone_lacks(tmp_path: Path) -> None:
    subprocess.run(["ml", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".mulch" / "expertise").rmdir()  # what `git clone` gives you
    mulch_lessons(str(tmp_path))
    assert (tmp_path / ".mulch" / "expertise").is_dir()
