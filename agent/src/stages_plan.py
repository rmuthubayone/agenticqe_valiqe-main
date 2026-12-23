"""
Plan steps, elements and pages: the plan, locate and pages stages, the plan kept for unchanged steps, and the
elements a live run proved.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import hashlib
import json
import time
from pathlib import Path

import framework_index
import learning_store
import model_backend
import run_repair
import step_reuse
from build_common import (
    StageError,
    agent,
    file_hash,
    learning_app,
    load,
    log_lines,
    model_stage,
    reset_log,
    run_command,
    save,
)
from stage_reuse import (
    MODEL_STAGE_CODE,
    FINDING_CODE_KEY,
    LOCATE_PROMPTS,
    PLAN_PROMPTS,
    PROMPT_MODEL_KEY,
    code_hashes,
    mapping_hash,
    plan_code_hashes,
    plan_settings_input,
    plan_view_hash,
    prompt_model_changes,
    prompt_model_input,
    record_built_from,
    reused,
    settings_input,
    step_reading_hashes,
)
from run_results import RUN_FAIL, RUN_PASS, run_entry
from stages_identify import locate_test_case, pipeline_test_case

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "PAGE_TYPES_FILE",
    "ROUTE_PAGES_FILE",
)


def learned_input(context, stage, test_case_file):
    """{"learning_sha256": ...} of the verified corrections of the build's application the stage's model is shown
    for this test's steps (learning_store.py), else {}: an earlier answer made without them is not reused once there
    are some."""

    try:
        steps = load(test_case_file).get("steps") or []
    except (OSError, ValueError, AttributeError):
        return {}
    return learning_store.reuse_input(stage, [s for s in steps if isinstance(s, dict)], Path(context["out"]).name,
                                      app=learning_app(context))


def stage_plan(context):
    """
    Plan steps: the steps with the test data Identify pages settled
    (plan_view: the crawl's examples and the session it adds do not
    count, so a new example alone maps nothing again).
    """

    plan = context["paths"]["plan"]
    # The framework's keywords on the steps' pages, offered to the model to reuse.
    offered = framework_index.write_offered(context["out"], pipeline_test_case(context))
    inputs = {
        "test_case_sha256": plan_view_hash(pipeline_test_case(context)),
        "code_sha256": plan_code_hashes(),
        "framework_keywords_sha256": file_hash(offered),
        **plan_settings_input(MODEL_STAGE_CODE),
        **prompt_model_input(PLAN_PROMPTS, model_backend.local_model()),
        **learned_input(context, "plan", pipeline_test_case(context)),
    }

    if reused(context, "plan", plan, inputs):
        reuse_published(context)
        return

    reset_log(context, "plan")
    # The steps whose wording and page did not change keep their plan: only the others are planned again.
    views = plan_step_views(pipeline_test_case(context), context["out"])
    keep = keep_plan(context, plan, inputs, views)

    try:
        model_stage(
            context, "plan",
            agent("local_Agent.py") + [pipeline_test_case(context), plan, "--framework-keywords", offered]
            + (["--keep", keep] if keep else []),
        )
    except StageError:
        # local_Agent saves which steps blocked the plan, and why.
        errors_file = plan.with_name(f"{plan.stem}.errors.json")

        if errors_file.exists():
            errors = load(errors_file)
            context["report"]["stages"]["plan"]["failed_steps"] = errors["steps"]
            context["report"]["stages"]["plan"]["attempts"] = errors.get("attempts")

        raise
    finally:
        context["report"]["stages"]["plan"]["warnings"] = log_lines(
            context["logs"] / "plan.log", r"WARNING|Attempt \d+ failed"
        )
        # The model's raw answers, accepted and rejected (local_Agent.py).
        answers_file = plan.with_name(f"{plan.stem}.answers.json")

        if answers_file.exists():
            context["report"]["stages"]["plan"]["answers"] = str(answers_file)

    record_built_from(plan, inputs)
    data = load(plan)
    data["metadata"]["step_views"] = views         # what the next build compares its steps with (keep_plan)
    save(plan, data)
    reuse_published(context)


# ------------------------------------------------------------
# Plan steps: only the steps that changed
# ------------------------------------------------------------

PLAN_KEEP_FILE = "capability_plan.keep.json"    # <out>/: the earlier plan of the unchanged steps (local_Agent --keep)
# The inputs that must be the same for an earlier answer to be kept: the code and the settings the prompt is made
# with besides the steps' views (a step's wording, page and offered keywords).
KEEP_PLAN_INPUTS = ("code_sha256", "settings_sha256")


def plan_step_views(test_case_file, out):
    """
    [{"model": number the model sees, "expanded": number in the plan, "view": hash}] of the steps the model plans
    (an added check is named by code). The view is what Plan steps reads of a step: its wording (the step as
    written, without the crawl's example) and the page the route put it on, with the framework keywords offered
    there - a step whose view is the same keeps its plan.
    """

    def read(name):
        try:
            return load(Path(out) / name)
        except (OSError, ValueError):
            return {}

    steps = [s for s in load(test_case_file).get("steps") or [] if isinstance(s, dict)]
    expanded = any(step.get("derived_from") for step in steps)
    pages, offered = read(ROUTE_PAGES_FILE), read(framework_index.KEYWORDS_FILE)
    views = []
    for step in steps:
        if step.get("derived_from"):
            continue
        number = str(step.get("step"))
        wording = {key: value for key, value in step.items() if key not in ("step", "label", "data_example")}
        view = {"step": wording, "page": pages.get(number),
                "offered": sorted(entry.get("name") for entry in offered.get(number) or [])}
        views.append({
            "model": int(step.get("label") or step["step"]) if expanded else int(step["step"]),
            "expanded": int(step["step"]),
            "view": hashlib.sha256(json.dumps(view, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
            "text": step.get("description"),        # a proven step keeps its plan while this is the same (NEW-111)
        })
    return views


def kept_steps(previous, current):
    """{model number now: the earlier step} of the steps whose view did not change - each earlier step kept once,
    the one at the same number first (a step moved by an insert above it is kept too)."""

    free = {}
    for step in previous:
        free.setdefault(step.get("view"), []).append(step)
    kept = {}
    for step in current:
        options = free.get(step["view"]) or []
        if options:
            earlier = next((s for s in options if s.get("model") == step["model"]), options[0])
            options.remove(earlier)
            kept[step["model"]] = earlier
    return kept


def proven_kept(out, earlier, previous, views, kept):
    """
    {model number now: the earlier step} of the steps a live run proved (run_repair.live_proof, NEW-111) that
    kept_steps did not keep - their page on the route or the keywords offered there changed: a step whose text is
    the one proven and that the earlier plan maps, at the same number, to the keyword the run proved keeps it.
    """

    steps = (run_repair.live_proof(out) or {}).get("steps") or {}
    mapping = {item.get("source_step"): item.get("capability") for item in earlier.get("test_mapping") or []}
    taken = {id(step) for step in kept.values()}
    found = {}
    for view in views:
        known = steps.get(str(view["model"])) or {}
        if view["model"] in kept or not known.get("keyword") or known.get("text") != view.get("text"):
            continue
        before = next((s for s in previous if s.get("model") == view["model"] and id(s) not in taken), None)
        if before and mapping.get(before.get("expanded")) == known["keyword"]:
            found[view["model"]] = before
    return found


def keep_answer(earlier, previous, kept):
    """The earlier plan's answer for the kept steps, numbered as now: {"pages": their keywords' definitions,
    "test_mapping": [{"source_step", "capability", "arguments"}]} - as local_Agent reads a model's answer."""

    renumber = {step["expanded"]: model for model, step in kept.items()}
    mapping = [{"source_step": renumber[item["source_step"]], "capability": item["capability"],
                "arguments": item.get("arguments") or {}}
               for item in earlier.get("test_mapping") or [] if item.get("source_step") in renumber]
    names = {item["capability"].lower() for item in mapping}
    capabilities = [capability for page in earlier.get("pages") or [] for component in page.get("components") or []
                    for capability in component.get("capabilities") or []
                    if str(capability.get("name", "")).lower() in names]
    return {"pages": [{"name": "kept", "components": [{"name": "kept", "capabilities": capabilities}]}],
            "test_mapping": mapping}


