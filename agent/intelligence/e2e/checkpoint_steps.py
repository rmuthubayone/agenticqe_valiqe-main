"""A manual checkpoint step of a scenario (GAP-64): the run stops at it until a person confirms or rejects, with a
time limit. It has no framework (a step kind like the wait step), and stands at any point of any sequence:

    {"id": "approve", "checkpoint": {"message": "Check the order is right", "within": 600}}
    {"id": "approve", "title": "Manager OK", "stage": "main",
     "checkpoint": {"message": "Release the payment?", "within": 3600, "on_timeout": "fail"}}

    message     what the person is asked (plain words, at most MESSAGE_MAX characters)
    within      seconds the run waits for the answer: above 0, at most WITHIN_MAX
    on_timeout  "fail" (the default: the step fails) or "pass" (the run goes on): the outcome when no one answers

Confirmed: the step passes. Rejected: it fails, with the person's note. The run folder is the channel (the run is a
process of its own): the step writes <step folder>/checkpoint.json (waiting) and reads <step folder>/decision.json,
which the portal's route writes (e2e_bridge.Bridge.decide: the right to run scenarios, the run's own project, a
running run, one answer only). The wait ends early when the run is stopped or has taken its time (a clean-up
step's wait ignores the latter). A dry run asks no one.

Usage:
    checkpoint_steps.parse(entry["checkpoint"], where)     # the settings, checked, or CheckpointError
    checkpoint_steps.waiting(results_folder)               # [{"step", "folder", "message", ...}]: still waiting
    checkpoint_steps.decide(results_folder, step, decision, by, note)    # writes the answer (once)
    checkpoint_steps.answer(record_file)                   # what the run's result keeps: who answered, how
"""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

WITHIN_MAX = 7 * 24 * 3600      # seconds: the longest a run waits for a person
MESSAGE_MAX = 300
OUTCOMES = ("fail", "pass")
DECISIONS = ("confirm", "reject")
STEP_KEYS = {"id", "title", "checkpoint", "comment", "disabled", "stage"}
RESULT = {"missing": "the checkpoint wrote no record", "exit": "the checkpoint was not confirmed"}
ASK, ANSWER = "checkpoint.json", "decision.json"


class CheckpointError(ValueError):
    pass


def parse(value, where):
    """A step's "checkpoint", checked and completed: {"message", "within", "on_timeout"}."""
    if not isinstance(value, dict):
        raise CheckpointError(f"{where}: \"checkpoint\" is {{\"message\": \"what to confirm\", \"within\": seconds}}")
    unknown = set(value) - {"message", "within", "on_timeout"}
    if unknown:
        raise CheckpointError(f"{where}: unknown field(s) of \"checkpoint\": {', '.join(sorted(unknown))}")
    message, within = value.get("message"), value.get("within")
    if not isinstance(message, str) or not message.strip() or len(message) > MESSAGE_MAX:
        raise CheckpointError(f"{where}: \"message\" is what the person is asked: text, at most {MESSAGE_MAX} characters")
    if isinstance(within, bool) or not isinstance(within, (int, float)) or not 0 < within <= WITHIN_MAX:
        raise CheckpointError(f"{where}: \"within\" is the seconds to wait for the answer: above 0, at most {WITHIN_MAX}")
    outcome = value.get("on_timeout", "fail")
    if outcome not in OUTCOMES:
        raise CheckpointError(f"{where}: \"on_timeout\" is fail or pass")
    return {"message": message.strip(), "within": within, "on_timeout": outcome}


def words(settings):
    return f"Confirm: {settings['message']}"


FRAMEWORK = SimpleNamespace(name="Checkpoint", root=Path("."), delimiter=",", family={"result": RESULT, "data": {}},
                            keywords={}, secret=lambda name: "", kind="checkpoint")


