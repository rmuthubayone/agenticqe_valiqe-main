"""
Run repair: why a test failed, as one of six categories, and the repair
a failed run's step gets on the page where it failed - instead of the
test being built again from Identify pages.

Categories (CATEGORIES):

    1 locator   the step's page or element was not found, or the wrong one
                was found (a hidden copy, another state's)
    2 step      the step cannot be read, is unclear or is missing
    3 data      the test data is missing or wrong
    4 app       the application answered something else than the test
                expects: a defect to report, never repaired
    5 code      the code written for the step: a keyword, variable or
                import missing, an element that shows only sometimes
    6 other     anything else: the network, timing, the browser

classify(report) decides by code, from a build's report (a failed build:
its stage and the step it stopped at; a failed run: the run's message).
A discovery round (orchestrator.discovery_round) decides by the same
rules first, then by the local model, then Claude, from the run's message.

Repairs (discovery rounds, a live run with the page captured where the
step failed - run_capture.py):

    1  reselect: a selector that found several elements (strict mode) -
       the step keeps its element and takes the selectors the captured
       page gives it, one of them finding it alone there.
    1  relocate: the step's element looked for again on the captured page.
       The capture (saved into the crawl, crawl_scans.save_captured) is
       cleaned (dom_pruner) and merged after the build's own cleaned scans
       (scan_merger: the earlier elements keep their keys); its elements
       pass Find elements' evidence check, are ranked by the step's words,
       and the closest is taken by code, else the locator's model picks
       (the local model, then Claude when the locator escalates). The step
       plan takes it and the build goes on from Assign pages - no new
       route, keyword map or locate. The same element the run failed on,
       or none, is no repair.
    5  optional: a step closing a popup ("Close the popup", 'Click on
       "Close" in the ... popup', a click on a control the crawl closed
       popups with - popup_controls.json) whose control the captured page
       does not show: the step runs only when it shows (a
       failure is a warning, robot_generator's soft call), kept in
       <out>/run_repairs.json and applied again by later builds while the
       step's text is the same (apply_optional).

Heal (run_heal.py, during the run): repair 1 made while the test runs -
find_again on the live page, nothing saved; the orchestrator writes it
back after the run (relocate with choose: the element the run acted on),
"repair": "heal" with "status" applied / review / approved.

Every repair is listed in <out>/run_repairs.json with its round and why.
Categories 2 and 3 wait for a person, 4 is reported as a defect, 6 is
run again once (orchestrator.discovery_round).

Usage (the orchestrator calls it; for a person, a build's category):
    python agent\\src\\run_repair.py <generated\\<test>\\run_report.json>
"""

import json
import re
import sys
import time
from pathlib import Path

import dom_pruner
import locator_agent
import model_backend
import scan_merger
import step_reuse
from dated_values import date_free
from qe_common import POPUPS_FILE, get_dom_selector, normalize_text
from run_results import run_entry


# ============================================================
# Configuration
# ============================================================

CATEGORIES = {
    1: "locator or page",
    2: "step unclear or missing",
    3: "test data",
    4: "application bug",
    5: "code",
    6: "other",
}
LOCATOR, STEP, DATA, APP, CODE, OTHER = range(1, 7)

REPAIRS_FILE = "run_repairs.json"   # <out>/: the repairs made, by round
REPAIR_DIR = "repair"               # <out>/captures/repair/: the merged pool a repair located in
MAX_CANDIDATES = locator_agent.FINAL_POOL_SIZE

# Playwright's own words for an action on a control that is disabled or takes no typing.
NOT_ENABLED = r"element is not (?:enabled|editable)"