def keep_plan(context, plan, inputs, views):
    """
    <out>/capability_plan.keep.json for local_Agent --keep: the earlier plan of the steps whose view
    (plan_step_views) did not change, and of the steps a live run proved (proven_kept: also when their view, the
    planning code or the plan's settings changed - local_Agent checks a kept plan as a model's answer). None -
    every step planned - without an earlier plan with its step views, or with --fresh.
    """

    keep_file = Path(context["out"]) / PLAN_KEEP_FILE
    keep_file.unlink(missing_ok=True)
    if context["args"].fresh or not Path(plan).exists():
        return None
    try:
        earlier = load(plan)
    except (OSError, ValueError):
        return None
    metadata = earlier.get("metadata") or {}
    previous = metadata.get("step_views")
    before = metadata.get("built_from") or {}
    if not previous:
        return None
    changed = (any(before.get(key) != inputs.get(key) for key in KEEP_PLAN_INPUTS)
               or prompt_model_changes(before.get(PROMPT_MODEL_KEY), inputs.get(PROMPT_MODEL_KEY)))
    kept = {} if changed else kept_steps(previous, views)
    proven = proven_kept(context["out"], earlier, previous, views, kept)
    answer = keep_answer(earlier, previous, {**kept, **proven})
    if not answer["test_mapping"]:
        return None
    save(keep_file, answer)
    kept = sorted(item["source_step"] for item in answer["test_mapping"])
    print(f"  [plan] {len(kept)} of {len(views)} step(s) keep their plan (wording and page unchanged"
          + (f"; {len(proven)} proven by a run" if proven else "") + f"); {len(views) - len(kept)} planned again")
    context["report"]["stages"]["plan"]["kept_steps"] = kept
    if proven:
        context["report"]["stages"]["plan"]["proven_steps_kept"] = sorted(proven)
    return keep_file


