"""
Heals written back after a run (NEW-73): every heal of a build's run is written into the build at once, whatever
the step - the test is being built then, no approval. The one exception: a test whose published file a person
edited by hand (publish keeps it) - its heals wait, with the reason, until the build runs with Discard edits or
--approve-heals. The test case files are never touched: heals go into the step plan and the generated scripts.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import argparse
import re
import shutil
from pathlib import Path

import run_heal
import run_repair
from crawl_scans import captured_key, captured_scan, save_captured
from build_common import load, save
from run_results import RUN_PASS, run_entry, RUN_ENTRY

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CAPTURE_DIR",
    "apps_folder",
    "HEAL_REVIEW_DIR",
    "ROUTE_FILE",
    "placed_before",
    "run_test",
    "test_name",
)


# ============================================================
# Heals written back (run_heal.py)
# ============================================================

def write_heal(out, library, test, heal, folder):
    """
    One heal into the build, as a discovery round's repair: the page it was
    healed on joins the crawl (save_captured) and the step plan takes the
    element the run acted on (run_repair.relocate, choose). Returns relocate's answer.
    """

    label = heal["label"]
    try:
        entry = run_repair.plan_entry(load(Path(out) / "step_plan.json"), label) or {}
    except (OSError, ValueError):
        entry = {}
    after, identity = placed_before(out, label)
    name = captured_key(test, label)
    captured = save_captured(library, name, folder, {"test": test, "step": label, "text": entry.get("description"),
                                                     "after": after, "popups_closed": [], "healed": True}, identity)
    return run_repair.relocate(out, label, captured_scan(captured, folder), choose=heal.get("selector"))


HAND_EDITED_WHY = "not written: the test was edited by hand (build with Discard edits to apply it)"
APPROVED_KEPT = "approved: in the build; the test file keeps its hand edits (build with Discard edits to replace it)"


def hand_edited(out, args, label=None):
    """
    Whether the build's test file, as published for this build, is one a person edited by hand and publish kept
    (publish_engine.edited_by_hand - the one check). label: a step's - then whether a method a person edited
    implements that step (DEC-25: per method; the test's other steps are not held). Never when the build discards
    edits (it wrote the file again). For several steps of one run, see step_held: it reads the published files once.
    """

    if getattr(args, "discard_edits", False) or not getattr(args, "framework", None):
        return False
    if label is not None:
        return step_held(out, args)(label)
    import publish_engine
    try:
        return publish_engine.edited_by_hand(args.framework, Path(out).name, apps_folder(args), framework_targets(args))
    except (OSError, ValueError):
        return False


def framework_targets(args):
    return [t.strip() for t in str(getattr(args, "framework_targets", "") or "").split(",") if t.strip()]


def step_held(out, args):
    """A function of a heal's step label, answering hand_edited(per step) for the whole run: the manifest and the
    published files are read once, not once per heal."""

    if getattr(args, "discard_edits", False) or not getattr(args, "framework", None):
        return lambda label: False
    import publish_engine
    model = {}
    for published in sorted(Path(out).glob("*" + publish_engine.PUBLISHED_MODEL.format(suite="")))[:1]:
        model = load(published)
    try:
        return publish_engine.edited_step_checker(args.framework, Path(out).name, apps_folder(args),
                                                  framework_targets(args), model)
    except (OSError, ValueError):
        return lambda label: False


def apply_heals(out, library, test, edited=False):
    """
    The run's heals written back (see the module's docstring): every one at once (write_heal), whatever the step.
    edited: the test's file was edited by hand and kept - its heals wait for a person instead; or a function of the
    heal's step label (DEC-25: only a step whose method a person edited waits)
    (<out>/captures/heal-review/<label>, run_repairs.json "status": "review", with the reason). Returns
    (applied, waiting) lists of the heals with "status".
    """

    out = Path(out)
    try:
        heals = load(out / CAPTURE_DIR / run_heal.HEAL_DIR / run_heal.HEALS_FILE).get("heals") or []
    except (OSError, ValueError):
        return [], []
    applied, waiting = [], []
    for heal in heals:
        record = {"repair": "heal", **{k: heal.get(k) for k in ("label", "old", "new", "key", "by", "why")}}
        waits = edited(heal["label"]) if callable(edited) else edited
        if waits:
            kept = out / CAPTURE_DIR / HEAL_REVIEW_DIR / re.sub(r"[^0-9a-z.]+", "-", heal["label"].lower())
            shutil.rmtree(kept, ignore_errors=True)
            shutil.copytree(heal["folder"], kept)
            done = {**heal, "status": "review", "reason": HAND_EDITED_WHY, "folder": str(kept)}
            waiting.append(done)
        else:
            found = write_heal(out, library, test, heal, Path(heal["folder"]))
            done = {**heal, "status": "applied" if found["element"] is not None else f"not applied: {found['why']}"}
            (applied if found["element"] is not None else waiting).append(done)
        run_repair.record(out, {**record, "status": done["status"], "folder": done["folder"],
                                **({"reason": done["reason"]} if waits else {})})
        print(f"  [heal] step {heal['label']}: {heal['old']} -> {heal['new']} - {done['status']}"
              + (f" ({HAND_EDITED_WHY}; --approve-heals)" if waits else ""))
    return applied, waiting


def heals_written(test_case_file, out, scan_source, args, library, report):
    """
    After a run: its heals written back (apply_heals, report "heals":
    "applied", "review" - a hand-edited test's). A run that passed with heals applied is built
    again from Assign pages up to publish - no run again: this run showed
    the new elements work - and keeps this run's result. Returns the report.
    """

    if not (report.get("heals") or {}).get("heals") or not library:
        return report
    applied, waiting = apply_heals(out, library, test_name(test_case_file),
                                  step_held(out, args))
    report["heals"].update(applied=applied, review=waiting)
    if applied and run_entry(report).get("result") == RUN_PASS:
        rebuild_args = argparse.Namespace(**dict(vars(args), start_at="pages", stop_after="publish",
                                                 discovering=False))
        rebuilt = run_test(test_case_file, out, scan_source, rebuild_args)
        for key in (RUN_ENTRY, "heals"):
            rebuilt[key] = report.get(key)
        rebuilt.setdefault("stages", {})["run"] = (report.get("stages") or {}).get("run")
        report = rebuilt
    save(Path(out) / "run_report.json", report)
    return report


def approve_heals(test_case_file, out, scan_source, args, labels):
    """
    --approve-heals: the heals waiting for a person (a hand-edited test's; run_repairs.json
    "review") written back for `labels` ("all", or a comma list) into the build, and the
    test built again from Assign pages up to publish. A test still edited by hand keeps its file (never
    overwritten - build with Discard edits to replace it): the record then says APPROVED_KEPT, with the old and
    new locator for the person to change by hand. Returns the report.
    """

    out = Path(out)
    library = load(out / ROUTE_FILE).get("library")
    wanted = None if labels.strip().lower() == "all" else {l.strip() for l in labels.split(",") if l.strip()}
    made = run_repair.repairs(out)
    held = step_held(out, args)
    done = 0
    for record in made:
        if record.get("repair") != "heal" or record.get("status") != "review":
            continue
        if wanted is not None and str(record.get("label")) not in wanted:
            continue
        heal = {**record, "selector": run_heal.base_selector(record.get("new") or "")}
        found = write_heal(out, library, test_name(test_case_file), heal, Path(record["folder"]))
        approved = APPROVED_KEPT if held(str(record.get("label"))) else "approved"
        record["status"] = approved if found["element"] is not None else f"not applied: {found['why']}"
        print(f"  [heal] step {record['label']}: {record['old']} -> {record['new']} - {record['status']}")
        done += found["element"] is not None
    save(out / run_repair.REPAIRS_FILE, {"repairs": made})
    if not done:
        print("  [heal] nothing to approve")
        return {}
    approve_args = argparse.Namespace(**dict(vars(args), start_at="pages", stop_after="publish", discover=0))
    return run_test(test_case_file, out, scan_source, approve_args)
