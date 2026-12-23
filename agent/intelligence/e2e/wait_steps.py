"""A "Wait for x seconds" step of a scenario (RDM-07): the run pauses, with no framework of its own, at any point of any
sequence (a branch, a loop, a set-up or clean-up step too):

    {"id": "pause", "wait": 5}                    seconds: a number above 0, at most WAIT_MAX
    {"id": "pause", "title": "Let the batch end", "wait": 90, "stage": "main", "disabled": false}

The step runs as the others do (the runner calls run_step of this module, its "adapter"); the pause ends early when the
run is stopped or has taken its time. A dry run waits for nothing.

Usage:
    wait_steps.parse(entry["wait"], where)     # the seconds, or WaitError
    wait_steps.plan(step, context)             # its StepPlan (planner.Planner.plan calls it)
"""
import json
import time
from pathlib import Path
from types import SimpleNamespace

WAIT_MAX = 3600                 # seconds: the longest one step waits (a longer wait is a wait-until of a step)
STEP_KEYS = {"id", "title", "wait", "comment", "disabled", "stage"}
RESULT = {"missing": "the wait wrote no record", "exit": "the wait failed"}


class WaitError(ValueError):
    pass


def parse(value, where):
    """The seconds of a wait step, checked."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= WAIT_MAX:
        raise WaitError(f"{where}: \"wait\" is the seconds to wait: a number above 0, at most {WAIT_MAX}")
    return value


def words(seconds):
    return f"Wait for {seconds:g} second{'' if seconds == 1 else 's'}"


FRAMEWORK = SimpleNamespace(name="Wait", root=Path("."), delimiter=",", family={"result": RESULT, "data": {}},
                            keywords={}, secret=lambda name: "", kind="wait")


def plan(step, context):
    from e2e.planner import StepPlan
    return StepPlan(step=step, framework=FRAMEWORK, kind="wait")


def run_step(runner, plan, step_dir):
    """Waits (nothing in a dry run): ({}, {}, 0, its record wait.json)."""
    seconds = plan.step.wait
    step_dir = Path(step_dir)
    step_dir.mkdir(parents=True, exist_ok=True)
    output = step_dir / "wait.json"
    started = time.monotonic()
    if not runner.dryrun:
        runner.say(f"    WAIT     {seconds:g} s")
        # a clean-up step's wait ignores the run's time limit, as its other steps do (GAP-63)
        runner.pause(seconds, (lambda: False) if plan.step.stage == "cleanup" else None)
    record = {"title": plan.step.title, "seconds": seconds, "waited": round(time.monotonic() - started, 2),
              **({"dry": True} if runner.dryrun else {})}
    output.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return {}, {}, 0, output


def first_failure(output, step_dir=None):
    return None


FRAMEWORK.adapter = SimpleNamespace(run_step=run_step, first_failure=first_failure, problem=lambda fw, plan: None)
