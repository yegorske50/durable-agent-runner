"""Which plan steps may run now. Pure functions, safe to call from workflow code.

Each step depends on a set of earlier steps. A step whose ``depends_on`` is
omitted depends on the step just before it, so a plan without any
``depends_on`` runs strictly in order, exactly as plans always have. An explicit
list (``[]`` included) replaces that default, which is how independent steps
are marked to run in parallel. Dependencies may only name earlier steps, so
the graph can never contain a cycle.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

Dependencies = Mapping[str, tuple[str, ...]]


class ScheduleError(ValueError):
    """A step's dependencies are invalid."""


def resolve(steps: Sequence[tuple[str, Sequence[str] | None]]) -> dict[str, tuple[str, ...]]:
    """Map each step id to the ids it waits for, in plan order."""
    deps: dict[str, tuple[str, ...]] = {}
    previous: str | None = None
    for step_id, declared in steps:
        if declared is None:
            wanted: tuple[str, ...] = (previous,) if previous else ()
        else:
            wanted = tuple(declared)
            if len(set(wanted)) != len(wanted):
                raise ScheduleError(f"step {step_id} lists a dependency twice")
            for dep in wanted:
                if dep == step_id:
                    raise ScheduleError(f"step {step_id} depends on itself")
                if dep not in deps:
                    raise ScheduleError(
                        f"step {step_id} depends on {dep}, which is not an earlier step"
                    )
        deps[step_id] = wanted
        previous = step_id
    return deps


def ready(deps: Dependencies, finished: Collection[str], started: Collection[str]) -> list[str]:
    """Steps not yet started whose dependencies have all finished, in plan order."""
    return [
        step_id
        for step_id, wanted in deps.items()
        if step_id not in started
        and step_id not in finished
        and all(dep in finished for dep in wanted)
    ]