def plan(step, context):
    from e2e.planner import StepPlan
    return StepPlan(step=step, framework=FRAMEWORK, kind="checkpoint")


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def run_step(runner, plan, step_dir):
    """Asks, waits for the answer: ({}, {}, 0 when it passed / 1, its record checkpoint.json)."""
    settings = plan.step.checkpoint
    step_dir = Path(step_dir)
    step_dir.mkdir(parents=True, exist_ok=True)
    output, answer = step_dir / ASK, step_dir / ANSWER
    answer.unlink(missing_ok=True)
    now = time.time()
    record = {"step": plan.step.id, "title": plan.step.title, **settings, "asked_at": round(now, 1),
              "status": "waiting"}
    over = (lambda: False) if plan.step.stage == "cleanup" else runner.run_over
    if runner.dryrun:
        record.update(status="dry", outcome="pass")
    else:
        runner.say(f"    CHECKPOINT  waiting for a person: {settings['message']} (at most {settings['within']:g} s)")
        output.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        end = time.monotonic() + settings["within"]
        decision = None
        while decision is None and time.monotonic() < end and not runner.stopped() and not over():
            decision = _read(answer)
            if decision is None:
                time.sleep(min(0.2, max(0.0, end - time.monotonic())))
        decision = decision or _read(answer)
        if decision and decision.get("decision") in DECISIONS:
            confirmed = decision["decision"] == "confirm"
            record.update(status="confirmed" if confirmed else "rejected", by=decision.get("by"),
                          note=decision.get("note"), decided_at=decision.get("at"),
                          outcome="pass" if confirmed else "fail")
            if not confirmed:
                record["problem"] = "rejected" + (f" by {record['by']}" if record.get("by") else "") + \
                    (f": {record['note']}" if record.get("note") else "")
        elif runner.stopped() or over():
            record.update(status="ended", outcome="fail", problem="the run ended before anyone answered")
        else:
            record.update(status="timed out", outcome=settings["on_timeout"])
            if settings["on_timeout"] != "pass":
                record["problem"] = f"no one answered within {settings['within']:g} seconds"
    record["waited"] = round(time.time() - now, 2)
    output.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return {}, {}, 0 if record["outcome"] == "pass" else 1, output


def first_failure(output, step_dir=None):
    record = _read(output) or {}
    if not record.get("problem"):
        return None
    return {"test": record.get("title") or "", "keyword": "checkpoint", "message": record["problem"],
            "screenshot": None}


def answer(output):
    """What the run's result keeps of the checkpoint (run.json, the step's "answer"): how it ended (confirmed,
    rejected, timed out, ended), who answered, when and their note; with the wait and its time-out outcome. {} for a
    dry run or no record."""
    record = _read(output) or {}
    if record.get("status") in (None, "dry", "waiting"):
        return {}
    return {k: record.get(k) for k in ("status", "by", "decided_at", "note", "within", "on_timeout", "waited")
            if record.get(k) not in (None, "")}


FRAMEWORK.adapter = SimpleNamespace(run_step=run_step, first_failure=first_failure, problem=lambda fw, plan: None,
                                    answer=answer)


def waiting(results):
    """The checkpoints of the run in `results` still waiting for an answer."""
    out = []
    folder = Path(results)
    if not folder.is_dir():
        return out
    for ask in sorted(folder.glob(f"*/{ASK}")):
        record = _read(ask)
        if record and record.get("status") == "waiting" and not (ask.parent / ANSWER).exists():
            out.append({**record, "folder": ask.parent.name})
    return out


def decide(results, step, decision, by, note=""):
    """Writes the answer for the checkpoint `step` of the run in `results`: True once; False when an answer is
    already there (the first one stands). CheckpointError when none is waiting or the decision is not known."""
    if decision not in DECISIONS:
        raise CheckpointError("the decision is confirm or reject")
    matches = [w for w in waiting(results) if w.get("step") == step]
    if not matches:
        raise CheckpointError("no checkpoint of this run is waiting for an answer")
    path = Path(results) / matches[-1]["folder"] / ANSWER
    body = json.dumps({"decision": decision, "by": by, "note": str(note or "")[:500], "at": round(time.time(), 1)},
                      indent=2) + "\n"
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)       # exclusive: one answer, the first
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    return True
