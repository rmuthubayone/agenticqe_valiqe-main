"""
Ingest: read what the pipeline wrote after a job and append it to the
outcome ledger. Pipeline files are only read, never changed.

Orchestrator outputs (agent/generated/<test>/):
    run_report.json           stages, steps (locate status), robot (run results)
    step_plan.json            locate stage metadata: model, calls, seconds
    capability_plan.json      plan stage metadata: model, attempts
    generated_test.parts.json keywords per step
and the published files in agent/output/ (tests, data, pages).

A job's tests are the run_report.json files written after the job started,
so a batch, a single test or a run-only job are all handled alike.

Usage:
    ingest_orchestrator_job(store, job, paths)    # finish hook for build / run
    load_run_report(path)                         # parsed report or None
"""

import copy
import hashlib
import json
import re
import shutil
from pathlib import Path

from qeip import partial_run


# ============================================================
# Configuration
# ============================================================

LOCATED = {"MATCH", "NOT_REQUIRED", "PAGE_TEXT", "PAGE_STATE"}
CLOCK_SLACK_S = 2.0          # file mtimes may trail the job start slightly


# ============================================================
# Helpers
# ============================================================

def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load_run_report(path):
    data = read_json(path)
    return data if isinstance(data, dict) else None


JOB_RESULTS = "job_results"       # data/job_results/<run job id>/<test>/{run_report.json, results/}


def job_results_folder(data, job_id, test):
    """RUN-D: where a run job keeps its own copy of a test's result. None for an id or name that is not a plain name
    (a way out of the folder)."""
    if not re.fullmatch(r"[A-Za-z0-9_.~-]+", str(job_id or "")) or str(job_id).startswith("."):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.~ -]+", str(test or "")) or str(test).startswith("."):
        return None
    return Path(data) / JOB_RESULTS / str(job_id) / str(test)


FILE_MB, TOTAL_MB = 20, 200       # defaults of retention.job_result_file_mb / retention.job_result_total_mb
LEFT_OUT = "left_out.json"


def _copy_capped(source, target, file_cap, total_cap):
    """Copy source's files into target, leaving out any file over file_cap bytes and any that would take the folder
    beyond total_cap bytes (0: no limit). The files left out, [{path, size, why}]."""
    left, total = [], 0
    for path in sorted(p for p in source.rglob("*") if p.is_file() or p.is_symlink()):
        rel = path.relative_to(source).as_posix()
        if path.is_symlink() or any(q.is_symlink() for q in path.relative_to(source).parents
                                    if str(q) != "." and (source / q).is_symlink()):
            left.append({"path": rel, "size": 0, "why": "a link to another place, never copied"})
            continue
        size = path.stat().st_size
        if file_cap and size > file_cap:
            left.append({"path": rel, "size": size, "why": "a file over the size limit"})
            continue
        if total_cap and total + size > total_cap:
            left.append({"path": rel, "size": size, "why": "the folder would pass its total size limit"})
            continue
        total += size
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target / rel)
    return left


def results_source(paths, report):
    """The results folder a run's report names (outputs.results), as a folder that exists; None when it has none."""
    value = (report.get("outputs") or {}).get("results")
    if not isinstance(value, str):
        return None
    source = Path(value)
    if not source.is_absolute():
        source = Path(paths.repo) / value
        if not source.is_dir():
            source = Path(paths.repo) / "agent" / value
    return source if source.is_dir() else None


def keep_job_result(paths, job, test, report, report_path, settings=None):
    """RUN-D: copy the run's results folder and its run_report.json beside the job, so the job's own result opens
    later, when the test's latest result is another run's. True when kept (nothing is kept without a results folder)."""
    target = job_results_folder(paths.data, job["id"], test)
    source = results_source(paths, report)
    if target is None or source is None:
        return False
    try:
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        def mb(key, default):         # 0: no limit; not set: the default
            value = settings.get(key) if settings else None
            return int(default if value is None else value) * 1024 * 1024
        (target / "results").mkdir()
        left = _copy_capped(source, target / "results", mb("retention.job_result_file_mb", FILE_MB),
                            mb("retention.job_result_total_mb", TOTAL_MB))
        shutil.copy2(report_path, target / "run_report.json")
        if left:
            (target / LEFT_OUT).write_text(json.dumps(left, indent=1), encoding="utf-8")
    except OSError:
        shutil.rmtree(target, ignore_errors=True)
        return False
    return True