def reuse_published(context):
    """
    A step bound to an element a published keyword of the same action
    type acts on takes that keyword's name (framework_index.reuse_names,
    code only): the plan file is renamed in place; the renames go to the
    report. The same every build while the framework is unchanged, so
    Find elements' inputs stay the same.
    """

    plan = context["paths"]["plan"]
    if not plan.exists():
        return
    data = load(plan)
    expanded = context["paths"]["expanded"]
    steps = load(expanded).get("steps") or [] if expanded.exists() else []
    labels = {str(step["step"]): str(step.get("label") or step["step"]) for step in steps}
    texts = {str(step["step"]): step.get("description") or "" for step in steps}
    renames = framework_index.reuse_names(data, context["report"].get("crawl_bindings"),
                                          framework_index.load_index(), labels, texts)
    if renames:
        save(plan, data)
        for item in renames:
            print(f"  Reused: step {item['step']} \"{item['from']}\" -> published \"{item['to']}\"")
    context["report"]["stages"]["plan"]["framework_reuse"] = renames


def stage_locate(context):
    paths = context["paths"]
    inputs = {
        "test_case_sha256": file_hash(locate_test_case(context)),
        "mapping_sha256": mapping_hash(paths["plan"]),
        "merged_sha256": file_hash(paths["merged"]),
        "code_sha256": code_hashes(),
        **({FINDING_CODE_KEY: step_reading_hashes()} if step_reading_hashes() else {}),
        **settings_input(MODEL_STAGE_CODE),
        **prompt_model_input(LOCATE_PROMPTS, model_backend.local_model()),
        **learned_input(context, "locate", locate_test_case(context)),
    }

    if reused(context, "locate", paths["step_plan"], inputs):
        return

    # Per-step reuse (GAP-08): a step whose text and page scans are unchanged keeps the element found for it last
    # time, when the finding settings (code, settings, learned examples) are the same; --fresh finds every step.
    settings = {key: value for key, value in inputs.items()
                if key not in ("test_case_sha256", "mapping_sha256", "merged_sha256", FINDING_CODE_KEY)}
    reuse = [] if context["args"].fresh else [
        "--reuse-file", Path(context["out"]) / step_reuse.REUSE_FILE,
        "--reuse-key", hashlib.sha256(json.dumps(settings, sort_keys=True, default=str).encode("utf-8")).hexdigest()]
    if reuse:
        # NEW-133: a step a live run proved gets its element back before the search, not after it.
        reuse += ["--proven-file", proven_for_search(context)]

    reset_log(context, "locate")
    model_stage(
        context, "locate",
        agent("locator_agent.py") + [
            paths["merged"], paths["step_plan"],
            "--test-case", locate_test_case(context),
            "--capability-plan", paths["plan"],
        ] + reuse,
    )
    record_built_from(paths["step_plan"], inputs)
    metadata = load(paths["step_plan"]).get("metadata") or {}
    steps_reused, steps_proven = metadata.get("steps_reused") or [], metadata.get("steps_proven") or []
    context["report"]["stages"].setdefault("locate", {})["steps_reused"] = len(steps_reused)
    if steps_reused:
        print(f"  [locate] {len(steps_reused)} step(s) reused: unchanged since the last build")
    if steps_proven:
        context["report"]["stages"]["locate"]["steps_proven"] = steps_proven
        print(f"  [locate] {len(steps_proven)} step(s) kept with the element a live run proved: not searched")
    # NEW-111: the steps a run proved get their element back before the stage's check sees the step plan.
    keep_proven(context)