# Why a run's step failed, by the run's message - the first that matches.
# The orchestrator's discovery kinds; each kind is one category (KIND_CATEGORY).
FAILURE_KINDS = (
    # A step built without an element whose diagnosis is the test case's (locator_agent.FIX_TEST_CASE;
    # robot_generator: "NO_MATCH - ... (fix in test case: ...)"): a person's answer, not a capture.
    ("step", re.compile(r"NO_MATCH\b[^(]*\(fix in test case", re.I)),
    # The test's code: Robot found no such keyword, variable or file.
    ("code", re.compile(r"No keyword with name|Variable '[$@&%]\{[^}]*\}' not found|Resolving variable|"
                        r"Importing (?:library|resource|variables)|Resource file .* does not exist|"
                        r"expected \d+(?: to \d+)? arguments?, got|Invalid argument specification|"
                        r"Non-existing (?:variable|setting)|"
                        # the same in a Playwright test: a file or a method the test calls is not there
                        r"Cannot find module|is not a function|ReferenceError|SyntaxError|Unexpected token|"
                        r"Error: Transform failed|is not in Apps/[^ ]*.locators.json", re.I)),
    # The application did not answer: down for a moment (refused, reset, a gateway's error page) - run it again
    # (NEW-124: Rerun; a discovery round runs it again once).
    ("flaky", re.compile(r"net::ERR_(?:CONNECTION_(?:REFUSED|RESET|CLOSED|ABORTED)|EMPTY_RESPONSE|NETWORK_CHANGED)|"
                         r"ECONNREFUSED|ECONNRESET|socket hang up|\b50[234] (?:Bad Gateway|Service Unavailable|"
                         r"Gateway Time-?out)", re.I)),
    # The control is on the page, found by its own name, but disabled or not editable (Playwright's action log:
    # "element is not enabled", or the click's "locator resolved to <button disabled ...>", which a clipped message
    # keeps): the page is not in the state the step expects - the data the test starts from (DISABLED_WHY). The
    # element it resolved to must carry a disabled or aria-disabled="true" attribute of its own (disabled_element,
    # NEW-136): a class word "disabled" is styling, not the control's state.
    ("state", re.compile(NOT_ENABLED + r"|locator\.(?:click|dblclick|tap|fill|type|"
                         r"press(?:Sequentially)?|check|uncheck|setChecked|selectOption|setInputFiles)\b[\s\S]*?"
                         r"(?P<resolved>resolved to <)", re.I)),
    # Its page or element was not where the build expected it: capture it.
    ("gap", re.compile(r"waiting for (?:locator|selector)|No element located|No locator for the data value|"
                       r"not visible|intercepts pointer events|strict mode violation|resolved to \d+ elements|"
                       r"not attached|outside of the viewport|element not found|could not be found", re.I)),
    # The page answered, with something else than the test expects: the application's or the data's.
    ("app", re.compile(r"should (?:be|contain|start|end|match|not)|!=|does not (?:contain|match)|is not equal|"
                       r"expected .{0,80} but", re.I)),
)
KIND_CATEGORY = {"gap": LOCATOR, "unbuilt": LOCATOR, "step": STEP, "app": APP, "data": DATA, "state": DATA,
                 "code": CODE, "flaky": OTHER, "unknown": OTHER}
# What a "state" failure is (NEW-118): never the test case.
DISABLED_WHY = ("the control is there but disabled - the page is not in the state the step expects (e.g. the change "
                "was already made by an earlier round or run); check the data the test starts from")

# A failed build's stage: what kind of failure stopping there is.
STAGE_CATEGORY = {"route": LOCATOR, "prune": LOCATOR, "merge": LOCATOR, "locate": LOCATOR,
                  "plan": CODE, "pages": CODE, "generate": CODE, "publish": CODE, "run": CODE}
FIX_IN_CATEGORY = {"test data": DATA, "test case": STEP}
RUN_TIMEOUT = "TIMEOUT"
BUILD_STOPPED = "would not run"     # orchestrator.stage_run: the published test or its pages fail robot_check


# ============================================================
# Categories
# ============================================================

def category(number, reason, by="code"):
    """{"category", "name", "reason", "by"}."""

    return {"category": number, "name": CATEGORIES[number], "reason": reason, "by": by}


# An element Playwright resolved a locator to, as its call log shows it ("resolved to <button disabled ...>"), and
# the attributes of its opening tag: a quoted value is read whole, so a class's words are never attribute names; a
# clipped message may end inside the tag.
RESOLVED_TAG = re.compile(r"resolved to <([a-z][\w:-]*)([^<>]*)(>?)", re.I)
TAG_ATTRIBUTE = re.compile(r"""([^\s=/>"']+)(?:\s*=\s*("[^"]*"?|'[^']*'?|[^\s>]*))?""")


def disabled_element(text):
    """
    The first element of a call log ("resolved to <tag ...>") disabled by an attribute of its own - a disabled
    attribute (any value: it is a boolean attribute) or aria-disabled="true" - as "resolved to <tag ...>"; None when
    none is. NEW-136: a "disabled" word in its class or in another attribute's value never counts.
    """

    for found in RESOLVED_TAG.finditer(text or ""):
        values = {name.lower(): value.strip("\"'").strip().lower()
                  for name, value in TAG_ATTRIBUTE.findall(found.group(2))}
        if "disabled" in values or values.get("aria-disabled") == "true":
            return found.group(0)
    return None


def message_kind(message):
    """(kind, the words that decided it) of a run's failure message by FAILURE_KINDS, else (None, None)."""

    for kind, pattern in FAILURE_KINDS:
        found = pattern.search(message or "")
        if found and found.groupdict().get("resolved"):
            # the element the action resolved to must itself be disabled; else a later kind decides
            enabled = re.search(NOT_ENABLED, message, re.I)
            words = disabled_element(message[found.start("resolved"):]) or (enabled and enabled.group(0))
            if words:
                return kind, words
            continue
        if found:
            return kind, found.groupdict().get("words") or found.group(0)     # "words": the part that tells
    return None, None


# Steps that put a value into a field: typed or chosen.
FILLING_ACTIONS = set(locator_agent.TYPING_ACTIONS) | {"SELECT"}
# The page the run stopped on, as the run captured it (<out>/<orchestrator.CAPTURE_DIR>/run/scan.json).
LIVE_SCAN = Path("captures") / "run" / "scan.json"


