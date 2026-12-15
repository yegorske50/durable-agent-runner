"""A scripted stand-in for the real runner. Standard library only.

It is started exactly like the real runner (same ``DAR_*`` environment, same
working directory) and speaks the same JSONL protocol, so tests exercise the
real process handling, git state and classification without calling Claude.

Scenario: ``DAR_FAKE_SCENARIO``, or per task via ``DAR_FAKE_SCENARIOS_FILE``
(a JSON object mapping the task's first line to a scenario).
Every call appends ``<scenario> resume=<session or ->`` to ``$DAR_HOME/fake_calls.log``.
The ``learn`` and ``recall`` scenarios use the real ``ml`` CLI, to show lessons
recorded in one step reach the next one through git.
"""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

SESSION = "fake-session"
LESSON = "Run pytest with -q in this repo"


class Out:
    def __init__(self) -> None:
        self.seq = 0

    def emit(self, kind: str, data: dict[str, object]) -> None:
        ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        line = {"seq": self.seq, "ts": ts, "kind": kind, "data": data}
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        self.seq += 1

    def result(self) -> None:
        self.emit(
            "result",
            {
                "is_error": False,
                "num_turns": 1,
                "input_tokens": 100,
                "output_tokens": 50,
                "total_cost_usd": 0.01,
                "session_id": SESSION,
            },
        )


def git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)


def commit(name: str, content: str, message: str) -> None:
    Path(name).write_text(content)
    git("add", "-A")
    git("commit", "-m", message)


def scenario_for(task: str) -> str:
    table = os.environ.get("DAR_FAKE_SCENARIOS_FILE")
    if table and Path(table).exists():
        mapping = json.loads(Path(table).read_text())
        first_line = task.splitlines()[0] if task else ""
        if first_line in mapping:
            return str(mapping[first_line])
    return os.environ.get("DAR_FAKE_SCENARIO", "success")


def main() -> int:
    task = os.environ.get("DAR_TASK", "")
    home = Path(os.environ["DAR_HOME"])
    scenario = scenario_for(task)
    resume = os.environ.get("DAR_RESUME_SESSION")
    home.mkdir(parents=True, exist_ok=True)
    with (home / "fake_calls.log").open("a") as log:
        log.write(f"{scenario} resume={resume or '-'}\n")

    out = Out()
    out.emit(
        "started",
        {
            "model": os.environ.get("DAR_MODEL"),
            "max_turns": int(os.environ.get("DAR_MAX_TURNS", "0")),
        },
    )
    slug = task.splitlines()[0].lower().replace(" ", "-")[:40] if task else "task"

    if scenario == "success":
        commit(f"{slug}.txt", f"done: {task}\n", f"fake: {slug}")
    elif scenario == "conflict":
        commit("README.md", f"changed by {slug}\n", f"fake: edit README for {slug}")
    elif scenario == "dropped":
        Path(f"{slug}.txt").write_text("never committed\n")
    elif scenario == "gate_fail":
        commit("GATE_FAIL", "the gate checks for this file\n", "fake: break the gate")
    elif scenario == "crash":
        return 1
    elif scenario == "rate_limited":
        out.emit("rate_limited", {"resets_at": None, "session_id": SESSION})
        return 2
    elif scenario == "rate_limited_once":
        marker = home / f".rate_limited_once.{slug}"
        if not marker.exists():
            marker.write_text("hit")
            out.emit("rate_limited", {"resets_at": None, "session_id": SESSION})
            return 2
        commit(f"{slug}.txt", "done after the limit reset\n", f"fake: {slug} after reset")
    elif scenario == "learn":
        Path(".mulch/expertise").mkdir(exist_ok=True)  # as the real runner does
        subprocess.run(["ml", "record", "testing", "--type", "convention", LESSON], check=True)
        commit(f"{slug}.txt", "done, and recorded a lesson\n", f"fake: {slug} with a lesson")
    elif scenario == "recall":
        lessons = subprocess.run(["ml", "prime"], capture_output=True, text=True, check=True)
        commit("recalled.txt", lessons.stdout, f"fake: {slug} read the lessons")
    elif scenario == "slow":
        for i in range(120):
            out.emit("assistant_text", {"text": f"thinking {i}"})
            time.sleep(0.5)
    elif scenario != "no_changes":
        out.emit("error", {"message": f"unknown scenario {scenario}"})
        return 1

    out.result()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
