"""
Enrich test cases and Identify pages and elements: the expand, route, prune and merge stages, and the route's
elements bound for Find elements.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import hashlib
import json
import shutil
import time
from pathlib import Path

import concrete_steps
import dom_pruner
import run_repair
import model_usage
import locator_agent
import secret_values
import type_corrections
from crawl_scans import (
    captured_popups,
    UserTypeQuestion,
    crawl_identities,
    crawl_roots,
    crawled_without_user_type,
    is_crawl_output,
    page_types,
    login_of,
    popup_controls,
    select_for_test,
    test_identity,
)
from test_data import (
    apply_to_test_case,
    review as data_review,
    settle as settle_data,
    text_decisions,
    unmarked_test_case,
)
from build_common import (
    MODEL_USAGE_FILE,
    build_settings,
    StageError,
    agent,
    ask_models,
    file_hash,
    load,
    log_lines,
    reset_log,
    run_command,
    run_logged,
    run_process,
    save,
)
from build_scans import (
    add_closest_states,
    app_configs,
    crawl_page_label,
    other_recordings,
    pruned_file,
    scan_time,
    select_scans,
    stamp_page,
)
from stage_reuse import built_from, record_built_from, reused, settings_input

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CAPTURE_DIR",
    "CODE_DIR",
    "CONCRETE_INFO",
    "CONCRETE_TEST_CASE",
    "CONCRETE_TIMEOUT",
    "PAGE_TYPES_FILE",
    "POPUPS_FILE",
    "REVIEW_FILE",
    "ROUTE_ELEMENTS_FILE",
    "ROUTE_LOCK",
    "ROUTE_PAGES_FILE",
    "RUN_TIMEOUT",
    "test_name",
)


# ------------------------------------------------------------
# Identify pages (the route)
# ------------------------------------------------------------

# The code the route's answer depends on.
ROUTE_CODE = ("crawl_scans.py", "app_index.py", "test_data.py", "test_case_format.py",
              # the element check: Find elements' evidence check on the cleaned elements
              "locator_agent.py", "dom_pruner.py", "stable_selectors.py",
              # elements published keywords act on come first among equals
              "framework_index.py", "script_index.py")
# The files whose settings change the route: its code, and how qe_common reads a step (a rule switch).
ROUTE_SETTINGS = ROUTE_CODE + ("qe_common.py",)
# What the route reads of each crawled page: a change in one of them routes again.
CRAWL_FILES = ("crawl_report.json", "states.json", "transitions.json")


def crawl_fingerprint(library):
    """
    Hash of what the route reads of a crawl: each page's report, states
    and transitions (their size and time - a crawl holds thousands of
    pages) and the signed-in identities' sessions.
    """

    parts = []

    for root in crawl_roots(library):
        for folder in sorted(path for path in Path(root).iterdir() if path.is_dir()):
            for name in CRAWL_FILES:
                try:
                    stat = (folder / name).stat()
                except OSError:
                    continue
                parts.append(f"{folder.name}/{name} {stat.st_size} {stat.st_mtime_ns}")

    for name, session in sorted(crawl_identities(library).items()):
        try:
            changed = Path(session).stat().st_mtime_ns if session else ""
        except OSError:
            changed = ""
        parts.append(f"identity {name} {session} {changed}")

    # The page types a person's corrections gave the crawl's pages (NEW-217): the route's page types change with them.
    corrected = [type_corrections.digest(root) for root in crawl_roots(library)]
    if any(corrected):
        parts.append(f"corrected page types {' '.join(corrected)}")

    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def stable(value):
    """value with its sets as sorted lists and its keys in order: the same settings give the same JSON."""

    if isinstance(value, dict):
        return {str(key): stable(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [stable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(str(item) for item in value)
    return value


def route_test_case(context):
    """
    The test case the route places: the test with its added checks
    (test_case.checks.json, the expand stage's) when there is one, each
    step numbered by its label - "7", an added check "7.1" - the numbers
    the data decisions and their corrections use.
    """

    checks = context["paths"]["checks"]
    test_case = json.loads(json.dumps(load(checks) if checks.exists() else context["test_case"]))

    for step in test_case.get("steps") or []:
        if isinstance(step, dict) and step.get("label"):
            label = str(step["label"])
            step["step"] = int(label) if label.isdigit() else label

    return test_case


def route_inputs(context):
    """What a crawl route is made from: the test with its checks, its data decisions, the data settings, the crawl, the code."""

    corrections = context["corrections_file"]
    settings = json.dumps(stable(context["data_config"]), sort_keys=True, default=str)
    checks = context["paths"]["checks"]

    return {
        "test_case_sha256": file_hash(checks if checks.exists() else context["test_case_file"]),
        "corrections_sha256": file_hash(corrections) if corrections.exists() else None,
        "data_config_sha256": hashlib.sha256(settings.encode("utf-8")).hexdigest(),
        "crawl_sha256": crawl_fingerprint(context["library"]),
        "code_sha256": {name: file_hash(CODE_DIR / name) for name in ROUTE_CODE if (CODE_DIR / name).exists()},
        # The settings of that code (a rule switch of the element check): a route made with others is not reused.
        **settings_input(ROUTE_SETTINGS),
        # Only when on: an earlier route made with it off stays reused while it is off.
        **({"gap_pages": True} if build_settings(context["args"]).gap_pages else {}),
    }


def stage_route(context):
    """
    Identify pages: the page state each step runs in. Scans from a crawl:
    the steps followed through the crawl's state graph (crawl_scans.py) -
    the states on the test's route, each step's state, the elements the
    route tied steps to, the crawl's actions between its states - and
    the test data decisions; reused while route_inputs are unchanged.
    Other scans (the test's own, --scans, a scan library): chosen by the
    steps' page fields (select_scans). Saved to route.json, which the
    later stages and a run job read (apply_route).
    """

    paths, report = context["paths"], context["report"]
    library = context["library"]
    crawl = not context["candidates"] and library is not None and is_crawl_output(library)
    inputs = route_inputs(context) if crawl else None

    if crawl:
        if not route_outputs_exist(context):
            report["stages"]["route"] = {"seconds": 0, "rerun": ["no earlier result"]}
            print("  [route] runs again: no earlier result")
        elif reused(context, "route", paths["route"], inputs):
            route = load(paths["route"])
            if "data_decisions" in route:
                save_data_copy(context, route["data_decisions"], route.get("data_session"))
                with_kept_pages(context, route)
                apply_route(context, route)
                return
            report["stages"]["route"] = {"seconds": 0, "rerun": ["made before a route kept its data decisions"]}
            print("  [route] runs again: made before a route kept its data decisions")

    started = time.time()
    route = crawl_route(context) if crawl else scans_route(context)

    if inputs is not None:
        route["metadata"] = {"built_from": inputs}

    save(paths["route"], route)
    entry = report["stages"].setdefault("route", {})
    entry.update(seconds=round(time.time() - started, 1), status="OK")
    print(f"  [route] ... ok ({entry['seconds']}s)")
    with_kept_pages(context, route)
    apply_route(context, route)


def with_kept_pages(context, route):
    """
    NEW-111: the route keeps the page of every step a live run proved, and of a repair no run has tried yet
    (run_repair.live_proof, pending_repairs: the crawl scan the element came from) - a route made again after the
    crawl changed may place the step elsewhere, and its element must stay in the pool for apply_proven to put it
    back. A scan still in the crawl and not on the route goes after the scan of the last step before it. Saved into
    route.json ("kept_pages"); returns the scans added.
    """

    out = Path(context["out"])
    proof = run_repair.live_proof(out) or {}
    wanted = [(label, known.get("scan_file")) for label, known in (proof.get("steps") or {}).items()]
    wanted += [(label, known.get("scan_file")) for label, known in run_repair.pending_repairs(out, proof).items()]

    def number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def same(path):
        return str(Path(path).resolve()).lower()

    scans = [str(scan) for scan in route.get("scans") or []]
    added = []
    for label, scan in sorted(wanted, key=lambda item: number(item[0]) or 0.0):
        if not scan or any(same(scan) == same(other) for other in scans) or not Path(scan).is_file():
            continue
        at, position = number(label), 0
        for state in route.get("step_states") or []:
            step = number(state.get("step"))
            if state.get("scan") and step is not None and at is not None and step < at:
                place = next((i for i, other in enumerate(scans) if same(other) == same(state["scan"])), None)
                position = max(position, place + 1) if place is not None else position
        scans.insert(position, str(scan))
        added.append(str(scan))
    if added:
        route["scans"] = scans
        route["kept_pages"] = sorted(set(route.get("kept_pages") or []) | set(added))
        save(context["paths"]["route"], route)
        print(f"  [route] {len(added)} page(s) of steps a run proved kept on the route")
    return added


# ------------------------------------------------------------
# Gaps: a model picks among the crawled states that show the step
# ------------------------------------------------------------
#
# A step in no state the route reaches (a gap) is offered to the local
# model, then Claude, with the crawled states that show its element
# (crawl_scans.gap_options: the code check comes first, so a pick is
# always a state showing the step); the route is placed there and goes on
# from it. "None of them" leaves the gap. Off here: a command-line build
# or a test calls no model for it; the platform's Agent settings turn it on.

GAP_ACTIVITY = "gap_pages"
GAP_SCHEMA = {
    "type": "object",
    "properties": {"option": {"type": "integer"}, "why": {"type": "string"}},
    "required": ["option"],
}


def element_checker(context):
    """
    crawl_scans.select_for_test's checker: Find elements' own evidence
    check (locator_agent.evaluate_action_evidence: the right kind of
    element for the step's action, its words, not disabled) of the
    element the route found for a step, on its state's cleaned elements
    (the crawler's cleaned file, else cleaned now) - code only. It runs
    before Plan steps: the values are the steps' own words.
    """

    import locator_agent
    try:
        contexts = locator_agent.build_step_contexts(load(pipeline_test_case(context)), {"test_mapping": []})
    except (OSError, ValueError, KeyError) as error:
        print(f"  [route] the element check is off: the steps' values were not read ({error})")
        return None
    steps = {str(s.get("label") or s.get("step")): s for s in contexts}
    cleaned = {}

    def elements_of(scan):
        if scan not in cleaned:
            crawled = dom_pruner.cleaned_file(scan)
            try:
                if crawled.exists() and built_from(crawled) == dom_pruner.clean_inputs(scan):
                    cleaned[scan] = load(crawled).get("elements") or []
                else:
                    cleaned[scan] = dom_pruner.clean_scan(load(scan), scan)[0]["elements"]
            except (OSError, ValueError):
                cleaned[scan] = None
        return cleaned[scan]

    def check(step, scan, key, example=None):
        step_context, elements = steps.get(str(step["step"])), elements_of(str(scan))
        if step_context is None or elements is None:
            return True, "not checked"
        if example:
            # A data step's element stands for its value (the crawl's example of its kind).
            step_context = {**step_context, "data_example": example}
        element = next((e for e in elements if e.get("key") == key), None)
        if element is None:
            return False, "not kept by the cleaning: not an element a step acts on"
        # The step's own words alone: never the page states or element pool another test's run repair or check
        # set in this process (BUG-84, --overlap).
        with locator_agent.evidence_context():
            return locator_agent.evaluate_action_evidence(step_context, element)

    return check


def gap_chooser(logs, build):
    """crawl_scans.select_for_test's chooser: (option index or None, by, why) from the models."""

    def choose(text, where, before, options, tie=False):
        listed = "\n".join(
            f"{n}. page {o['page']} (state {o['state']}, {o.get('url') or 'no URL'}): shows "
            + "; ".join(f'"{shown}"' for shown in o["shows"]) for n, o in enumerate(options, start=1))
        situation = (
            "Several pages the test can go to from where it is show the element the step names, equally well."
            if tie else "The step is on no page the test's crawl reaches from where the test is. These crawled "
                        "pages show the element the step names.")
        prompt = (
            f"An automated web test's step: {situation} Pick the page the step happens on, as a user going "
            "through these steps would be there; answer 0 when none of them is that page (the same words on an "
            "unrelated page do not count). Answer with its number and why, in one sentence.\n\n"
            f"The steps before: {json.dumps(before)}\nThe test is on: {where}\nThe step: {text}\n\n"
            f"Pages:\n{listed}"
        )
        answer, backend = ask_models(
            prompt, GAP_SCHEMA, GAP_ACTIVITY, "identify pages: the page of a step in no reached state", logs, build,
            lambda answer: (isinstance(answer.get("option"), int) and 0 <= answer["option"] <= len(options),
                            answer), stage="route")
        if answer is None:
            return None, "none", "no model answered"
        return (answer["option"] - 1 if answer["option"] else None), backend, answer.get("why") or ""

    return choose


def route_outputs_exist(context):
    out = context["out"]
    return all(Path(path).exists() for path in (
        context["paths"]["route"], context["paths"]["expanded"], context["data_test_case"], out / REVIEW_FILE,
        out / PAGE_TYPES_FILE))


def login_of_identity(library, identity):
    """The submit button and landing URL of the user type's login (crawl_scans.login_of), from its crawl config."""

    for config in app_configs(library):
        found = login_of(config, identity) if identity else None
        if found:
            return found
    return None


def crawl_route(context):
    """The test's route through a crawl (crawl_scans.select_for_test), its data decisions and the files made from them."""

    test_case, library, out = context["test_case"], context["library"], context["out"]
    data_config = context["data_config"]

    # The user type the test runs as: named by the test or the application, never guessed.
    default = next((c["identity"] for c in app_configs(library) if c.get("identity")), None)
    with ROUTE_LOCK:
        identities = crawl_identities(library)
        try:
            identity, identity_why = test_identity(test_case, identities, default,
                                                   crawled_without_user_type(library))
        except UserTypeQuestion as question:
            context["report"]["stages"].setdefault("route", {}).update(status="FAILED", why=str(question))
            raise StageError(f"which user type this test runs as: {question}") from None
        step_states, edges = [], {}
        chooser = gap_chooser(context["logs"], context["report"].get("build") or "route") if build_settings(context["args"]).gap_pages else None
        scans, route, unmatched, bindings, decisions = select_for_test(
            route_test_case(context), library, data_config, context["corrections"], identity, step_states, edges,
            chooser, element_checker(context), login_of_identity(library, identity),
        )

    closest = add_closest_states(scans, step_states)
    note = f"crawl {library}: {len(scans)} states on the test's route"
    if closest:
        note += f" ({len(closest)} the closest of a step on its page)"
    if unmatched:
        note += f"; WARNING steps in no crawled state: {unmatched}"

    # The pages the keywords go to: the crawl's page types.
    with ROUTE_LOCK:
        save(out / PAGE_TYPES_FILE, page_types(library))
    # The popups the crawl closed on the route's pages, and those
    # discovery runs found covering a step: a generated click closes one
    # that covers its element (the publish engine).
    controls = popup_controls(scans)
    controls += [c for c in captured_popups(library) if c not in controls]
    save(out / POPUPS_FILE, {"controls": controls})

    session = identities.get(identity) if identity else None
    # The generated suite opens in the user type's session.
    data_session = (session or f"<session of {identity}>") if identity else None
    save_data_copy(context, decisions, data_session)

    return {
        "mode": "crawl", "library": str(library),
        "scans": [str(scan) for scan in scans], "scan_selection": note,
        "identity": {"name": identity, "why": identity_why, "session_file": session},
        "crawl_route": route,
        "steps_not_crawled": list(unmatched),
        # The state each step runs in (application index design, section 4).
        "step_states": step_states,
        "crawl_bindings": [{**binding, "scan": str(binding["scan"])} for binding in bindings],
        # The crawl's action between two scans of the route (a click
        # that opened a menu): the locator's evidence of a reveal.
        "crawl_edges": edges,
        **data_summary(decisions),
        # Enrich test cases marks the data by its rules again each build: a reused route puts these back.
        "data_decisions": decisions, "data_session": data_session,
    }


def scans_route(context):
    """Scans not from a crawl: chosen by the steps' page fields (select_scans); data decided by the step text."""

    test_case, data_config = route_test_case(context), context["data_config"]
    decisions = rule_decisions(context)
    scans, note = select_scans(unmarked_test_case(test_case, data_config), context["candidates"], context["library"])

    for name in (PAGE_TYPES_FILE, ROUTE_PAGES_FILE, ROUTE_ELEMENTS_FILE, POPUPS_FILE):
        (context["out"] / name).unlink(missing_ok=True)

    save_data_copy(context, decisions)

    return {"mode": "scans", "library": str(context["library"]) if context["library"] else None,
            "scans": [str(scan) for scan in scans], "scan_selection": note, **data_summary(decisions)}


def save_data_copy(context, decisions, session=None):
    """
    The test case the pipeline reads, data values marked (test_data.py):
    test_case.data.json (the test as written) and test_case.expanded.json
    (with its added checks, numbered 1..N again, each keeping its label:
    what the later stages read); and the review of every decision.
    """

    config = context["data_config"]
    data_copy = apply_to_test_case(context["test_case"], decisions, config)
    from_checks = context["paths"]["checks"].exists()
    expanded = apply_to_test_case(route_test_case(context), decisions, config) if from_checks else data_copy

    if from_checks:
        for number, step in enumerate((s for s in expanded.get("steps") or [] if isinstance(s, dict)), start=1):
            step["step"] = number

    for copy in (data_copy, expanded):
        if session:
            # The generated suite opens signed in from the identity's session.
            copy["session"] = session

    save(context["data_test_case"], data_copy)
    save(context["paths"]["expanded"], expanded)
    save(context["out"] / REVIEW_FILE, data_review(decisions, config, context["test_case_file"]))


def data_summary(decisions):
    return {
        "data": [f"step {d['step']}: {'data' if d['data'] else 'label'} {d['value']!r} - {d['reason']}"
                 for d in decisions],
        "data_counts": [sum(1 for d in decisions if d["data"]), sum(1 for d in decisions if not d["data"])],
    }


ROUTE_REPORT_FIELDS = ("identity", "crawl_route", "steps_not_crawled", "step_states", "crawl_bindings", "crawl_edges")


def apply_route(context, route, quiet=False):
    """
    A route (route.json) into the build: its scans and their pruned
    files, the report's route fields, and what the later stages read of
    it - the page each step runs on (route_pages.json) and the element
    the route tied it to (route_elements.json, the names of keywords the
    model cannot name). A supervisor's fix of the route (a tie or a
    state dropped) is applied again this way.
    """

    report, paths, out = context["report"], context["paths"], context["out"]
    library = Path(route["library"]) if route.get("library") else context["library"]
    scans = [Path(scan) for scan in route.get("scans") or []]
    context["scans"] = scans
    paths["pruned"] = [pruned_file(scan, library, out) for scan in scans]
    report["outputs"]["pruned"] = [str(pruned) for pruned in paths["pruned"]]
    report["scans"] = [str(scan) for scan in scans]
    report["scan_selection"] = route.get("scan_selection")
    report["data"] = route.get("data") or []

    for field in ROUTE_REPORT_FIELDS:
        if field in route:
            report[field] = route[field]

    if route.get("mode") == "crawl":
        # The page each step runs on: the pages stage places a step the locator did not locate on it.
        save(out / ROUTE_PAGES_FILE, {str(s["step"]): s["label"] for s in route.get("step_states") or []
                                      if s.get("label") and s.get("scan")})

    if not quiet:
        data, labels = route.get("data_counts") or [0, 0]
        print(f"  Scans : {len(scans)} - {route.get('scan_selection')}")
        print(f"  Data  : {data} data values, {labels} labels - {out / REVIEW_FILE}")

    if not scans and any(stage in context.get("todo", ()) for stage in ("prune", "merge")):
        report["stages"].setdefault("route", {})["status"] = "FAILED"
        raise StageError("no scans found (no <n>.scan.json, --scans-dir or --scans)")


def saved_route(context):
    """
    A build that starts after the route (a run job, --start-at plan):
    the route the test's last build made - its scans and data decisions
    are what that build's files were made from. Routed now when there
    is none.
    """

    if all(Path(path).exists() for path in (context["paths"]["route"], context["paths"]["expanded"],
                                            context["data_test_case"])):
        print(f"  [route] the last build's route: {context['paths']['route']}")
        apply_route(context, load(context["paths"]["route"]))
    else:
        stage_route(context)


def stage_prune(context):
    """
    One pruned file per scan, shared by every test that uses the scan
    (generated/pages/<Page>/<n>.pruned.json). Pruned again only when
    the scan is new or re-recorded, or dom_pruner.py (or the selectors
    it derives, stable_selectors.py) changed. A crawl's scan is named by
    the crawl page it is a state of now (crawl_page_label: the page
    types and the keywords' pages go by it), stamped again when the page
    is renamed.
    """

    pruner = dom_pruner.pruner_fingerprint()
    scans = context["scans"]
    report = context["report"]

    todo, from_crawl = [], 0

    for scan, pruned in zip(scans, context["paths"]["pruned"]):
        # The scan's recording time (meta.scannedAt) shows which
        # recording the pruned file came from; the content hash also
        # catches a scan replaced without a new recording time.
        label = crawl_page_label(scan)
        inputs = {
            "scan": str(scan),
            "scanned_at": scan_time(scan),
            "scan_sha256": file_hash(scan),
            "pruner_sha256": pruner,
            **({"page": label} if label else {}),
        }

        if built_from(pruned) == inputs:
            continue
        # Cleaned by the crawler (dom_pruner.clean_scans) from this scan by this code: taken as it is.
        crawled = dom_pruner.cleaned_file(scan)
        if crawled.exists() and built_from(crawled) == {"scan_sha256": inputs["scan_sha256"],
                                                        "pruner_sha256": pruner}:
            pruned.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(crawled, pruned)
            if label:
                stamp_page(pruned, label)
            record_built_from(pruned, inputs)
            from_crawl += 1
            continue
        todo.append((scan, pruned, inputs, label))

    reset_log(context, "prune")

    if not todo:
        report["stages"]["prune"] = {"seconds": 0, "status": "OK"}
        print(f"  [prune] ... ok (all {len(scans)} scans already cleaned"
              + (f", {from_crawl} by the crawler)" if from_crawl else ")"))
    else:
        for index, (scan, pruned, inputs, label) in enumerate(todo, start=1):
            pruned.parent.mkdir(parents=True, exist_ok=True)
            run_command(
                context, "prune",
                agent("dom_pruner.py") + [scan, pruned],
                label=f"prune {scan.name}",
                quiet=index < len(todo),
            )
            if label:
                stamp_page(pruned, label)
            record_built_from(pruned, inputs)

    report["stages"]["prune"]["note"] = (
        f"{len(todo)} pruned, {len(scans) - len(todo)} reused ({from_crawl} cleaned by the crawler)"
    )

    # Warnings from the pruned files themselves: a reused file was
    # pruned in an earlier run, so its log is not this test's.
    warnings = []

    for scan, pruned in zip(scans, context["paths"]["pruned"]):
        meta = (load(pruned).get("metadata") or {}).get("scan_meta") or {}

        if meta.get("truncated"):
            warnings.append(
                f"{scan.parent.name}/{scan.name}: the recorder truncated this scan "
                f"({meta.get('found')} found, {meta.get('elements')} kept)"
            )

    report["stages"]["prune"]["warnings"] = warnings


def stage_merge(context):
    """
    Merged again only when the test's pruned scans (or their order)
    changed, or scan_merger.py changed, or qe_common.py (an element's
    identity includes its stable selector: get_dom_selector's ranking).
    """

    paths = context["paths"]
    report = context["report"]
    inputs = {
        "pruned": [str(pruned) for pruned in paths["pruned"]],
        "pruned_sha256": [file_hash(pruned) for pruned in paths["pruned"]],
        "merger_sha256": file_hash(CODE_DIR / "scan_merger.py"),
        "common_sha256": file_hash(CODE_DIR / "qe_common.py"),
    }

    if built_from(paths["merged"]) == inputs:
        report["stages"]["merge"] = {"seconds": 0, "status": "OK", "note": "reused"}
        print("  [merge] ... ok (scans unchanged, merged file reused)")
    else:
        reset_log(context, "merge")
        run_command(
            context, "merge",
            agent("scan_merger.py") + [paths["merged"]] + paths["pruned"],
        )
        record_built_from(paths["merged"], inputs)

    learn_varying(context)
    bind_crawled_elements(context)


def learn_varying(context):
    """
    What differs between two recordings of the test's pages is data, never an exact locator (NEW-247): the pool
    compared with the other recordings of its pages (build_scans.other_recordings: the crawl's other scans and
    states of each page and page type, other crawls', the test's earlier run's capture), the record values learned
    kept in the pool's metadata (dated_values.compared) for every reader of the pool (the model, the publish
    engine). A page no second recording shows keeps round 81's rules (dates, the values the steps read, type or
    were given), said in the build report. Read only on the crawl; each build compares again (a new crawl scan
    counts at once).
    """

    import dated_values
    paths, out, report = context["paths"], Path(context["out"]), context["report"]
    try:
        data = load(paths["merged"])
    except (OSError, ValueError):
        return
    metadata = data.setdefault("metadata", {})
    try:
        types = load(out / PAGE_TYPES_FILE) if (out / PAGE_TYPES_FILE).exists() else {}
    except (OSError, ValueError):
        types = {}
    others, pages, pages_of = other_recordings(metadata.get("sources"), context.get("scans"), context.get("library"),
                                               types if isinstance(types, dict) else {}, out / CAPTURE_DIR)
    entry = dated_values.compared(data, others, pages, pages_of)
    if metadata.get(dated_values.VARYING) != entry:
        metadata[dated_values.VARYING] = entry
        save(paths["merged"], data)
    stage = report["stages"].setdefault("merge", {})
    stage["varying"] = {"recordings": entry["recordings"], "controls": len(entry["values"]),
                        "seen_once": entry["seen_once"]}


def convert_abstract_steps(test_case_file, out, logs, library, build, report):
    """
    Enrich test cases, first: a test case with abstract steps
    (concrete_steps.abstract_steps) is built from a copy with them made
    concrete, <out>/test_case.concrete.json (concrete_steps.build_case:
    Claude's proposals, made once per version of the steps in the file
    the platform's Make concrete page shows; a person's decisions first).
    Returns (the copy's file, its test case), or None when no step is
    abstract. report["conversion"]: what was converted and the abstract
    steps still to decide ("undecided"). The test case file itself is
    never changed. Raises StageError.
    """

    copy, info_file = out / CONCRETE_TEST_CASE, out / CONCRETE_INFO
    case = load(test_case_file)
    flagged = concrete_steps.abstract_steps(case)
    proposals = out / concrete_steps.PROPOSALS_FILE
    made = proposals.exists() and concrete_steps.same_steps(load(proposals), case)
    if not flagged or not (made or concrete_steps.CONVERT_IN_BUILD):
        copy.unlink(missing_ok=True)
        info_file.unlink(missing_ok=True)
        if flagged:
            # Off (concrete_steps.CONVERT_IN_BUILD): no Claude call, the steps built as written.
            report["conversion"] = {"off": True, "abstract": {str(n): why for n, why in flagged.items()}}
            print(f"  [expand] abstract steps {', '.join(map(str, flagged))}: built as written "
                  f"(making them concrete is off in the Agent settings)")
        return None

    log_file = logs / "concrete.log"
    command = agent("concrete_steps.py") + [
        "--test-case", test_case_file, "--scans-dir", library, "--out", out / concrete_steps.PROPOSALS_FILE,
        "--build", copy, "--build-info", info_file,
    ] + (["--again-for-new-pages", "--test", test_name(test_case_file)] if concrete_steps.CONVERT_IN_BUILD else [])
    # On: a step Claude could not make concrete is proposed again when the crawl gained pages
    # (a discovery run's capture of the page it needs, not another test's); off, no Claude call.
    env = {model_usage.LOG_ENV: str(logs / MODEL_USAGE_FILE), model_usage.STAGE_ENV: "expand",
           model_usage.BUILD_ENV: build}
    started = time.time()
    print(f"  [expand] abstract steps {', '.join(map(str, flagged))}: made concrete ...", end="", flush=True)
    info_file.unlink(missing_ok=True)

    code = run_logged(log_file, command, CONCRETE_TIMEOUT, env=env, append=False, runner=run_process, test_case=case)

    seconds = round(time.time() - started, 1)
    if code != 0 or not info_file.exists():
        report["stages"]["expand"] = {"status": RUN_TIMEOUT if code is None else "FAILED", "seconds": seconds,
                                      "log": str(log_file)}
        print(f" FAILED - see {log_file}")
        why = next((line[len("ERROR "):] for line in reversed(log_lines(log_file, r"^ERROR "))), None)
        raise StageError(f"steps {', '.join(map(str, flagged))} are abstract and were not made concrete: "
                         f"{why or f'see {log_file}'}")

    info = load(info_file)
    report["conversion"] = {**info, "file": str(copy), "seconds": seconds}
    auto = [s["step"] for s in info["steps"] if s["how"] == "auto"]
    print(f" ok ({seconds}s): {len(auto)} by Claude's checked proposal"
          + (f", {len(info['undecided'])} to decide" if info["undecided"] else "")
          + ("" if info["made"] else " (the earlier proposals)"))
    return copy, load(copy)


def stage_expand(context):
    """
    Enrich test cases: the test case with its expected results as added
    checks (expected_results.py) - test_case.checks.json, which the route
    places in the test's page states. The test case file itself is only
    read.
    """

    reset_log(context, "expand")
    run_command(
        context, "expand",
        agent("expected_results.py") + [context["test_case_file"], context["paths"]["checks"]],
    )
    context["report"]["stages"]["expand"]["checks"] = log_lines(
        context["logs"] / "expand.log", r"^\s+[+-] "
    )
    # The test data marked by its rules (test_data.py), for Plan steps: Identify pages
    # may still settle a value the rules leave open from the element the step acts on.
    decisions = rule_decisions(context)
    save_data_copy(context, decisions)
    context["report"]["stages"]["expand"]["data_counts"] = data_summary(decisions)["data_counts"]


def rule_decisions(context):
    """The test data decisions of the step text alone (test_data.py); an added check's values are its words."""

    test_case, data_config = route_test_case(context), context["data_config"]
    added = {str(step.get("step")) for step in test_case.get("steps") or []
             if isinstance(step, dict) and step.get("derived_from")}
    return settle_data([d for d in text_decisions(test_case, data_config, context["corrections"])
                        if str(d["step"]) not in added])


# Whether a step may take the flow to an earlier state (the locator's timeline uses it too).
GO_BACK_WORDS, goes_back = locator_agent.GO_BACK_WORDS, locator_agent.goes_back


def bind_crawled_elements(context):
    """
    Scans from a crawl: each step the crawl route matched to an element
    (crawl_scans.py) is bound to it ("element": its merged key) in a copy
    of the expanded test case, test_case.bound.json, which only the
    locate stage reads (the plan names keywords from the steps as
    written). The locator agent uses a bound element when it passes the
    evidence check and the page-state timeline, else searches as usual.
    Each step the route placed gets "route_scan" (the scan of its state:
    the locator's timeline bound), and the copy gets "crawl_edges" -
    {scan: {"from_scan", "key", "type", "added"}}: the crawl's action
    from the scan before (the locator's evidence of a reveal).
    The test case file itself is never changed.
    """

    report = context["report"]
    bindings = report.get("crawl_bindings") or []
    step_states = [s for s in report.get("step_states") or [] if s.get("scan")]
    edges = report.get("crawl_edges") or {}
    paths = context["paths"]
    Path(paths["bound"]).unlink(missing_ok=True)

    if not (bindings or step_states) or not Path(paths["merged"]).exists() or not Path(paths["expanded"]).exists():
        return

    number = {str(scan): n for n, scan in enumerate(context["scans"], start=1)}
    merged = {element["key"]: element for element in load(paths["merged"]).get("elements", [])}
    merged_key = {
        (occurrence.get("scan"), occurrence.get("key")): element["key"]
        for element in merged.values()
        for occurrence in element.get("occurrences") or []
    }
    expanded = load(paths["expanded"])
    bound = []

    for binding in bindings:
        key = merged_key.get((number.get(binding["scan"]), binding["key"]))

        for step in expanded.get("steps", []):
            label = str(step.get("label", step.get("step")))

            if key and label == str(binding["step"]) and not step.get("derived_from") and not step.get("element"):
                step["element"] = key
                bound.append(f"step {label}: {key}")
                # NEW-169: a step bound to a password-type field types a secret: hidden in the plan's prompts too
                secret_values.remember_step_secrets(step, merged.get(key))

    scan_of = {str(s["step"]): number.get(s["scan"]) for s in step_states}

    behind = []
    reached = 0

    for step in expanded.get("steps", []):
        label = str(step.get("label", step.get("step")))
        state = scan_of.get(label)

        if not state:
            continue

        if state < reached and not goes_back(step):
            # The flow does not go back: a state behind the step before it is the route's mistake, so the
            # step gets no state from the route (the locator places it by its own evidence).
            behind.append(f"step {label}: state {state} is behind state {reached}")
            continue

        step["route_scan"] = state
        reached = max(reached, state)

    if behind:
        report["route_order_dropped"] = behind

    crawl_edges = {}

    for to_scan, edge in edges.items():
        to_n, from_n = number.get(to_scan), number.get(edge.get("from"))
        key = merged_key.get((from_n, edge.get("key")))

        if to_n and from_n and key:
            crawl_edges[str(to_n)] = {"from_scan": from_n, "key": key, "type": edge.get("type"),
                                      "added": edge.get("added") or []}

    if crawl_edges:
        expanded["crawl_edges"] = crawl_edges

    save(paths["bound"], expanded)
    report["crawl_bound"] = bound
    print(f"  Bound : {len(bound)} steps to the elements of the crawl route, "
          f"{sum(1 for n in scan_of.values() if n)} placed in its states, "
          f"{len(crawl_edges)} crawl actions between its scans")


def pipeline_test_case(context):
    """
    The test case the model stages read: the expanded copy when the
    expand stage made one.
    """

    expanded = context["paths"]["expanded"]
    data_test_case = context.get("data_test_case")

    if expanded.exists():
        return expanded
    return data_test_case if data_test_case and Path(data_test_case).exists() else context["test_case_file"]


def locate_test_case(context):
    """The test case the locate stage reads: with the crawl route's bound elements when there are some."""

    bound = context["paths"]["bound"]

    return bound if bound.exists() else pipeline_test_case(context)