def refused_field(element):
    """Whether the page marks a field's value as refused: its own aria-invalid attribute, set and not "false"."""

    value = str(((element or {}).get("attributes") or {}).get("aria-invalid") or "").strip().lower()
    return value not in ("", "false")


def same_field(planned, live):
    """Whether a live element is the field a step was built on: the same id or name attribute, else the same path."""

    planned_attributes, live_attributes = planned.get("attributes") or {}, live.get("attributes") or {}
    if any(planned_attributes.get(name) and planned_attributes.get(name) == live_attributes.get(name)
           for name in ("id", "name")):
        return True
    return bool(planned.get("css_path")) and planned.get("css_path") == live.get("css_path")


def refused_before(step_plan, scan, label):
    """
    NEW-136: the latest step before `label` in the run that filled a field the page it stopped on marks as refused
    (refused_field) - the likely reason a later control is disabled - as {"label", "field"}; None when the page marks
    no field so, or no earlier step filled the one it marks. step_plan: the build's step_plan.json; scan: the run's
    capture of the page it stopped on (LIVE_SCAN).
    """

    marked = [element for element in dom_pruner.normalize_elements(dom_pruner.extract_elements(scan or {}))
              if refused_field(element)]
    found = None
    for entry in ((step_plan or {}).get("steps") or []) if marked else []:
        if label_of(entry) == str(label):
            break
        element = entry.get("element") or {}
        if entry.get("action_type") in FILLING_ACTIONS and any(same_field(element, live) for live in marked):
            found = entry
    return {"label": label_of(found), "field": locator_agent.element_label(found["element"])} if found else None


def disabled_why(out, label):
    """What a disabled control in a run means: DISABLED_WHY, or the earlier step whose value the page refused."""

    refused = refused_in_run(out, label)
    if not refused:
        return DISABLED_WHY
    return (f"the control is there but disabled - the page marks the field step {refused['label']} filled "
            f"('{refused['field']}') as refused: that value is the likely cause")


def refused_in_run(out, label):
    """refused_before for a build folder: its step plan and the run's capture; None when either is not there."""

    try:
        return refused_before(load(Path(out) / "step_plan.json"), load(Path(out) / LIVE_SCAN), label)
    except (OSError, ValueError):
        return None


def of_kind(kind, why, by="code"):
    """The category of a discovery round's kind ("gap", "app" ...)."""

    return category(KIND_CATEGORY.get(kind, OTHER), why, by)


def classify(report):
    """
    The category of a build's or run's failure, by code; None when it
    did not fail. A failed build: its blocking step's fix_in (the test
    data, the test case), else the stage it stopped in. A failed run: its
    message (FAILURE_KINDS); a message no rule knows is "other".
    """

    robot = run_entry(report)

    if report.get("error"):
        failure = report.get("failure") or {}
        steps = failure.get("steps") or []
        first = failure.get("first_step")
        blocking = next((s for s in steps if s.get("blocking") and str(s.get("step")).split(".")[0] == str(first)),
                        next((s for s in steps if s.get("blocking")), None))
        if blocking and blocking.get("needs_data") and blocking.get("fix_in") == "test data":
            return category(DATA, f"step {blocking['step']}: {blocking.get('cause')}")
        if blocking and FIX_IN_CATEGORY.get(blocking.get("fix_in")):
            return category(FIX_IN_CATEGORY[blocking["fix_in"]], f"step {blocking['step']}: {blocking.get('cause')}")
        stage = failure.get("stage")
        if BUILD_STOPPED in str(report["error"]):
            return category(CODE, report["error"])
        if stage in STAGE_CATEGORY:
            return category(STAGE_CATEGORY[stage], f"{stage}: {report['error']}")
        return category(OTHER, report["error"])

    if robot.get("result") == RUN_TIMEOUT:
        return category(OTHER, "the run timed out")
    if robot.get("result") != "FAIL":
        return None

    message = (robot.get("failure") or {}).get("message") or ""
    kind, words = message_kind(message)
    if kind is None:
        return category(OTHER, "no rule knows the run's message")
    if kind == "state":
        return of_kind(kind, f"{DISABLED_WHY} (the run's message: {words})")
    return of_kind(kind, f"the run's message: {words}")


# ============================================================
# Repairs
# ============================================================

def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def plan_entry(step_plan, label):
    return next((s for s in step_plan.get("steps") or [] if str(s.get("label", s.get("step"))) == str(label)), None)


def pruned_capture(scan):
    """The captured scan cleaned next to it (<n>.pruned.json), as the crawler cleans its scans; None when it cannot be."""

    _, _, failed = dom_pruner.clean_scans(Path(scan).parent)
    target = dom_pruner.cleaned_file(scan)
    return target if target.exists() and not failed else None


