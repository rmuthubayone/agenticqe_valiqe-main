"""
The standalone selfheal in Runs (its own repository; commands.selfheal turns it on, settings
selfheal.*): what it healed and proposes in one job, and a person's decision on a proposal.

A Run job with selfheal has params.selfheal = {"output": <folder>, "adapter"} (or {"off": why}). Its
reports are each selfheal/report.json below that folder: a Robot run's one per test
(<output>/<test>/selfheal, orchestrator.selfheal_listener), a Playwright run's one for the run
(<output>/selfheal, its reporter). A decision is made by selfheal itself, which edits the
framework's file and keeps the undo (python -m selfheal decide <dir> accept|reject|undo <id>).

    GET  /api/jobs/<id>/selfheal          {"on", "off", "output", "reports": [{"name", "summary", "proposals", ...}]}
    POST /api/jobs/<id>/selfheal/decide   {"report", "proposal", "decision", "text"} -> selfheal's {"ok", "message", ...}

A step that passes with an accepted fix (ARC-54 (3)) is a plain pass, here and everywhere: settle() takes it out of
the report's proposals and of the healed count, and verifies the learning record quietly (learning_store.verify_run).
A step that heals again, with a fix not accepted yet, stays healed.

A flow change (new steps before the failing call, or the call removed) shows its steps and the code Accept
writes, so a person approves what they read. A step whose element is gone with nothing like it can be
described in words (decision "describe", "text"): the next run of the test does it and proposes the code.
Approval is on this page, in this server; selfheal itself makes every change (SH-07: one run healer, the
build's own repair stays in the build).
"""

import json
import os
import subprocess
from pathlib import Path

FOLDER = "selfheal"                  # selfheal's own folder in an output folder (records.FOLDER)
REPORT = "report.json"
DECISIONS = "decisions.json"
STATE_ENV = "SELFHEAL_STATE_DIR"     # selfheal reads it (config.apply_state_dir): where it keeps its memory (DEC-35)
DECISION_WORDS = ("accept", "reject", "undo", "describe")
WRITES = ("accept", "undo")          # the decisions that change the framework's file
MAX_TEXT = 2000                      # a described step (selfheal's review.MAX_TEXT)
STEP_KEEP = ("action", "name", "selector", "value", "key", "optional", "to")      # to: a move to another tab
STEP_FIELDS = ("test", "keyword", "message", "source", "line", "url", "kind_name", "healed")
MESSAGE_CHARS = 400


# ============================================================
# Reading
# ============================================================

def output_of(paths, job):
    """The job's selfheal folder (inside the platform's data folder), or None."""

    entry = (job.get("params") or {}).get("selfheal") or {}
    if not entry.get("output"):
        return None
    folder = paths.resolve(entry["output"]).resolve()
    return folder if paths.data in folder.parents and folder.is_dir() else None


def report_dirs(output):
    """The output folders below a job's selfheal folder that hold selfheal's records: itself, or one per test."""

    found = [output] if (output / FOLDER).is_dir() else []
    found += sorted(d for d in output.iterdir() if d.is_dir() and d.name != FOLDER and (d / FOLDER).is_dir())
    return found


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def step_of(record):
    """What a person reads of a proposal's step: the test, the keyword or call, where it is written, the message."""

    step = {k: record.get(k) for k in STEP_FIELDS if record.get(k) not in (None, "")}
    if step.get("message"):
        step["message"] = str(step["message"])[:MESSAGE_CHARS]
    if step.get("source"):
        step["source"] = Path(str(step["source"])).name
    return step


def code_lines(code):
    """What Accept writes for a flow change (selfheal's report "code"), as the lines a person reads."""

    if not isinstance(code, dict):
        return []
    if code.get("move"):                # the steps are the test's own next calls: the failing call moves after them
        return [f"moved after line {code.get('after_line')}:", f"  {str(code.get('after') or '').strip()}",
                f"  {str(code.get('call') or '').strip()}"]
    if code.get("bdd"):
        return ([f"{Path(str(code.get('feature') or '')).name}: {str(code.get('step') or '').strip()}",
                 f"  before: {str(code.get('before') or '').strip()}", ""]
                + str(code.get("definition") or "").splitlines())
    lines = str(code.get("keyword") or "").splitlines()
    if not code.get("inline") and code.get("call"):
        lines += ["", "called before the failing call:"] + str(code["call"]).splitlines()
    return lines