# Proof (NEW-111, run_repair's section "Proof"): every step that passed in a live run keeps its element and its
# keyword through every rebuild; a dry run checks the script's syntax and proves nothing (BUG-01). A correction made
# to a step after its proof wins over it - a run repair or a heal written back (run_repairs.json, its "at"): the
# proof of that step is withdrawn, never put back over the correction. The supervisor's choice wins only when it
# points back to another page state (step_words "points_back_phrases": the element sits on the page after the
# click, an earlier or later state): any other choice of another element for a proven step is not kept.
PROOF_RUN = run_repair.PROOF_RUN
CORRECTING_REPAIRS = run_repair.CORRECTING_REPAIRS
SUPERVISOR_CHOICE = "chosen by the supervisor"   # the reason supervisor.fix_element gives the element it chose
live_proof = run_repair.live_proof


def record_proof(out, report, started=None):
    """
    After a build: the steps its live run passed recorded as proven (run_repair.record_proven), also when the run
    failed later; the step it failed on loses its proof, and so does a step a supervisor's finding of this build
    (saved since `started`, a time.time()) points back at (pointed_back: the run reached the page after its
    wrong click). A step placed as passed only by its task's failure (run_inferred) proves nothing. Returns how
    many steps are proven.
    """

    robot = run_entry(report)
    if robot.get("mode") != PROOF_RUN or robot.get("result") not in (RUN_PASS, RUN_FAIL):
        return 0
    results = [(str(step.get("label", step.get("step"))), step) for step in report.get("steps") or []
               if step.get("run")]
    passed = {label for label, step in results if step["run"] == RUN_PASS and not step.get("run_inferred")}
    failed = {label for label, step in results if step["run"] == RUN_FAIL}
    failure = robot.get("failure") or {}
    if robot.get("result") == RUN_FAIL and (failure.get("label") or failure.get("step")):
        failed.add(str(failure.get("label") or failure.get("step")))
    if started is not None:
        failed |= pointed_back(out, lambda label: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)))
    if not results:
        passed = None if robot.get("result") == RUN_PASS else set()
    return run_repair.record_proven(out, passed, failed)


def points_back(text):
    """Whether a correction's words point to another page state than the step's (step_words points_back_phrases)."""

    from locator_actions import ACTION_CATALOG
    lowered = " ".join(str(text or "").lower().split())
    return any(phrase in lowered for phrase in (ACTION_CATALOG.get("step_words") or {}).get("points_back_phrases") or ())