def merged_with(merged_file, pruned):
    """The build's merged pool made again from its own cleaned scans with `pruned` last; None without them."""

    sources = [s.get("source") for s in (load(merged_file).get("metadata") or {}).get("sources") or []]
    if not sources or not all(source and Path(source).exists() for source in sources):
        return None
    files = [Path(source) for source in sources]
    if Path(pruned).resolve() not in [f.resolve() for f in files]:      # a repair before it merged it already
        files.append(Path(pruned))
    return scan_merger.merge_files(files)


def filled_forms(step_plan, entry):
    """The forms the steps before `entry` typed into (the evidence check reads them)."""

    forms = set()
    for before in step_plan.get("steps") or []:
        if before is entry:
            break
        if before.get("action_type") in locator_agent.TYPING_ACTIONS and before.get("element"):
            forms.update(locator_agent.form_keys(before["element"]))
    return forms


def same_element(entry, element):
    """Whether `element` is the one the step already acts on (the merger's identity: content, selector, place)."""

    current = entry.get("element")
    return bool(current) and scan_merger.element_identity(current) == scan_merger.element_identity(element)


def model_pick(entry, ranked, clients):
    """The locator's model picks among `ranked` (each client in turn); (element, by, reason)."""

    validate = lambda element: locator_agent.evaluate_action_evidence(entry, element)   # noqa: E731
    for client in clients:
        try:
            element, reason, _ = locator_agent.decide_step(client, entry, ranked, None, validate=validate)
        except Exception as error:        # the next client, else none
            print(f"  [repair] {client.backend} gave no answer: {str(error)[:120]}")
            continue
        if element is not None:
            return element, client.backend, reason
    return None, None, "no model picked an element"


def locator_clients():
    """The locator's model, then Claude when the locator escalates (model_config.json)."""

    locator = model_backend.activity("locator")
    clients = [locator_agent.QwenClient(locator["use"])]
    if locator.get("escalate_to"):
        clients.append(locator_agent.QwenClient(model_backend.CLAUDE))
    return clients


def relocate(out, label, captured_scan, clients=None, choose=None, code_only=False):
    """
    The failing step's element found again on the captured page (see the
    module's docstring, repair 1): {"element", "key", "by", "why"} with the
    step plan and merged pool saved, else {"element": None, "why"}.
    choose: the selector a run's heal acted on (run_heal.py) - that element
    is taken, no model asked again.
    """

    found = find_again(out, label, captured_scan, clients, choose, code_only)
    if found["element"] is None:
        return {"element": None, "why": found["why"]}
    element, by, why, entry = found["element"], found["by"], found["why"], found["entry"]
    entry.update({"status": "MATCH", "selected_key": element["key"], "element": element, "scan": found["scan"],
                  "reason": f"found again where the run failed ({by}): {why}"})
    entry.pop("pre_actions", None)       # the earlier element's
    entry.pop("bound", None)
    entry.setdefault("warnings", []).append(f"run repair: {element['key']} on the page captured where it failed")
    out = Path(out)
    save(out / "merged_elements.json", found["merged"])
    save(out / "step_plan.json", found["step_plan"])
    return {"element": element, "key": element["key"], "by": by, "why": why}


def find_again(out, label, captured_scan, clients=None, choose=None, code_only=False):
    """
    relocate's choice without saving anything: {"element", "by", "why",
    "entry", "step_plan", "merged", "scan"}, else {"element": None, "why"}.
    A run healing a step (run_heal.py) asks this while the test runs.
    """

    out = Path(out)
    plan_file, merged_file = out / "step_plan.json", out / "merged_elements.json"
    if not plan_file.exists() or not merged_file.exists():
        return {"element": None, "why": "the build's step plan or element pool is missing"}
    step_plan = load(plan_file)
    entry = plan_entry(step_plan, label)
    if entry is None:
        return {"element": None, "why": f"step {label} is not in the step plan"}
    if entry.get("status") == "UNSUPPORTED":
        # Not automated by the build (a negated value check, a state check): an element found again would turn it
        # into a positive check (BUG-02).
        return {"element": None, "why": f"step {label} is not automated ({entry.get('reason') or 'unsupported'})"}

    pruned =pruned_capture(captured_scan)
    if pruned is None:
        return {"element": None, "why": "the captured page could not be cleaned"}
    merged = merged_with(merged_file, pruned)
    if merged is None:
        return {"element": None, "why": "the build's cleaned scans are missing"}
    elements = merged["elements"]
    capture_scan = merged["metadata"]["sources"][-1]["scan"]

    # The element checks' state is this test's while it is chosen, never another test's (BUG-84).
    with locator_agent.evidence_context(merged["metadata"]["sources"], elements, filled_forms(step_plan, entry)):
        on_page = [e for e in elements if capture_scan in (e.get("scans") or [])]
        ranked = locator_agent.rank_pool(entry, locator_agent.prefilter_pool(entry, on_page))
        ranked = [e for e in ranked if not same_element(entry, e)][:MAX_CANDIDATES]
        if not ranked:
            return {"element": None,
                    "why": "no other element of the captured page passes the step's evidence check"}

        element, by, why = None, "code", ""
        chosen = [e for e in ranked if choose and date_free(get_dom_selector(e)) == date_free(choose)]
        if chosen:
            element, why = chosen[0], "the element the run healed the step with"
        elif len(ranked) == 1:
            element, why = ranked[0], "the only element of the captured page passing the evidence check"
        else:
            element = locator_agent.closest_by_code(entry, ranked, None)
            why = "the closest wording on the captured page"
        if element is None and code_only:
            return {"element": None, "why": "code alone does not decide between the candidates"}
        if element is None:
            owned = clients is None
            clients = locator_clients() if owned else clients
            try:
                element, by, why = model_pick(entry, ranked, clients)
            finally:
                if owned:
                    for client in clients:
                        client.close()
    if element is None:
        return {"element": None, "why": why}
    return {"element": element, "by": by, "why": why, "entry": entry, "step_plan": step_plan, "merged": merged,
            "scan": capture_scan}