def keep_failure_record(paths, job, test, report, secrets=None):
    """TRI-D: the failure record of a run job's test (result_readers.failure_records), made by the reader of the
    framework whose results file is in the job's kept result folder (the maps' run "results" / "format": no framework
    named here), written beside the kept copy with the secret values hidden. It says where the run failed by the
    pipeline's own step label; screenshots are paths below the kept copy ("results/..."). True when one was kept."""
    from qeip.frameworks import results_files
    from qeip.playwright_results import mask_rows
    from qeip.result_readers import READERS, failure_records, write_failures
    target = job_results_folder(paths.data, job["id"], test)
    kept = results_source(paths, report)         # read where the framework wrote them: its attachment paths name it
    if target is None or kept is None or not (target / "results").is_dir():
        return False
    for name, fmt in results_files():
        found = kept / name
        if fmt not in READERS or not found.is_file():
            continue
        try:
            tests, steps = READERS[fmt](found, prefix="", root=kept, job_id=job["id"], rel=str)
            records = failure_records(tests, steps, job["id"])
        except Exception:                      # an unreadable results file keeps no record; the run's own rows stay
            return False
        failure = (report.get("run_result") or report.get("robot") or {}).get("failure") or {}
        for rec in records:
            rec["test"] = test
            rec["screenshots"] = [f"results/{s}" for s in rec.get("screenshots") or []]
        if records and failure.get("label") is not None:
            records = [dict(records[0], step=str(failure["label"]), step_text=records[0].get("step_text"))]
        values = secrets(job) if secrets else ()
        return bool(write_failures(target, mask_rows(records, values)))
    return False


def reports_since(generated_dir, since):
    """run_report.json files under generated/<test>/ written at or after `since`."""
    out = []
    root = Path(generated_dir)
    if not root.is_dir():
        return out
    for report in sorted(root.glob("*/run_report.json")):
        if since is None or report.stat().st_mtime >= since - CLOCK_SLACK_S:
            out.append(report)
    return out


def test_name(report_path):
    return Path(report_path).parent.name


def job_reports(generated_dir, job):
    """The run_report.json files a job wrote: those written since it started; a job of named tests, theirs only (the
    job before it in the lane may have written its own within the clock slack: a build's results showed the previous
    build's test)."""
    reports = reports_since(generated_dir, job.get("started_at"))
    named = (job.get("params") or {}).get("tests")
    return [r for r in reports if test_name(r) in named] if isinstance(named, list) else reports