def pointed_back(out, since):
    """The labels a supervisor's finding saved after their proof (since(label)) names with words pointing back to
    another page state (points_back): the proven element itself was judged there."""

    import supervisor
    labels = set()
    for result_file in (Path(out) / supervisor.FOLDER).glob("*.json"):
        try:
            findings = load(result_file).get("findings")
            saved = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(result_file.stat().st_mtime))
        except (OSError, ValueError, AttributeError):
            continue
        for finding in findings if isinstance(findings, list) else []:
            label = str((finding or {}).get("step"))
            if saved >= since(label) and points_back(f"{finding.get('kind')} {finding.get('problem')}"):
                labels.add(label)
    return labels


def corrected_after(out, proof):
    """The labels of the proven steps a correction after their proof points elsewhere (see PROOF_RUN): a run repair
    or heal written back that put another element on the step, the supervisor's choice of another element pointing
    back to another page state, or a supervisor's finding on the proven element pointing back."""

    try:
        plan = load(Path(out) / "step_plan.json")
    except (OSError, ValueError):
        return []
    steps = proof.get("steps") or {}

    def since(label):
        return str((steps.get(label) or {}).get("at") or proof["at"])

    repaired = {str(repair.get("label")) for repair in run_repair.repairs(out)
                if run_repair.correcting(repair) and str(repair.get("at") or "") >= since(str(repair.get("label")))}
    pointed = pointed_back(out, since)
    labels = []
    for entry in plan.get("steps") or []:
        label = str(entry.get("label", entry.get("step")))
        known, element = steps.get(label), entry.get("element")
        if not known:
            continue
        if label in pointed:
            labels.append(label)
            continue
        if not element or not known.get("identity") or run_repair.identity_of(element) == known.get("identity"):
            continue
        reason = str(entry.get("reason") or "")
        if label in repaired or (reason.startswith(SUPERVISOR_CHOICE) and points_back(reason)):
            labels.append(label)
    return labels


def withdraw_corrected(context):
    """The proof of the steps corrected after it (corrected_after) withdrawn, see PROOF_RUN."""

    out, report = Path(context["out"]), context["report"]
    proof = live_proof(out)
    if proof is None and (out / run_repair.PROVEN_FILE).exists():
        warning = f"{run_repair.PROVEN_FILE}: not from a live run (a dry run proves syntax only): not used"
        if warning not in report.setdefault("warnings", []):
            report["warnings"].append(warning)
    withdrawn = corrected_after(out, proof) if proof is not None else []
    if withdrawn:
        proof["steps"] = {k: v for k, v in (proof.get("steps") or {}).items() if k not in withdrawn}
        save(out / run_repair.PROVEN_FILE, proof)
        print(f"  [pages] step(s) {', '.join(withdrawn)}: corrected after the run that proved them: correction kept")
        report.setdefault("proof_withdrawn", []).extend(withdrawn)


def proven_for_search(context):
    """<out>/proven_search.json for Find elements (run_repair.proven_for_search), after the corrections made since
    a step's proof withdrew it (NEW-133: a proven step whose element is still in the pool is not searched)."""

    withdraw_corrected(context)
    path = Path(context["out"]) / run_repair.PROVEN_SEARCH_FILE
    save(path, run_repair.proven_for_search(context["out"]))
    return path


def keep_proven(context):
    """What runs proved kept through a rebuild (run_repair.apply_proven), see PROOF_RUN: right after Find elements,
    before its check, and again before Assign pages."""

    out, report = Path(context["out"]), context["report"]
    withdraw_corrected(context)
    restored = run_repair.apply_proven(out)
    if restored:
        print(f"  [pages] step(s) {', '.join(restored)}: the element a run proved (or a repair not yet run) is kept")
        report.setdefault("proven_kept", []).extend(restored)


def stage_pages(context):
    paths = context["paths"]
    reset_log(context, "pages")
    keep_proven(context)
    types = Path(context["out"]) / PAGE_TYPES_FILE
    route_pages = Path(context["out"]) / ROUTE_PAGES_FILE
    run_command(
        context, "pages",
        agent("local_Agent.py") + [
            "--pages-from", paths["step_plan"], "--plan", paths["plan"],
        ] + (["--page-types", types] if types.exists() else [])
        + (["--route-pages", route_pages] if route_pages.exists() else []),
    )
    context["report"]["stages"]["pages"]["warnings"] = log_lines(
        context["logs"] / "pages.log", r"WARNING"
    )