# A run's message saying the step's selector found more than one element: the element is right, its selector is not.
AMBIGUOUS = re.compile(r"strict mode violation|resolved to \d+ elements", re.I)


def look(element):
    """What an element shows and is: (tag, role, name, test id) - the same on any page that shows it."""

    attributes = element.get("attributes") or {}
    name = normalize_text(element.get("accessible_name") or element.get("text") or "")
    test_id = next((attributes[a] for a in ("data-testid", "data-test", "data-qa") if attributes.get(a)), "")
    return (element.get("tag") or "", element.get("role") or "", name, test_id)


def place(element):
    section = element.get("section") or {}
    return (section.get("role") or "", normalize_text(section.get("label") or ""))


def reselect(out, label, captured_scan):
    """
    Repair 1 for a selector that found several elements where the run failed (AMBIGUOUS): the step keeps its
    element and takes the selectors the captured page gives it - each marked unique or not on that page, so the
    build locates it by one that finds it alone. The element on the captured page is the one that looks the same
    and is in the same place (section); several or none: nothing is changed ({"element": None, "why"}).
    """

    out = Path(out)
    plan_file = out / "step_plan.json"
    if not plan_file.exists():
        return {"element": None, "why": "the build's step plan is missing"}
    step_plan = load(plan_file)
    entry = plan_entry(step_plan, label)
    current = (entry or {}).get("element")
    if not current:
        return {"element": None, "why": f"step {label} has no element to keep"}
    pruned = pruned_capture(captured_scan)
    if pruned is None:
        return {"element": None, "why": "the captured page could not be cleaned"}
    alike = [e for e in load(pruned).get("elements") or [] if look(e) == look(current)]
    own = alike if len(alike) == 1 else [e for e in alike if place(e) == place(current)]
    if len(own) != 1:
        return {"element": None, "why": f"the captured page shows {len(alike)} element(s) like step {label}'s"
                                        + (f", {len(own)} of them in its place" if len(alike) > 1 else "")}
    found = own[0]
    unique = [s for s in found.get("selectors") or [] if s.get("unique")]
    if not unique:
        return {"element": None, "why": f"no selector finds step {label}'s element alone on the captured page"}
    element = {**current, "selectors": found["selectors"]}
    for field in ("css_path", "xpath", "get_by_role", "get_by"):
        if field in found:
            element[field] = found[field]
    entry.update(element=element, status="MATCH",
                 reason=f"kept; its selectors taken from the page where several elements matched: {unique[0]['selector']}")
    entry.setdefault("warnings", []).append(f"run repair: {current.get('key')} kept, selectors from the captured page")
    save(plan_file, step_plan)
    return {"element": element, "key": current.get("key"), "by": "code",
            "why": f"the same element, found alone by {unique[0]['selector']} on the captured page"}


def page_lacks_step(out, label, captured_scan):
    """
    True when the step's words are on no element of the captured page and of none of the build's scans: the
    page does not show what the step names (the application changed, or the test case is out of date) - no
    rebuild or model can find it. False when anything shows it, or when the step has no words to look for.
    """

    out = Path(out)
    plan_file, merged_file = out / "step_plan.json", out / "merged_elements.json"
    if not plan_file.exists() or not merged_file.exists():
        return False
    entry = plan_entry(load(plan_file), label)
    pruned = pruned_capture(captured_scan)
    merged = merged_with(merged_file, pruned) if entry is not None and pruned is not None else None
    if merged is None:
        return False
    wanted = locator_agent.step_words(entry)
    if not wanted or not locator_agent.gate_target_tokens(entry):
        return False
    elements = merged["elements"]
    if any(locator_agent.target_coverage(entry, e) >= 1 for e in elements):
        return False
    shown = set().union(*(locator_agent.element_text_tokens(e) | locator_agent.element_evidence_tokens(e)
                          | set(locator_agent.tokenize_text(" ".join(locator_agent.identity_names(e))))
                          for e in elements)) if elements else set()
    return not wanted <= shown