def flow_of(proposal):
    """A flow change as a person reads it: the steps (a secret's value is never kept) or the call removed."""

    answer = proposal.get("answer") or {}
    steps = [{k: s.get(k) for k in STEP_KEEP if s.get(k) not in (None, "")}
             for s in answer.get("steps") or [] if isinstance(s, dict)]
    reorder = answer.get("reorder") or {}
    return {"answer": answer.get("answer"), "text": answer.get("text"), "name": answer.get("name"), "steps": steps,
            "remove": (proposal.get("target") or {}).get("call") if answer.get("answer") == "not_needed" else None,
            "move_after": reorder.get("after"), "call": (proposal.get("target") or {}).get("call")}


def proposal_view(proposal, records, decision):
    keep = ("id", "action", "kind", "kind_name", "old", "new", "variable", "editable", "why", "healed", "by",
            "advice", "seen", "tests", "adapter")
    view = {k: proposal.get(k) for k in keep if k in proposal}
    target = proposal.get("target") or {}
    if target.get("file"):
        view["where"] = {"file": Path(str(target["file"])).name,
                         "line": target.get("line") or target.get("feature_line"), "name": target.get("name")}
    first = next((records[r] for r in proposal.get("records") or [] if r in records), None)
    if first:
        view["step"] = step_of(first)
    if proposal.get("action") == "flow":
        view["flow"] = flow_of(proposal)
        view["code"] = code_lines(proposal.get("code"))
    decision = decision or {}
    if proposal.get("describe"):
        spot = proposal["describe"]
        view["describe"] = {"text": decision.get("text") if decision.get("decision") == "described" else spot.get("text"),
                            "error": spot.get("error")}
    if decision.get("decision") == "left":          # accept.auto left it for a person: still to decide
        view["decision"], view["left"] = None, decision.get("why")
    else:
        view["decision"] = decision.get("decision")
    return view


def review_command(review, heal):
    """selfheal's own command that serves a report (PowerShell), with what selfheal needs when it is not installed:
    its folder on PYTHONPATH, the platform's selfheal settings file."""

    if not review or not review.get("powershell"):
        return None
    prefix = f"$env:PYTHONPATH='{heal['folder']}'; " if heal else ""
    if heal and heal.get("config"):
        prefix += f"$env:SELFHEAL_CONFIG='{heal['config']}'; "
    return prefix + review["powershell"]


def shared(paths):
    """agent/src/selfheal_settle.py: the one rule for a step that passes with an accepted fix (also the pipeline's)."""

    from qeip.commands import load_pipeline_module
    return load_pipeline_module(paths.src / "selfheal_settle.py")


def settle(paths, job, folder, report, decisions):
    """ARC-54 (3): the shared rule (selfheal_settle.settle) over this job's report; the learning record is verified
    quietly by that pass. Returns {proposal id: its healed record ids}."""

    try:
        from qeip.commands import load_pipeline_module
        from qeip.commands import job_app      # the run's application and project: only their accepted fixes
        from qeip.projects import job_project
        learning = load_pipeline_module(paths.src / "learning_store.py")
        return shared(paths).settle(learning, folder, report, decisions, job.get("id"), app=job_app(job),
                                    project=job_project(job))
    except Exception:      # noqa: BLE001 - never fails a page
        return {}


AGENT = "selfheal"          # the ledger's stage name of selfheal's own model calls (model_calls.agent)
CLAUDE_WORDS = ("claude", "anthropic")


def model_rows(paths, job):
    """selfheal's own model calls of a job as ledger rows (model_calls): each decision's "usage" in the records
    (records-*.jsonl under the job's selfheal output, the same entries selfheal/report.py totals), one row per
    provider and model: calls, tokens, seconds. A record is counted once, by its id, however many files hold it."""

    output = output_of(paths, job)
    if output is None:
        return []
    seen, groups = set(), {}
    for file in sorted(output.rglob("records-*.jsonl")):
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for text in lines:
            try:
                record = json.loads(text)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            key = (str(file.parent), record.get("id"))
            if key in seen:
                continue
            seen.add(key)
            usages = (record.get("decision") or {}).get("usage") if isinstance(record.get("decision"), dict) else None
            for use in usages if isinstance(usages, list) else []:
                if not isinstance(use, dict):
                    continue
                provider, model = str(use.get("provider") or "?"), str(use.get("model") or "")
                g = groups.setdefault((provider, model), {"calls": 0, "seconds": 0.0, "prompt": 0, "output": 0,
                                                          "cache_read": 0, "cache_write": 0})
                g["calls"] += 1
                g["seconds"] += float(use.get("seconds") or 0)
                for name, field in (("prompt", "prompt_tokens"), ("output", "output_tokens"),
                                    ("cache_read", "cache_read_tokens"), ("cache_write", "cache_write_tokens")):
                    g[name] += int(use.get(field) or 0)
    rows = []
    for (provider, model), g in sorted(groups.items()):
        claude = any(w in f"{provider} {model}".lower() for w in CLAUDE_WORDS)
        rows.append({"job_id": job["id"], "test": "", "agent": AGENT, "model": model or provider, "calls": g["calls"],
                     "failed_calls": 0, "seconds": round(g["seconds"], 3), "reused": 0,
                     "detail": {"backend": "claude" if claude else "local", "provider": provider, "recorded": True,
                                "prompt_tokens": g["prompt"], "output_tokens": g["output"],
                                "cache_read_tokens": g["cache_read"], "cache_write_tokens": g["cache_write"]},
                     "source_path": str(output)})
    return rows


