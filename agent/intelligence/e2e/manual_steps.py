"""Steps a persona does by hand: a run started by a member whose persona has manual steps set for the scenario
(qeip/e2e_bridge.py; the setting is the project's, made by its administrators) pauses when it reaches them, the
person does that part in the real system and presses Continue, giving the values that part produced; the run then
goes on with the next step, the values given being what the manual steps produced ({{<step id>.<value>}} in later
steps reads them, as from any step).

The run gets its manual part in the environment variable E2E_MANUAL (JSON), one entry per scenario:
    {"<scenario>": {"steps": ["wms1", "wms2"], "values": [{"name": "Shipment Number", "required": true}],
                    "within": 7200, "persona": "Warehouse user", "by": "sue"}}

    steps    the ids of the steps done by hand (one block of consecutive steps)
    values   what the person is asked for on Continue (a required one must be given)
    within   seconds the run waits for Continue: then it stops (a stopped run, not a failure)
    persona  the persona's name (shown); by: who started the run, the one who may press Continue

The run folder is the channel (as for a checkpoint, e2e/checkpoint_steps.py): the first manual step writes
<step folder>/manual.json (waiting) and reads <step folder>/continue.json, which the portal's route writes
(e2e_bridge.E2EBuilder.proceed: the run's starter, a running run, one answer only). A dry run asks no one: each
value is a placeholder.

Usage:
    manual_steps.from_env().get(scenario.name)          # the run's manual part, checked, or None
    manual_steps.waiting(results_folder)                # [{"step", "folder", "steps", "values", ...}]: still waiting
    manual_steps.proceed(results_folder, step, by, values)   # writes Continue (once)
    manual_steps.notices_due(record, now)               # the notices of a waiting part due now: "asked", "soon"
    manual_steps.mark_notice(results_folder, record, kind)   # True the first time only (the portal sends it then)
"""
import json
import os
import time
from pathlib import Path

ENV = "E2E_MANUAL"
ASK, ANSWER = "manual.json", "continue.json"
TIMED_OUT = "the steps done by hand were not completed in time"
VALUE_MAX = 2000
NOTICE = "notice-{}.json"          # <step folder>/notice-asked.json, notice-soon.json: that notice was sent
SOON_MAX = 15 * 60                 # the reminder goes this long before the wait ends (a quarter of a shorter wait)


class ManualError(ValueError):
    pass


def parse(value):
    """A scenario's manual part, checked: {"steps", "values", "within", "persona", "by"}."""
    if not isinstance(value, dict):
        raise ManualError("the manual part is {\"steps\": [...], \"values\": [...], \"within\": seconds}")
    steps = value.get("steps")
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) and s for s in steps):
        raise ManualError("\"steps\": the ids of the steps done by hand")
    values = []
    for v in value.get("values") or []:
        if not isinstance(v, dict) or not isinstance(v.get("name"), str) or not v["name"].strip():
            raise ManualError("each of \"values\" is {\"name\": \"...\", \"required\": true|false}")
        values.append({"name": v["name"].strip(), "required": bool(v.get("required"))})
    within = value.get("within")
    if isinstance(within, bool) or not isinstance(within, (int, float)) or within <= 0:
        raise ManualError("\"within\": the seconds the run waits, above 0")
    return {"steps": list(steps), "values": values, "within": within, "persona": str(value.get("persona") or ""),
            "by": str(value.get("by") or "")}


def from_env(environ=None):
    """{scenario: its manual part} from E2E_MANUAL ({} when it is not set); ManualError when it is not valid."""
    raw = (os.environ if environ is None else environ).get(ENV, "")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise ManualError(f"{ENV} is not valid JSON: {error}") from None
    if not isinstance(data, dict):
        raise ManualError(f"{ENV}: a JSON object of scenario -> manual part")
    return {str(name): parse(part) for name, part in data.items()}


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def run(runner, step, context, step_dir, entry):
    """A step done by hand (runner.manual names it). The first one of the block asks and waits for Continue; the
    others of the block take the same answer. True: done (the values given are what each manual step produced)."""
    from e2e.planning import masked
    manual = runner.manual
    step_dir = Path(step_dir)
    started = time.monotonic()
    done = getattr(context, "manual_done", None)
    if done is None:
        if runner.dryrun:
            done = {"by": None, "at": None, "values": {v["name"]: f"<{v['name']}>" for v in manual["values"]}}
        else:
            done = _wait(runner, step, step_dir, manual)
            if done is None:
                return _timed_out(runner, entry, started)
        context.manual_done = done
    values = done["values"]
    entry.update(status="PASS", manual={"by": done["by"], "at": done["at"], "persona": manual["persona"],
                                        "values": sorted(values)},
                 produced={c: masked(c, v) for c, v in values.items()}, data={}, sources={}, variables={},
                 seconds=round(time.monotonic() - started, 1))
    context.record(step.id, dict(values), {})
    who = f" by {done['by']}" if done["by"] else ""
    runner.say(f"    MANUAL   done by hand{who}" + (" (dry run: no one asked)" if runner.dryrun else ""))
    for column, value in values.items():
        runner.say(f"    produced {column} = {str(masked(column, value))[:80]}")
    return True