# An alert (ARIA role "alert") marked as an error by its class or attributes: the application refused what the
# steps before did ("Sign-in failed ..."). An alert that only informs ("Saved") is not one.
ERROR_MARK = re.compile(r"error|danger|fail|invalid", re.I)
STEP_VALUE = re.compile(r"\|\|(.+?)\|\||\"([^\"]+)\"")


def page_error(captured_scan, step_text=""):
    """
    The text of an error the captured page shows (an alert marked as an error), unless it is what the failing step
    itself expects ("Verify \"The identity verification has expired.\" is shown"); None when it shows none.
    """

    pruned = pruned_capture(captured_scan)
    if pruned is None:
        return None
    expected = [normalize_text(a or b) for a, b in STEP_VALUE.findall(str(step_text or ""))]
    for element in load(pruned).get("elements") or []:
        attributes = element.get("attributes") or {}
        if isinstance(attributes, str):
            try:
                attributes = json.loads(attributes)
            except ValueError:
                attributes = {}
        role = str(element.get("role") or attributes.get("role") or "").lower()
        if role != "alert" or not ERROR_MARK.search(" ".join(str(v) for v in attributes.values())):
            continue
        text = " ".join(str(element.get("text") or "").split())
        if text and not any(value and value in normalize_text(text) for value in expected):
            return text[:200]
    return None


def relocate_following(out, label, captured_scan):
    """
    The steps after the failed one that have no element, looked for on the same captured page - by code only,
    in order. Stops at the first one not found, and after a click (it may change the page; the failed step's
    own click counts). Returns [{"label", "key", "by", "why"}] of the steps found.
    """

    found_steps = []
    steps = load(Path(out) / "step_plan.json").get("steps") or []
    index = next((i for i, s in enumerate(steps) if str(s.get("label", s.get("step"))) == str(label)), None)
    if index is None or steps[index].get("action_type") == "CLICK":
        return found_steps
    for step in steps[index + 1:]:
        following = str(step.get("label", step.get("step")))
        if step.get("status") == "NO_MATCH" and not step.get("element") and not step.get("derived_from"):
            found = relocate(out, following, captured_scan, code_only=True)
            if found["element"] is None:
                break
            found_steps.append({"label": following, "key": found["key"], "by": found["by"], "why": found["why"]})
        if step.get("action_type") == "CLICK":
            break
    return found_steps


def popup_controls(out):
    """The controls the crawl closed popups with (<out>/popup_controls.json: "accept all cookies"), lower case."""

    try:
        return {str(c).strip().lower() for c in load(Path(out) / POPUPS_FILE).get("controls") or []}
    except (OSError, ValueError):
        return set()


def closes_something(entry, controls=()):
    """
    Whether a step closes a popup: a close step ("Close the popup"), a
    click on a close control of one ('Click on "Close" in the ... popup':
    a close word with a popup word, or its element in a dialog), or a click
    on a control the crawl closed popups with (`controls`).
    """

    if locator_agent.is_close_step(entry):
        return True
    if entry.get("action_type") != "CLICK":
        return False
    element = entry.get("element") or {}
    name = " ".join(str(element.get("accessible_name") or element.get("text") or "").lower().split())
    if name and name in controls:
        return True
    words = set(locator_agent.tokenize_text(entry.get("description")))
    if not words & locator_agent.CLOSE_CONTROLS["controls"]:
        return False
    return bool(words & locator_agent.POPUP_WORDS) or bool(entry.get("element") and
                                                          locator_agent.in_dialog(entry["element"]))


def make_optional(out, label, text, why):
    """A step closing something the captured page does not show: run only when shown (repair 5)."""

    plan_file = Path(out) / "step_plan.json"
    if not plan_file.exists():
        return False
    step_plan = load(plan_file)
    entry = plan_entry(step_plan, label)
    if entry is None or not closes_something(entry, popup_controls(out)):
        return False
    entry["optional"] = why
    save(plan_file, step_plan)
    record(out, {"repair": "optional", "label": str(label), "text": text, "why": why})
    return True


def apply_optional(out):
    """The steps a run made optional, marked again in the step plan while their text is the same; how many."""

    out = Path(out)
    plan_file = out / "step_plan.json"
    if not plan_file.exists():
        return 0
    optional = {(r["label"], r["text"]): r["why"] for r in repairs(out) if r.get("repair") == "optional"}
    step_plan = load(plan_file)
    marked = 0
    for entry in step_plan.get("steps") or []:
        why = optional.get((str(entry.get("label", entry.get("step"))), entry.get("description")))
        if why and not entry.get("optional"):
            entry["optional"] = why
            marked += 1
    if marked:
        save(plan_file, step_plan)
    return marked