def meter(store, paths, job):
    """Puts selfheal's model calls of the job in the model_calls ledger, so the Usage screen and the project's limits
    count them (stage "selfheal", with the provider). The job's selfheal rows are replaced by what the records say now,
    never added to: reading again, or a decision made later, counts nothing twice. Never fails the job."""

    try:
        rows = model_rows(paths, job)
        with store._lock:                       # replaced as one step: a reader sees the old rows or the new
            store.delete_rows("model_calls", {"job_id": job["id"], "agent": AGENT})
            store.add_rows("model_calls", rows)
    except Exception:      # noqa: BLE001
        return 0
    return len(rows)


def reports(paths, job, heal=None):
    """Quiet side effect: a step that passes with an accepted fix is settled here, which verifies its learning record
    (idempotent: only a provisional record is verified, so reading again changes nothing).
    {"on", "off", "output", "reports"} of the job: each report's summary and its proposals with their decisions.
    heal: commands.selfheal's settings (the command that serves a full report needs them)."""

    entry = (job.get("params") or {}).get("selfheal") or {}
    out = {"on": bool(entry.get("output")), "off": entry.get("off"), "adapter": entry.get("adapter"),
           "output": entry.get("output"), "reports": []}
    output = output_of(paths, job)
    if output is None:
        return out
    for folder in report_dirs(output):
        report = read_json(folder / FOLDER / REPORT, None)
        name = "Run" if folder == output else folder.name
        if report is None:
            out["reports"].append({"name": name, "written": False})
            continue
        records = {r.get("id"): r for r in report.get("records") or []}
        decisions = read_json(folder / FOLDER / DECISIONS, {})
        settled = settle(paths, job, folder, report, decisions)
        summary = dict(report.get("summary") or {})
        if settled and summary.get("healed"):
            summary["healed"] = shared(paths).healed_after(summary, settled)
        out["reports"].append({
            "name": name, "written": True, "generated": report.get("generated"),
            "summary": summary,
            "proposals": [proposal_view(p, records, decisions.get(p.get("id"))) for p in report.get("proposals") or []
                          if p.get("id") not in settled],
            "review": review_command(report.get("review"), heal),
        })
    return out


# ============================================================
# Deciding (selfheal makes the change)
# ============================================================

def state_noted(paths, folder):
    """The memory folder a scenario run's step noted beside its records (e2e/selfheal.py), when it is a folder of the
    platform's own selfheal memory (data/selfheal_state); else None."""

    note = read_json(Path(folder) / "valiqe-state.json", {})
    named = note.get("state") if isinstance(note, dict) else None
    if not isinstance(named, str) or not named:
        return None
    try:
        found = paths.resolve(named).resolve()
    except (OSError, ValueError):
        return None
    return str(found) if (paths.data / "selfheal_state").resolve() in found.parents else None


