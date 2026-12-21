from __future__ import annotations

import re
from pathlib import Path

import pytest

from durable_agent_runner import schedule
from durable_agent_runner.config import ConfigError, load_config
from durable_agent_runner.ids import is_run_id, new_run_id
from durable_agent_runner.plan import (
    CompletedStep,
    PlanError,
    PlanState,
    load_plan,
    read_state,
    write_state,
)


def test_applies_config_defaults(tmp_path: Path) -> None:
    (tmp_path / ".dar.yaml").write_text("quality_gate: pytest\n")
    config = load_config(tmp_path)
    assert (config.base_branch, config.model, config.max_turns) == ("main", "sonnet", 40)


def test_names_path_when_config_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"no \.dar\.yaml found"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("quality_gate: pytest\nunknown: 1\n", "unknown"),
        ("quality_gate: pytest\nmax_turns: 500\n", "max_turns"),
        ("quality_gate: ''\n", "quality_gate"),
        ("- a list\n", "mapping"),
        ("quality_gate: [\n", "not valid YAML"),
    ],
)
def test_rejects_invalid_config(tmp_path: Path, body: str, message: str) -> None:
    (tmp_path / ".dar.yaml").write_text(body)
    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


def test_generates_valid_unique_run_ids() -> None:
    run_ids = {new_run_id() for _ in range(500)}
    assert len(run_ids) == 500
    assert all(is_run_id(r) for r in run_ids)


PLAN = """\
id: demo
title: Demo
steps:
  - {id: one, title: First, task: Do one}
  - {id: two, title: Second, task: Do two}
"""


def test_loads_plan_and_builds_step_prompt(tmp_path: Path) -> None:
    path = tmp_path / "plan.yaml"
    path.write_text(PLAN)
    plan = load_plan(path)
    assert plan.branch == "dar-plan/demo"
    assert plan.steps[0].prompt == "First\n\nDo one"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (PLAN.replace("id: two", "id: one"), "duplicate step id"),
        (PLAN.replace("id: demo", "id: Bad Id"), "lowercase"),
        ("id: demo\ntitle: x\nsteps: []\n", "steps"),
        ("id: [\n", "not valid YAML"),
    ],
)
def test_rejects_invalid_plans(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "plan.yaml"
    path.write_text(body)
    with pytest.raises(PlanError, match=message):
        load_plan(path)


def test_rejects_missing_plan_file(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="not found"):
        load_plan(tmp_path / "nope.yaml")


def test_round_trips_plan_state(tmp_path: Path) -> None:
    assert read_state(tmp_path, "demo").completed == []
    state = PlanState(
        plan_id="demo", completed=[CompletedStep(step_id="one", run_id="r", merge_sha="s")]
    )
    write_state(tmp_path, state)
    assert read_state(tmp_path, "demo").completed_ids() == {"one"}


PARALLEL_PLAN = """\
id: demo
title: Demo
steps:
  - {id: one, title: First, task: Do one}
  - {id: two, title: Second, task: Do two, depends_on: [one]}
  - {id: three, title: Third, task: Do three, depends_on: [one]}
  - {id: four, title: Fourth, task: Do four}
"""


def test_resolves_explicit_and_implicit_dependencies(tmp_path: Path) -> None:
    path = tmp_path / "plan.yaml"
    path.write_text(PARALLEL_PLAN)
    plan = load_plan(path)
    deps = schedule.resolve([(s.id, s.depends_on) for s in plan.steps])
    # four has no depends_on, so it waits for the step before it.
    assert deps == {"one": (), "two": ("one",), "three": ("one",), "four": ("three",)}


@pytest.mark.parametrize(
    ("deps", "message"),
    [
        ("[four]", "two depends on four, which is not an earlier step"),
        ("[two]", "two depends on itself"),
        ("[one, one]", "two lists a dependency twice"),
    ],
)
def test_rejects_invalid_dependencies(tmp_path: Path, deps: str, message: str) -> None:
    path = tmp_path / "plan.yaml"
    path.write_text(PARALLEL_PLAN.replace("depends_on: [one]", f"depends_on: {deps}", 1))
    with pytest.raises(PlanError, match=re.escape(message)):
        load_plan(path)


def test_lists_ready_steps_in_plan_order() -> None:
    deps = schedule.resolve([("a", []), ("b", []), ("c", ["a", "b"]), ("d", None)])
    assert schedule.ready(deps, finished=set(), started=set()) == ["a", "b"]
    assert schedule.ready(deps, finished={"a"}, started={"a", "b"}) == []
    assert schedule.ready(deps, finished={"a", "b"}, started={"a", "b"}) == ["c"]
    assert schedule.ready(deps, finished={"a", "b", "c"}, started={"a", "b", "c"}) == ["d"]