# ------------------------------------------------------------
# Proof (NEW-111): a step that passed in a live run keeps its element and keyword
# ------------------------------------------------------------
#
# Every step that passed in a live run - also in a run that failed later - is proven: its element (the merger's
# identity), its keyword (the plan's capability) and the crawl scan its element came from, by the step's label and
# text, merged with the earlier proof. A rebuild works out only the steps that failed, never ran or are new: the
# others get their element back (apply_proven), their plan (stages_plan.keep_plan) and their page on the route
# (stages_identify.with_kept_pages). A step's proof ends when its text changes, its element is gone from the
# build's pool (a new crawl of its page lost it), a later run fails on it, or a correction after it points
# elsewhere (stages_plan.corrected_after). A repaired step no run has tried yet keeps its repair (the element's
# identity, kept in run_repairs.json) until a run fails on it (pending_repairs).

PROVEN_FILE = "proven_elements.json"    # <out>/: per step, the element, keyword and scan a live run proved
PROVEN_SEARCH_FILE = "proven_search.json"   # <out>/: proven_for_search, for Find elements (locator_agent)
PROOF_RUN = "live"                      # the proof file's "run": a dry run checks the syntax and proves nothing
# The repairs that put another element on a step, with the statuses that count (None: any; a heal once written back).
CORRECTING_REPAIRS = {"relocate": None, "reselect": None, "heal": ("applied", "approved")}


identity_of = step_reuse.identity_of     # the merger's identity of an element as text (it survives a JSON file)


def label_of(entry):
    return str(entry.get("label", entry.get("step")))


def live_proof(out):
    """The proof file a live run wrote (record_proven, its "run" and "at"), else None: a file without that stamp
    (an older build's, maybe a dry run's) is not used."""

    try:
        proof = load(Path(out) / PROVEN_FILE)
    except (OSError, ValueError):
        return None
    return proof if isinstance(proof, dict) and proof.get("run") == PROOF_RUN and proof.get("at") else None


def scan_file(out, number):
    """The crawl scan the build's scan `number` was made from: route.json "scans", then the pool's later sources
    (a page a repair captured, merged after the route's); None when not known."""

    def read(name):
        try:
            return load(Path(out) / name)
        except (OSError, ValueError):
            return {}

    if not isinstance(number, int):
        return None
    scans = read("route.json").get("scans") or []
    if 1 <= number <= len(scans):
        return str(scans[number - 1])
    sources = (read("merged_elements.json").get("metadata") or {}).get("sources") or []
    source = next((s.get("source") for s in sources if isinstance(s, dict) and s.get("scan") == number), None)
    if not source:
        return None
    scan = Path(re.sub(r"\.pruned\.json$", ".scan.json", str(source), flags=re.I))
    return str(scan) if scan.exists() else None


def step_keywords(out):
    """{step number: the plan's keyword (capability) of the step}."""

    try:
        mapping = load(Path(out) / "capability_plan.json").get("test_mapping") or []
    except (OSError, ValueError):
        return {}
    return {item.get("source_step"): item.get("capability") for item in mapping if isinstance(item, dict)}


def record_proven(out, passed=None, failed=()):
    """
    After a live run: each step that passed proven (see above), merged with the earlier proof. passed: the labels
    that passed (None: every step - a run that passed whole without step results); failed: the labels the run
    failed on, whose proof ends ("failed": when, which tells pending_repairs a repair was tried). A step proven
    earlier keeps its proof while its text is the same. Returns how many steps are proven.
    """

    out = Path(out)
    plan_file = out / "step_plan.json"
    if not plan_file.exists():
        return 0
    at = time.strftime("%Y-%m-%dT%H:%M:%S")
    entries = [entry for entry in load(plan_file).get("steps") or [] if not entry.get("derived_from")]
    texts = {label_of(entry): entry.get("description") for entry in entries}
    failed = {str(label) for label in failed}
    earlier = live_proof(out) or {}
    proven = {label: known for label, known in (earlier.get("steps") or {}).items()
              if label in texts and texts[label] == known.get("text") and label not in failed}
    keywords = step_keywords(out)
    for entry in entries:
        label = label_of(entry)
        if label in failed or (passed is not None and label not in passed):
            continue
        known = {"text": entry.get("description"), "keyword": keywords.get(entry.get("step")), "at": at,
                 "step": entry.get("step")}
        element = entry.get("element")
        if entry.get("status") == "MATCH" and element:
            known.update(key=element.get("key"), identity=identity_of(element),
                         scan_file=scan_file(out, entry.get("scan")))
        elif not known["keyword"]:
            continue
        proven[label] = known
    tried = {**(earlier.get("failed") or {}), **{label: at for label in failed}}
    save(out / PROVEN_FILE, {"steps": proven, "failed": tried, "run": PROOF_RUN, "at": at})
    return len(proven)


def correcting(repair):
    """Whether a repair put another element on its step (CORRECTING_REPAIRS)."""

    statuses = CORRECTING_REPAIRS.get(repair.get("repair"), False)
    return statuses is None or (bool(statuses) and repair.get("status") in statuses)