def decide(paths, job, heal, env, body, timeout=120):
    """
    A person's decision on one proposal of the job's report, made by selfheal (python -m selfheal decide):
    accept edits the framework's file where the locator or the new steps are written (and checks it), undo puts
    it back; describe keeps a missing step in words for the next run of the test (body "text"; empty clears it).
    heal: commands.selfheal's {"folder", "config", "python"}; env: commands.selfheal_env.
    """

    output = output_of(paths, job)
    if output is None:
        raise ValueError({"selfheal": "this run has no selfheal results"})
    decision, proposal, name = body.get("decision"), body.get("proposal"), body.get("report")
    if decision not in DECISION_WORDS:
        raise ValueError({"decision": f"one of {', '.join(DECISION_WORDS)}"})
    if not isinstance(proposal, str) or not proposal or len(proposal) > 128:
        raise ValueError({"proposal": "a proposal id of the report"})
    text = body.get("text")
    if decision == "describe":
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ValueError({"text": f"the missing step in words, under {MAX_TEXT} characters"})
    folder = next((d for d in report_dirs(output) if (("Run" if d == output else d.name) == name)), None)
    if folder is None:
        raise ValueError({"report": f"no report {name!r} in this run"})
    # DEC-35: the folder the run kept its memory in, so the decision and the next run see the same one: the job's, or
    # (a scenario run: one per framework) the one its step noted beside its records (e2e/selfheal.py)
    state = (((job.get("params") or {}).get("selfheal") or {}).get("state")) or state_noted(paths, folder)
    if state:
        env = {**env, STATE_ENV: str(paths.resolve(state))}
    command = [heal["python"], "-m", "selfheal", "decide", str(folder), decision, proposal]
    if decision == "describe":
        command += ["--text", " ".join(text.split())]
    if heal.get("config"):
        command += ["--config", heal["config"]]

    def run():
        try:
            completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                       cwd=str(folder), env={**os.environ, **env, "PYTHONIOENCODING": "utf-8"},
                                       timeout=timeout)
        except subprocess.TimeoutExpired:          # a slow check (BUG-116): said plainly, never a server error
            return {"ok": False, "message": f"The check did not finish within {timeout} seconds and was stopped. The "
                                            "file may already be changed: look at the proposal, then undo it or try again."}
        lines = [line for line in completed.stdout.splitlines() if line.strip().startswith("{")]
        try:
            result = json.loads(lines[-1])
        except (IndexError, ValueError):
            result = {"ok": False, "message": (completed.stderr or completed.stdout or "selfheal gave no answer")[-600:]}
        return result

    if decision in WRITES:
        # NEW-283: a decision that changes the framework's file takes the lock of the folder it is published in (a
        # build that publishes waits for it) and leaves the file whole, or puts it back and says so
        from qeip.commands import load_pipeline_module
        writes = load_pipeline_module(paths.src / "framework_writes.py")
        try:
            result = writes.guarded(proposal_files(folder, proposal), run)
        except writes.NotWhole as error:
            result = {"ok": False, "message": str(error)}
    else:
        result = run()
    if decision == "accept" and result.get("ok"):
        from qeip.commands import job_app      # the application the run was given: the choice is learned there
        from qeip.projects import job_project  # in the run's project
        learn_accepted(paths, folder, proposal, job_app(job), job_project(job))
    return result


def proposal_files(folder, proposal_id):
    """The files a proposal of the folder's report changes (its target's file), as written in the report."""
    report = read_json(Path(folder) / FOLDER / REPORT, {})
    found = next((p for p in report.get("proposals") or [] if p.get("id") == proposal_id), None) or {}
    target = found.get("target") or {}
    return [f for f in ([target.get("file")] + list(target.get("files") or [])) if f]


def learn_accepted(paths, folder, proposal_id, app="", project=""):
    """
    A person accepted a proposal that puts another element (a locator) in a step: kept as a provisional "locate"
    correction through the one writer (learning_store.record_chosen_element), by "person", in the application app (the
    run's: commands.job_app; "" - kept, shown to none) of the project project (the run's: projects.job_project). Never
    fails the decision.
    Not verified here: that needs a later run of the test whose step passes (see ARC-54 in the report).
    """

    try:
        from qeip.commands import load_pipeline_module
        report = read_json(Path(folder) / FOLDER / REPORT, {}) or {}
        proposal = next((p for p in report.get("proposals") or [] if p.get("id") == proposal_id), None)
        if not proposal or proposal.get("action") == "flow" or not (proposal.get("old") and proposal.get("new")):
            return None
        records = {r.get("id"): r for r in report.get("records") or []}
        first = next((records[r] for r in proposal.get("records") or [] if r in records), {})
        learning = load_pipeline_module(paths.src / "learning_store.py")
        name = first.get("keyword") or proposal.get("variable") or (proposal.get("target") or {}).get("name") or ""
        return learning.record_chosen_element(
            shared(paths).proposal_test(first, folder), str(proposal_id), name, str(proposal["old"]), str(proposal["new"]),
            "self-healing", reason=f"a person accepted the proposal: {proposal.get('kind_name') or 'another element'}",
            app=app or "", project=project or "")
    except Exception:      # noqa: BLE001 - learning never fails a decision
        return None