def _wait(runner, step, step_dir, manual):
    """Writes the request, waits for Continue: {"by", "at", "values"}; None when the run ended or the wait timed out
    (timed out: runner.manual_timed_out)."""
    step_dir.mkdir(parents=True, exist_ok=True)
    ask, answer = step_dir / ASK, step_dir / ANSWER
    answer.unlink(missing_ok=True)
    titles = {s.id: s.title for s in runner.scenario.steps}
    record = {"step": step.id, "steps": [{"id": i, "title": titles.get(i, "")} for i in manual["steps"]],
              "values": manual["values"], "persona": manual["persona"], "by": manual["by"],
              "within": manual["within"], "asked_at": round(time.time(), 1), "status": "waiting"}
    ask.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    runner.say(f"    MANUAL   waiting for {manual['by'] or 'the person'} to do steps "
               f"{', '.join(manual['steps'])} by hand and press Continue (at most {manual['within'] / 60:g} min)")
    end = time.monotonic() + manual["within"]
    got = None
    while got is None and time.monotonic() < end and not runner.stopped():
        got = _read(answer)
        if got is None:
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    got = got or _read(answer)
    if got:
        answer.unlink(missing_ok=True)      # the values given stay in run.json (secret ones masked), not in a plain file
        record.update(status="continued", continued_by=got.get("by"), continued_at=got.get("at"),
                      values=[{**v, "given": v["name"] in (got.get("values") or {})} for v in manual["values"]])
        ask.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        return {"by": got.get("by"), "at": got.get("at"), "values": dict(got.get("values") or {})}
    runner.manual_timed_out = not runner.stopped()
    record.update(status="timed out" if runner.manual_timed_out else "ended")
    ask.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return None


def _timed_out(runner, entry, started):
    """No Continue: the run is stopped (its later steps not run), the step says why."""
    if getattr(runner, "manual_timed_out", False):
        entry.update(status="STOPPED", reason=TIMED_OUT, manual={"timed_out": True})
        runner.say(f"    STOPPED  {TIMED_OUT}: the run stops")
        if runner.stop_file:
            runner.stop_file.write_text(TIMED_OUT + "\n", encoding="utf-8")
    else:
        entry.update(status="STOPPED", reason="the run was stopped while it waited for the steps done by hand")
    entry["seconds"] = round(time.monotonic() - started, 1)
    return False


def waiting(results):
    """The manual parts of the run in `results` still waiting for Continue (each data row has its own)."""
    out = []
    folder = Path(results)
    if not folder.is_dir():
        return out
    for ask in sorted(list(folder.glob(f"*/{ASK}")) + list(folder.glob(f"*/*/{ASK}"))):
        record = _read(ask)
        if record and record.get("status") == "waiting" and not (ask.parent / ANSWER).exists():
            out.append({**record, "folder": ask.parent.relative_to(folder).as_posix()})
    return out


def proceed(results, step, by, values):
    """Writes Continue for the manual part starting at `step` of the run in `results`, with the values the person
    gave: True once; False when it was pressed already (the first one stands). ManualError when none is waiting, or
    a required value is missing."""
    matches = [w for w in waiting(results) if w.get("step") == step]
    if not matches:
        raise ManualError("no step of this run is waiting to be done by hand")
    wanted = matches[0]["values"]
    values = values if isinstance(values, dict) else {}
    names = {v["name"] for v in wanted}
    given = {k: str(v)[:VALUE_MAX] for k, v in values.items() if k in names and str(v if v is not None else "").strip()}
    missing = [v["name"] for v in wanted if v["required"] and v["name"] not in given]
    if missing:
        raise ManualError("give " + ", ".join(missing))
    path = Path(results) / matches[0]["folder"] / ANSWER
    body = json.dumps({"by": by, "values": given, "at": round(time.time(), 1)}, indent=2) + "\n"
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)       # exclusive: one answer, the first
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    return True


def soon_seconds(within):
    """How long before the end of a wait of `within` seconds the reminder goes."""
    return min(SOON_MAX, within / 4)


def notices_due(record, now=None):
    """The notices due now for a waiting manual part (a record of waiting()): "asked" from the start, "soon" once
    the time left is at most soon_seconds."""
    now = time.time() if now is None else now
    try:
        asked, within = float(record["asked_at"]), float(record["within"])
    except (KeyError, TypeError, ValueError):
        return []
    return ["asked"] + (["soon"] if asked + within - now <= soon_seconds(within) else [])


def mark_notice(results, record, kind):
    """Marks the notice `kind` of the waiting part `record` (of waiting(results)) as sent: True the first time
    only (exclusive create: one sender, even with two portals or after a restart)."""
    path = Path(results) / record["folder"] / NOTICE.format(kind)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        return False
    except OSError:
        return False                    # the folder went away: the run ended
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps({"at": round(time.time(), 1)}) + "\n")
    return True