def pending_repairs(out, proof=None):
    """{label: {"text", "identity", "scan_file"}} of the repaired steps no run has tried since: each step's last
    repair that put an element on it (with that element's identity), made after the step's last failure in a run
    and after its proof."""

    proof = proof or {}
    failed, steps = proof.get("failed") or {}, proof.get("steps") or {}
    last = {}
    for repair in repairs(out):
        if correcting(repair) and repair.get("identity"):
            last[str(repair.get("label"))] = repair
    return {label: {"text": repair.get("text"), "identity": repair["identity"], "scan_file": repair.get("scan_file")}
            for label, repair in last.items()
            if str(repair.get("at") or "") > max(str(failed.get(label) or ""),
                                                 str((steps.get(label) or {}).get("at") or ""))}


def proven_for_search(out):
    """{label: {"identity", "text"}} of the proven steps Find elements gives their element back before any search
    (step_reuse.take_proven, NEW-133): a live run's proof with an element, less the steps a repair not yet run
    holds (pending_repairs: their repair's element wins, apply_proven)."""

    proof = live_proof(out) or {}
    pending = pending_repairs(out, proof)
    return {label: {"identity": known["identity"], "text": known.get("text")}
            for label, known in (proof.get("steps") or {}).items() if known.get("identity") and label not in pending}


def apply_proven(out):
    """
    A rebuild keeps what runs proved: a step whose label and text are the same as then, whose element a later
    stage (the locator, the supervisor) changed, gets the proven element back when the build's pool has it; a
    repaired step no run has tried since gets its repair's element back (pending_repairs). A proven step is marked
    "proven" (model_builder.split_unshared: its keyword is never changed for another step). The proof of a step
    whose element the pool no longer has ends. Returns the labels restored.
    """

    out = Path(out)
    plan_file, merged_file = out / "step_plan.json", out / "merged_elements.json"
    if not (plan_file.exists() and merged_file.exists()):
        return []
    proof = live_proof(out) or {}
    proven = {label: known for label, known in (proof.get("steps") or {}).items() if known.get("identity")}
    pending = pending_repairs(out, proof)
    step_plan = load(plan_file)
    if not proven and not pending and not any(entry.get("proven") for entry in step_plan.get("steps") or []):
        return []
    by_identity = {identity_of(e): e for e in load(merged_file).get("elements") or []}
    restored, gone, changed = [], [], False
    for entry in step_plan.get("steps") or []:
        label = label_of(entry)
        known = pending.get(label) or proven.get(label)
        current = entry.get("element")
        if not known or (known.get("text") and known["text"] != entry.get("description")):
            element = None
        elif current and identity_of(current) == known["identity"]:
            element = current
        else:
            element = by_identity.get(known["identity"])
            if element is None:
                gone += [label] if label in proven and label not in pending else []
            else:
                entry.update({"status": "MATCH", "selected_key": element["key"], "element": element,
                              "scan": entry.get("scan") if entry.get("scan") in (element.get("scans") or [])
                              else min(element.get("scans") or [entry.get("scan")])})
                why = "its repair found" if label in pending else "a passing run proved"
                entry.setdefault("warnings", []).append(f"{element['key']}: the element {why}, kept")
                restored.append(label)
        mark = element is not None and label in proven and label not in pending
        if bool(entry.get("proven")) != mark:
            changed = True
            entry.pop("proven", None)
            if mark:
                entry["proven"] = True
    if gone:
        proof["steps"] = {k: v for k, v in proof["steps"].items() if k not in gone}
        save(out / PROVEN_FILE, proof)
        print(f"  [pages] step(s) {', '.join(gone)}: the proven element is no longer on its page: worked out again")
    if restored or changed:
        save(plan_file, step_plan)
    return restored


def repairs(out):
    path = Path(out) / REPAIRS_FILE
    try:
        return load(path).get("repairs") or []
    except (OSError, ValueError):
        return []


def record(out, repair):
    """One repair appended to <out>/run_repairs.json. A repair that put another element on its step (correcting)
    keeps that element's identity and crawl scan: a rebuild puts it back until a run tries it (pending_repairs)."""

    repair = dict(repair)
    if correcting(repair) and "identity" not in repair:
        try:
            entry = plan_entry(load(Path(out) / "step_plan.json"), repair.get("label")) or {}
        except (OSError, ValueError):
            entry = {}
        element = entry.get("element")
        if element and (repair.get("repair") == "heal" or element.get("key") == repair.get("key")):
            repair.update(identity=identity_of(element), scan_file=scan_file(out, entry.get("scan")))
    made = repairs(out)
    made.append({**repair, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    save(Path(out) / REPAIRS_FILE, {"repairs": made})


# ============================================================
# Main
# ============================================================

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__)
        return 2
    found = classify(load(argv[0]))
    print(json.dumps(found, indent=2) if found else "no failure")
    return 0


if __name__ == "__main__":
    sys.exit(main())