def live_model_rows(paths, job):
    """NEW-26: the model calls a build has made so far, from the logs its stages write
    (generated/<test>/logs/model_usage.jsonl, one line per call), as usage rows (usage.Usage._rows). Only for a
    job that is running: when it ends its report's rows reach the ledger, so nothing is counted twice."""
    import time
    since = job.get("started_at")
    named = (job.get("params") or {}).get("tests")
    root = Path(paths.generated)
    out = []
    if not since or not root.is_dir():
        return out
    for log in sorted(root.glob("*/logs/model_usage.jsonl")):
        if isinstance(named, list) and log.parent.parent.name not in named:
            continue
        try:
            if log.stat().st_mtime < since - CLOCK_SLACK_S:
                continue
            lines = log.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for text in lines:
            try:
                line = json.loads(text)
                at = time.mktime(time.strptime(line["at"], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            if at < since - CLOCK_SLACK_S:
                continue
            p, o = line.get("prompt_tokens"), line.get("output_tokens")
            known = isinstance(p, (int, float)) or isinstance(o, (int, float))
            out.append({"test": log.parent.parent.name, "log": str(log), "at": at, "stage": line.get("stage") or line.get("agent") or "?",
                        "model": line.get("model") or "", "backend": line.get("backend") or "local", "calls": 1,
                        "seconds": float(line.get("seconds") or 0),
                        "tokens": (int(p or 0), int(o or 0)) if known else None,
                        "cache": (int(line.get("cache_read_tokens") or 0), int(line.get("cache_write_tokens") or 0)),
                        "cost_usd": None, "failed": 0 if (line.get("outcome") or "ok") == "ok" else 1, "recorded": True})
    return out


# ============================================================
# Rows from one run_report.json
# ============================================================

def stage_rows(job_id, test, report, source):
    rows = []
    for stage, info in (report.get("stages") or {}).items():
        info = info if isinstance(info, dict) else {}
        detail = {k: v for k, v in info.items() if k not in ("seconds", "status")}
        rows.append({"job_id": job_id, "test": test, "stage": stage,
                     "status": info.get("status"), "duration_s": info.get("seconds"),
                     "detail": detail or None, "source_path": str(source)})
    return rows


def step_keyword(keywords, step, label):
    """A step's keyword: by its step index first (the parts file is keyed by it); by its label only when the index
    is not there. A label ("2.1", "3") can be another step's index after an added sub-step or check (RUN-A)."""
    index = str(step.get("step"))
    if index in keywords:
        return keywords[index]
    return keywords.get(label)


def step_proposed(step):
    """A step's "proposed" as the build report has it (build_report.add_step_summary matched the unsettled fixes'
    proposed elements to the step, NEW-177/197: the one place that rule lives); None when it has none."""
    proposed = step.get("proposed")
    return proposed if isinstance(proposed, dict) else None


def with_proposed_elements(report):
    """NEW-208: the report with its steps' "proposed_elements" filled for a report written before the build report
    matched them (build_report.add_proposed_elements: the one rule; a report that has them is returned as it is)."""
    from qeip.commands import load_pipeline_module
    steps = report.get("steps") or []
    if not any(isinstance(s, dict) and isinstance(s.get("proposed"), dict) and s["proposed"].get("unsettled")
               and "proposed_elements" not in s["proposed"] for s in steps):
        return report
    module = load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "build_report.py")
    return module.add_proposed_elements({**report, "steps": copy.deepcopy(steps)})


def step_rows(job_id, test, report, parts, source):
    report = with_proposed_elements(report)
    keywords = {}
    for part in (parts or {}).get("steps") or []:
        if isinstance(part, dict):
            keywords[str(part.get("step"))] = part.get("keyword")
    robot = report.get("run_result") or report.get("robot") or {}
    has_run = bool(robot.get("steps"))
    rows = []
    for step in report.get("steps") or []:
        if not isinstance(step, dict):
            continue
        label = str(step.get("label", step.get("step")))
        element = step.get("element")
        if isinstance(element, dict):
            element = element.get("key") or element.get("text") or json.dumps(element)[:200]
        rows.append({
            "job_id": job_id, "test": test,
            "step_no": step.get("step") if isinstance(step.get("step"), int) else None,
            "step_text": step.get("capability"),
            "action": step.get("capability"),
            "locate": step.get("status"),
            "keyword": step_keyword(keywords, step, label),
            "result": (step.get("run") or "").replace(" ", "_") or None if has_run else None,
            "message": step.get("run_message") or step.get("reason") or None,
            "detail": {"label": label, "page": step.get("page"), "url": step.get("url"), "element": element,
                       "diagnosis": step.get("diagnosis"), "warnings": step.get("warnings"),
                       "pre_actions": len(step.get("pre_actions") or []),
                       # the build's notes of the step, kept out of the generated script (RUL-11): why it is not
                       # automated, warnings, evidence, unverified pre-actions (orchestrator.add_build_notes)
                       "notes": [str(n) for n in step.get("notes") or [] if n] or None,
                       "not_automated": step.get("not_automated") or None,
                       # a supervisor decision not written into the code (NEW-122): shown apart, never as the state
                       "proposed": step_proposed(step)},
            "source_path": str(source)})
    # The steps a failed build did not build (report "failure"): what failed at each.
    built = {r["detail"]["label"] for r in rows}
    for failed in (report.get("failure") or {}).get("steps") or []:
        label = str(failed.get("step"))
        if label in built:
            continue
        rows.append({
            "job_id": job_id, "test": test,
            "step_no": failed["step"] if isinstance(failed.get("step"), int) else None,
            "step_text": failed.get("text"), "action": None, "locate": "NOT_BUILT", "keyword": None,
            "result": None, "message": failed.get("cause"),
            "detail": {"label": label, "failure": failed, "stage": report["failure"].get("stage")},
            "source_path": str(source)})
    return rows


def failure_summary(report):
    """report "failure" (orchestrator.failure_report) and "partial", as the job summary keeps them."""
    failure = report.get("failure")
    if not isinstance(failure, dict):
        return None
    out = {k: failure.get(k) for k in ("stage", "stage_number", "stages", "message", "first_step",
                                        "steps_not_crawled", "log", "log_tail")}
    out["steps"] = failure.get("steps") or []
    return out


# NEW-107: the jobs whose model use goes to the ledger by this one recorder: a build, and a run (its discovery rounds
# build the test again, which calls the models; a run without rounds makes no call, so has no row). A report holds only
# the calls of the invocation that wrote it (model_usage.summarize by build), so a run never counts its build's calls.
MODEL_USE_KINDS = ("build", "run")


def model_rows(job_id, test, folder, report):
    """The build's model use as the ledger keeps it: one row per stage, backend and model, from the build's recorded
    usage (report "model_usage", written by model_usage.py from every call's own log line): calls, failed calls,
    tokens and seconds, local model and Claude alike. A stage that reused its answer made no call, so has no row."""
    rows = []
    for g in (report.get("model_usage") or {}).get("by_stage_backend") or []:
        if not g.get("calls"):
            continue
        rows.append({"job_id": job_id, "test": test, "agent": str(g.get("stage") or "-"), "model": g.get("model") or None,
                     "calls": g.get("calls"), "failed_calls": g.get("failed_calls") or 0, "seconds": g.get("seconds"),
                     "reused": 0,
                     "detail": {"backend": g.get("backend") or "local", "recorded": True,
                                "prompt_tokens": _count(g.get("prompt_tokens")),
                                "output_tokens": _count(g.get("output_tokens")),
                                "cache_read_tokens": _count(g.get("cache_read_tokens")),
                                "cache_write_tokens": _count(g.get("cache_write_tokens"))},
                     "source_path": str(folder / "run_report.json")})
    return rows


def _count(value):
    """A token count, or None (unknown stays unknown)."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def output_file(repo_root, value):
    """The file a report's outputs name (relative to the repository or its agent folder), or None."""
    p = Path(value)
    if not p.is_absolute():
        p = Path(repo_root) / value
        if not p.exists():
            p = Path(repo_root) / "agent" / value
    return p if p.is_file() else None


def script_hash(report, repo_root):
    """One hash of the built test: its script (the final suite the publish engine wrote, else the suite), its data
    (outputs "data") and its test model (the suite's .parts.json: the pages, locators, methods and values the script
    is made from). A change of the script, of the data it reads or of a page or locator it uses is a change of the
    test (FLK-A). Read through the report's outputs, so the same for every framework; None when none is there."""
    outputs = report.get("outputs") or {}
    suite = outputs.get("suite")
    files = []
    for kind in ("final_suite", "suite"):
        value = outputs.get(kind)
        found = output_file(repo_root, value) if isinstance(value, str) else None
        if found:
            files.append(found)
            break
    if isinstance(outputs.get("data"), str):
        files.append(output_file(repo_root, outputs["data"]))
    if isinstance(suite, str):
        files.append(output_file(repo_root, str(Path(suite).with_suffix(".parts.json"))))
    files = [f for f in files if f]
    if not files:
        return None
    digest = hashlib.sha256()
    for f in files:
        digest.update(sha256(f).encode("ascii"))
    return digest.hexdigest()


def artifact_rows(job_id, test, report, repo_root, since):
    rows = []
    outputs = report.get("outputs") or {}
    paths = []
    for kind in ("suite", "final_suite", "data", "plan", "step_plan", "results"):
        value = outputs.get(kind)
        if isinstance(value, str):
            paths.append((kind, value))
    for kind, value in paths:
        p = output_file(repo_root, value)
        if p is None:
            continue
        st = p.stat()
        if since is not None and st.st_mtime < since - CLOCK_SLACK_S:
            continue
        rows.append({"job_id": job_id, "test": test, "kind": kind, "path": str(p),
                     "size": st.st_size, "sha256": sha256(p), "modified_at": st.st_mtime})
    return rows


# ============================================================
# Job summary
# ============================================================

def test_summary(test, report):
    robot = report.get("run_result") or report.get("robot") or {}
    steps = report.get("steps") or []
    located = sum(1 for s in steps if isinstance(s, dict) and s.get("status") in LOCATED)
    stages = report.get("stages") or {}
    failed = [n for n, i in stages.items() if isinstance(i, dict)
              and i.get("status") in ("FAILED", "TIMEOUT")]
    if report.get("error") or failed:
        status = "ERROR"
    elif robot.get("result"):
        status = robot["result"]
    else:
        status = "BUILT" if "generate" in stages else "DONE"
    return {"test": test, "status": status, "steps": len(steps), "located": located,
            "failed_stages": failed, "run": robot.get("result"),
            "step_counts": robot.get("step_counts"),
            "ran_of": (partial_run.of_test({"run": robot.get("result"), "step_counts": robot.get("step_counts")})),
            "seconds": report.get("seconds"),
            "error": report.get("error"), "failure": failure_summary(report),
            "partial": report.get("partial"), "steps_not_crawled": report.get("steps_not_crawled") or [],
            "supervisor": supervisor_summary(report), "claude": claude_summary(report),
            "model": model_summary(report), "run_failure": run_failure(report), "risks": build_risks(report),
            "method_edits": method_edits(report), "stages": stage_summary(report),
            "publish": publish_summary(report),
            "renamed_values": renamed_values(report),
            "examples": examples_summary(report),
            # NEW-247: {"state": checked once / checked twice / failed on a later run, "ready", "why", ...}
            "checked": report.get("checked"),
            "next_action": report.get("next_action")}          # NEW-124: Rebuild / Rerun / Find and fix, and why


def examples_summary(report):
    """What the build recorded of the verified fixes its prompts were shown (learning_store.shown_summary): {"prompts",
    "ids" (the distinct records), "stages": {stage: prompts}}; None when the report has no such key (a build made before
    it was written: not recorded, never "none shown")."""
    shown = report.get("learning_shown")
    if not isinstance(shown, dict):
        return None
    return {"prompts": shown.get("prompts") or 0, "ids": len(shown.get("ids") or []),
            "stages": {s: e.get("prompts") for s, e in (shown.get("stages") or {}).items() if isinstance(e, dict)}}


def stage_summary(report):
    """{stage: {"seconds", "status", "reused", "rerun"}}: what each stage took, whether it reused its
    earlier result, and why a model stage ran again (orchestrator.reused: "the test case changed")."""
    out = {}
    for name, info in (report.get("stages") or {}).items():
        if isinstance(info, dict):
            out[name] = {"seconds": info.get("seconds"), "status": info.get("status"),
                         "reused": info.get("note") == "reused", "rerun": info.get("rerun")}
    return out or None


# ============================================================
# Build risks: the build's own warnings that predict a failing run
# ============================================================
#
# The stages print these as warnings and the build still ends BUILT;
# runs then fail where they said (a selector that fits no element on
# any scan of its page type; a step whose page was never crawled).

# Each line's kind is told by the mark its single maker writes first (a constant beside the maker), never by its
# words: template_check.NO_ELEMENT_MARK, method_merge.MARKS (publish keeps what a person edited, per method: DEC-25),
# handed_on.CHANGE_MARK.
RISK_OF_MERGE = {"gone": "kept_method_gone", "clash": "edit_clash", "renamed": "renamed_both"}   # merge mark: risk kind
# NEW-279: publish_engine.CALLERS - a test that may need an update after another test's publish changed a method it
# calls is a risk; a caller brought to the new form is information.
RISK_KINDS = ("no_element", "renamed_value", "callers_look") + tuple(RISK_OF_MERGE.values())
MAX_RISK_TEXT = 300


def line_marks():
    """{kind: mark} of every line the build review tells by its mark, each read from its maker: "no_element",
    "renamed_value" and the merge's own kinds as method_merge.MARKS names them."""
    from qeip.frameworks import agent_module
    merge = agent_module("method_merge").MARKS
    marks = {"no_element": agent_module("template_check").NO_ELEMENT_MARK,
             "renamed_value": agent_module("handed_on").CHANGE_MARK}
    marks.update(merge)
    marks.update({f"callers_{kind}": mark for kind, mark in agent_module("publish_engine").CALLERS.items()})
    return marks


def marked_line(text):
    """(kind, what follows the mark) of a stage warning, or (None, text): a "WARNING: " in front of the line, as a
    stage prints it, is not part of it."""
    text = str(text).strip()
    marks = line_marks()
    if not any(text.startswith(mark) for mark in marks.values()):
        text = re.sub(r"^.*?WARNING:?\s*", "", text).strip()
    for kind, mark in marks.items():
        if text.startswith(mark):
            return kind, text[len(mark):]
    return None, text


def classify_warning(text):
    """The risk kind of a stage warning, or None when it is only information (a merge line that only tells what was
    kept or updated). A line about a handed-on value's name (NEW-244: handed_on.change_line, and each scenario that
    takes it, e2e_bridge.renamed_line) is "renamed_value"."""
    kind, _ = marked_line(text)
    kind = RISK_OF_MERGE.get(kind, kind)
    return kind if kind in RISK_KINDS else None


# What follows a merge line's mark is "<file>: <what it says>"; the mark told the kind, these only cut out the names.
FILE_PART = re.compile(r"^(?P<file>[^:]+?): (?P<rest>.*)$")
NAMES_PART = re.compile(r"^[^:]+: (?P<names>.+)$")
RENAME_PART = re.compile(r"^(?P<now>.+?) is your rename of (?P<was>.+?): ")
RESTORED_PART = re.compile(r"^(?P<name>.+?) was removed by you")


def method_edits(report):
    """
    [{"file", "kept", "updated", "new", "added", "renamed", "restored", "outside"}] per file of the publish stage's warnings (publish keeps
    each method a person edited and writes the others again): the methods kept as edited, updated, new, the
    person's own kept, and whether lines outside the methods were kept. Plain text; the page escapes it.
    """
    found = {}
    info = (report.get("stages") or {}).get("publish")
    for warning in (info.get("warnings") or []) if isinstance(info, dict) else []:
        kind, text = marked_line(warning)
        parts = FILE_PART.match(text) if kind in ("kept", "updated", "new", "added", "renamed", "restored", "outside") else None
        if not parts:
            continue
        row = found.setdefault(parts["file"], {"file": parts["file"], "outside": False})
        rest = parts["rest"]
        if kind == "renamed":
            rename = RENAME_PART.match(rest)
            if rename:
                row.setdefault("renamed", []).append(f"{rename['now']} (you renamed {rename['was']}; both are kept)")
        elif kind == "restored":
            restored = RESTORED_PART.match(rest)
            if restored:
                row.setdefault("restored", []).append(restored["name"])
        elif kind == "outside":
            row["outside"] = True
        else:
            names = NAMES_PART.match(rest)
            if names:
                row[kind] = [n.strip() for n in names["names"].split(", ") if n.strip()][:200]
    return list(found.values())[:100]


def publish_summary(report):
    """What the build's publish wrote (NEW-279): {"written": its files, "callers": the other tests whose calls it
    brought to a changed method's new form, "look": the tests that may need an update} - each a line in plain words;
    None for a report without the publish stage's files (a build made before they were kept)."""
    info = (report.get("stages") or {}).get("publish")
    if not isinstance(info, dict) or not isinstance(info.get("written"), list):
        return None
    out = {"written": [str(f) for f in info["written"]][:200], "callers": [], "look": []}
    look = line_marks()["callers_look"]
    for warning in info.get("warnings") or []:
        kind, text = marked_line(warning)
        if kind == "callers_updated":
            out["callers"].append(text[:MAX_RISK_TEXT])
        elif kind == "callers_look":
            out["look"].append(f"{look}{text}"[:MAX_RISK_TEXT])     # "These tests use <method> and may need ..."
    return out


def renamed_values(report):
    """The scenarios of the build's project that take a value by a name a build changed (the portal adds them to the
    publish stage after the build: e2e_bridge.note_renamed_values), each with its Re-link; [] when none."""
    info = (report.get("stages") or {}).get("publish")
    rows = info.get("renamed_values") if isinstance(info, dict) else None
    return [r for r in rows if isinstance(r, dict)][:100] if isinstance(rows, list) else []


def not_crawled_risk(steps):
    steps = list(steps or [])
    if not steps:
        return None
    return {"kind": "not_crawled", "stage": "route", "steps": steps,
            "text": f"step(s) {', '.join(map(str, steps))} run on a page state the crawl never reached: "
                    "their elements are not checked against the application"}


def build_risks(report):
    """[{kind, stage, text, steps}] of a build report (stage warnings, steps not crawled)."""
    risks = []
    crawl = not_crawled_risk(report.get("steps_not_crawled"))
    if crawl:
        risks.append(crawl)
    for stage, info in (report.get("stages") or {}).items():
        for warning in (info.get("warnings") or []) if isinstance(info, dict) else []:
            kind = classify_warning(warning)
            if kind:
                risks.append({"kind": kind, "stage": stage, "steps": None, "text": str(warning)[:MAX_RISK_TEXT]})
    return risks


def run_failure(report):
    """Where a run failed (robot "failure": the step label, keyword, message), or None."""
    failure = (report.get("run_result") or report.get("robot") or {}).get("failure")
    if not isinstance(failure, dict):
        return None
    return {"label": failure.get("label"), "keyword": failure.get("keyword"),
            "message": str(failure.get("message") or "")[:MAX_RISK_TEXT]}


def model_summary(report):
    """The local and Claude model calls of a build or run (report "model_usage"), or None."""
    usage = report.get("model_usage") or {}
    if not usage.get("calls"):
        return None
    return {"calls": usage["calls"], "failed_calls": usage.get("failed_calls"),
            "total_tokens": usage.get("total_tokens"), "seconds": usage.get("seconds"),
            "by_stage": {stage: g.get("calls") for stage, g in (usage.get("by_stage") or {}).items()},
            "by_backend": {backend: g.get("calls") for backend, g in (usage.get("by_backend") or {}).items()}}


MAX_FINDINGS = 40   # supervisor findings kept per test in a job summary


def supervisor_summary(report):
    """The supervisor's checks of a test (orchestrator report "supervisor"), or None when not supervised."""
    sup = report.get("supervisor") or {}
    if not sup.get("checks") and not sup.get("warnings"):
        return None
    findings = []
    for check in sup.get("checks") or []:
        outcome = {(f.get("step"), f.get("kind")): "fixed" for f in check.get("applied") or []}
        outcome.update({(f.get("step"), f.get("kind")): f"not fixed: {f.get('result')}"
                        for f in check.get("rejected") or []})
        for f in check.get("findings") or []:
            fix = f.get("fix") or {}
            fix_id = "|".join(str(v or "") for v in (f.get("step"), fix.get("type"), fix.get("key"),
                                                     fix.get("capability"), fix.get("name")))
            findings.append({"stage": check.get("stage"), "step": f.get("step"), "kind": f.get("kind"), "id": fix_id,
                             "problem": f.get("problem"),
                             "fix": " ".join(str(v) for v in (fix.get("type"), fix.get("key"), fix.get("name")) if v),
                             "outcome": outcome.get((f.get("step"), f.get("kind")),
                                                    "report only" if check.get("mode") == "report" else "-")})
    return {"checks": len(sup.get("checks") or []), "findings": len(findings),
            "fixed": sum(1 for f in findings if f["outcome"] == "fixed"),
            "rounds": sup.get("rounds", 0), "max_rounds": sup.get("max_rounds"),
            "warnings": sup.get("warnings") or [], "list": findings[:MAX_FINDINGS]}


def claude_summary(report):
    """A test's Claude calls in the build or run (plan-based usage), or None without any."""
    usage = report.get("claude_usage") or {}
    if not usage.get("calls"):
        return None
    return {"calls": usage["calls"], "total_tokens": usage.get("total_tokens"),
            "prompt_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("output_tokens"),
            "by_stage": {stage: g.get("calls") for stage, g in (usage.get("by_stage") or {}).items()}}


# ============================================================
# Finish hook
# ============================================================

def ingest_crawl_job(store, job, paths):
    """Crawl summary from run_summary.json / coverage.json of the job's output folder."""
    params = job.get("params") or {}
    out = params.get("out")
    summary = {"out": out}
    if out:
        folder = paths.resolve(out)
        run = read_json(folder / "run_summary.json")
        cov = read_json(folder / "coverage.json")
        fresh = (folder / "run_summary.json").exists() and job.get("started_at") and \
            (folder / "run_summary.json").stat().st_mtime >= job["started_at"] - CLOCK_SLACK_S
        if isinstance(run, dict) and fresh:
            summary.update({k: run.get(k) for k in ("pages", "pages_finished", "states",
                                                    "actions_performed", "wall_minutes",
                                                    "statuses", "unfinished_pages")})
        if isinstance(cov, dict) and fresh:
            summary["coverage"] = cov.get("summary")
            # Finished with some pages failed (a 404, a redirect off the site): findings, not a failed job.
            summary["pages_failed"] = (cov.get("summary") or {}).get("pages_failed") or 0
        if not fresh:
            summary["note"] = "the crawl wrote no new run_summary.json"
    store.update_job(job["id"], summary=summary)
    return summary


def ingest_check_job(store, job, paths):
    """Check jobs print one JSON object as their last line; it becomes the summary."""
    text =Path(job["log_path"]).read_text(encoding="utf-8", errors="replace") \
        if job.get("log_path") and Path(job["log_path"]).exists() else ""
    summary = None
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                summary = json.loads(line)
                break
            except ValueError:
                pass
    store.update_job(job["id"], summary=summary or {"note": "no result line"})
    return summary


def unreported_model_rows(store, job, paths, reported):
    """NEW-26 follow-up: the model calls of a build that ended before a test's report was written (cancelled,
    failed, stopped at its limit) are read from the stage logs live_model_rows reads, as model_calls rows, so the
    use still counts once the build is over. A test with a report has its calls in the report's rows (no double
    count); a log already ingested for this job is not read twice."""
    done = {r["source_path"] for r in store.rows("model_calls", {"job_id": job["id"]}, limit=100000)}
    rows = []
    for r in live_model_rows(paths, job):
        if r["test"] in reported or r["log"] in done:
            continue
        p, o = (r["tokens"] or (None, None))
        rows.append({"job_id": job["id"], "test": r["test"], "agent": r["stage"], "model": r["model"], "calls": 1,
                     "failed_calls": r["failed"], "seconds": r["seconds"], "reused": 0, "recorded_at": r["at"],
                     "detail": {"backend": r["backend"], "recorded": True, "prompt_tokens": p, "output_tokens": o,
                                "cache_read_tokens": r["cache"][0], "cache_write_tokens": r["cache"][1],
                                "from_log": True},
                     "source_path": r["log"]})
    return rows


def ingest_orchestrator_job(store, job, paths, settings=None, secrets=None):
    """Ledger rows for every test the job touched; job.summary gets the per-test table."""
    since = job.get("started_at")
    reports = job_reports(paths.generated, job)
    tests, replaced = [], False
    for report_path in reports:
        report = load_run_report(report_path)
        if report is None:
            continue
        test = test_name(report_path)
        folder = report_path.parent
        parts = read_json(folder / "generated_test.parts.json")
        store.add_rows("stage_outcomes", stage_rows(job["id"], test, report, report_path))
        store.add_rows("step_outcomes", step_rows(job["id"], test, report, parts, report_path))
        if job["kind"] in MODEL_USE_KINDS:
            if not replaced:       # DEC-33: this job's usage rows are replaced, never added to (a second ingest)
                store.delete_rows("model_calls", {"job_id": job["id"]})
                replaced = True
            store.add_rows("model_calls", model_rows(job["id"], test, folder, report))
        store.add_rows("artifacts", artifact_rows(job["id"], test, report, paths.repo, since))
        row = test_summary(test, report)
        if job["kind"] == "build":
            row["script_hash"] = script_hash(report, paths.repo)    # flakiness restarts only when this changes
        if job["kind"] == "run" and keep_job_result(paths, job, test, report, report_path, settings):
            row["own_result"] = True        # this job's result folder is kept: its link opens it, not the latest
            keep_failure_record(paths, job, test, report, secrets)
        tests.append(row)
    totals = {}
    for t in tests:
        totals[t["status"]] = totals.get(t["status"], 0) + 1
    summary = {"tests": tests, "totals": totals, "reports": len(tests)}
    if job["kind"] in MODEL_USE_KINDS:
        if not replaced:
            store.delete_rows("model_calls", {"job_id": job["id"]})
        store.add_rows("model_calls", unreported_model_rows(store, job, paths, {t["test"] for t in tests}))
    if not tests:
        summary["note"] = "no run_report.json written by this job"
    stopped = (job.get("summary") or {}).get("note") if isinstance(job.get("summary"), dict) else None
    if isinstance(stopped, str) and stopped.startswith("stopped:"):
        summary["note"] = stopped            # the runner's reason (the monthly model limit) stays on the job
    store.update_job(job["id"], summary=summary)
    return summary
