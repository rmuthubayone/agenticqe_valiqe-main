"""
Discovery: a step that failed because its page or element was not in the crawl is captured, found again and
the test built again, round by round.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import argparse
import json
import re
import shutil
import time
from pathlib import Path

import failure_type
import plain_log
import run_outcome
import run_repair
import supervisor
from locator_agent import classify_action, in_dialog, CLOSE_CONTROLS, POPUP_WORDS
from qe_common import is_button, language_list, split_place, tokenize_text, value_words
from crawl_scans import captured_key, captured_scan, save_captured, is_crawl_output
from build_common import ask_models, build_settings, load, save, usage_logged
from build_scans import deny_phrases, never_repeat_phrases
from run_results import RUN_FAIL, RUN_PASS, run_entry, RUN_ENTRY
from heal_writeback import heals_written

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CAPTURE_DIR",
    "OBSERVING_ACTIONS",
    "ROUTE_FILE",
    "STAGE_NAMES",
    "run_test",
    "test_name",
)

# The steps that send or confirm (owner, 29 Nov, NEW-109): a click on a button, a key press (Enter sends a form) and
# an accepted confirm box. Only these count against never_repeat_actions, whatever "Respect deny actions" says: typing
# an amount into a field labelled "Gift wrap message", choosing a "Ship to another address" radio button or
# following a "Submit order" link moves no money; the button that submits the form does.
SUBMITTING_ACTIONS = {"CLICK", "PRESS", "ACCEPT_ALERT"}


def sends(kind, step, step_plan):
    """Whether a step of action type `kind` sends or confirms (SUBMITTING_ACTIONS): a click only on a button (the
    element the step plan located for it); a click whose element the build did not record counts, to be safe."""

    if kind not in SUBMITTING_ACTIONS:
        return False
    element = (run_repair.plan_entry(step_plan, step) or {}).get("element")
    return kind != "CLICK" or not isinstance(element, dict) or is_button(element)


CONFIRMATION_WORDS = language_list("confirmations")


def confirms(step, step_plan):
    """
    The name of the button a passed click step pressed when it is a confirmation dialog's confirming button (owner,
    30 Nov, NEW-117): the application asking "really change this?" and the step saying yes - whatever the button's
    words, so a round run again would make the change a second time ('Save changes', 'Submit', 'Finish').
    A confirmation dialog: its heading or label asks a question ("Place this order?") or has a confirmation word
    (language_list "confirmations"), or the step places the click in one ("in the confirmation dialog"). Not a
    confirm: a button that only closes the dialog (its name only close-control words or a close glyph: Cancel, x),
    a dialog that asks nothing (a country picker, a sign-in or cookie dialog). None then, also without an element.
    """

    entry = run_repair.plan_entry(step_plan, step) or {}
    element = entry.get("element")
    if not isinstance(element, dict) or not is_button(element) or not in_dialog(element):
        return None
    name = " ".join(str(element.get("accessible_name") or element.get("text") or "").split())
    words = set(tokenize_text(name))
    if not words or words <= CLOSE_CONTROLS["controls"] | POPUP_WORDS or name in CLOSE_CONTROLS["glyphs"]:
        return None
    section = element.get("section") if isinstance(element.get("section"), dict) else {}
    asked = " ".join(str(section.get(key) or "") for key in ("heading", "label")).strip()
    _, place = split_place(str(entry.get("description") or ""))
    said = f" {' '.join(tokenize_text(f'{asked} {place}'))} "
    if not (asked.endswith("?") or any(f" {word} " in said for word in CONFIRMATION_WORDS)):
        return None
    return name


# ============================================================
# Discovery: run, capture where it fails, build again
# ============================================================
#
# --discover N (live runs, one test at a time): after the build's run, a
# step that fails because its page or element was not in the crawl has
# its page captured where it failed (run_capture.py), the capture joins
# the crawl (crawl_scans.save_captured) and the test is built again from
# Identify pages, at most N rounds. Why a step failed is decided by code
# (DISCOVERY_KINDS, on the run's message), else by the local model, else
# Claude (activity "triage"); Find elements decides as always (the crawl
# tie and the evidence check, then the local model, then Claude). Claude's
# check of a failed run waits until a round brings no progress. A round
# stops at: a pass; a failure that is the application's or the data's
# (a check that found other text); the same step failing again for the
# same reason; an earlier step failing than before; a step of the
# application's deny_actions that already ran (a new round would do it
# again; only a step that acts: a Verify, Wait or Read naming the "Sign
# out" button did nothing - the page it stopped on joins the crawl and the
# test is built with it up to publish, not run); no capture; N rounds. A step whose element a popup covered
# (one the crawl never met) has the control that closes it found where it
# failed: by the crawler's rules (run_capture.py), else the local model,
# else Claude picks one of the popup's controls; the captured page keeps
# it as a crawl keeps the popups it closed, and the next build's clicks
# close that popup when it covers them (captured_popups).
#
# A step that could not be built (a partial build: an abstract step Claude
# could not make concrete from the crawl, a step the plan could not map)
# often needs a page the crawl never reached - a product of thousands. The
# partial test (the steps before it) runs; when it passes, the page it
# ended on is that step's page: captured, it joins the crawl linked after
# the last step's state, and the test is built again from the start (Make
# concrete proposes the step again with the page: concrete_steps
# --again-for-new-pages). The same step still not built after its page was
# captured stops the rounds: a person is needed.

#
# Each round's failure has its category (run_repair.CATEGORIES: 1 locator or
# page, 2 step, 3 data, 4 application, 5 code, 6 other) and is repaired where
# it failed when it can be (run_repair.py), instead of building again from
# Identify pages: a gap's element found again on the captured page (the
# build goes on from Assign pages), a close step whose control did not show
# made optional (from Write code); the code's failure (a keyword,
# variable or import missing) written and published again once (from Write
# Robot code). The application's failure (4) and the data's (3) stop the
# rounds: a defect to report, a person's answer.

# code (the test's code), gap (capture it), app (the application's or the data's): run_repair.FAILURE_KINDS.
DISCOVERY_KINDS = run_repair.FAILURE_KINDS
TRIAGE_KINDS = ["gap", "app", "data", "code", "flaky"]
DISCOVERY_SCHEMA = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": TRIAGE_KINDS}, "why": {"type": "string"}},
    "required": ["kind"],
}
DISCOVERY_ACTIVITY = "triage"
# A check that fails in a step that checks nothing (a Select, a Click) is
# the test's own check before it acts - its code, not the application.
CHECK_STEP_ACTIONS = {"VERIFY", "WAIT"}


def failure_kind(text, action, message, logs, build):
    """
    (kind, by, why) of a discovery run's failing step: "gap" (capture its
    page), "app" (stop: the application), "data" (stop: the test data),
    "code" (write the code again), "flaky" (run it again once), "unknown".
    By code (DISCOVERY_KINDS), else by the local model, else Claude when the
    local model gave no answer. A check failing in a step that checks
    nothing (CHECK_STEP_ACTIONS) is "code".
    """

    kind, words = run_repair.message_kind(message)
    if kind == "state" and text and classify_action(text) in CHECK_STEP_ACTIONS:
        # A check of a control's state ("the Update button is enabled") answered by the page: the application's.
        return "app", "code", f"the run's message: {words} - a check of the control's state"
    if kind == "app" and text and classify_action(text) not in CHECK_STEP_ACTIONS:
        return "code", "code", f"the run's message: {words} - in a step that checks nothing (the test's own check)"
    if kind:
        return kind, "code", f"the run's message: {words}"

    prompt = (
        "A step of an automated web test failed. Say why, as one of: gap (the page or element the step "
        "needs was not where the test looked: not found, not shown yet, covered, another page), app (the "
        "page answered with something else than the test expects: other text or an error the application "
        "shows for valid data), data (the page refused the test's data: a validation message about a value "
        "the test typed or chose), code (the test's own code: a keyword, variable or file it uses does not "
        "exist), flaky (a timing or network hiccup that another run would not meet).\n\n"
        f"Step ({action}): {text}\nFailure: {message}"
    )
    answer, backend = ask_models(
        prompt, DISCOVERY_SCHEMA, DISCOVERY_ACTIVITY, "discovery: why a step failed", logs, build,
        lambda answer: (answer.get("kind") in TRIAGE_KINDS, answer))
    if answer is None:
        return "unknown", "none", "no rule matched and no model answered"
    return answer["kind"], backend, answer.get("why") or ""


# A value check's failure as the runtimes word it: "Text 'Gift wrap' does not contain 'Yes'" (script_support
# webCommon / web_common), "Text 'Gift wrap' (str) should contain 'Yes' (str)" (the Browser library).
VALUE_CHECK_FAILED = re.compile(r"'(?P<shown>[^']*)'(?: \(str\))? (?:does not contain|should contain) "
                                r"'(?P<expected>[^']*)'")


def shows_only_the_label(text, message):
    """
    Whether a value check failed on an element that shows only words of the step's own label and none of the
    value (the "Gift wrap" badge for 'Verify the Gift wrap is "Yes"'): the wrong element. An element showing
    another value ("Pending" for "Approved") is the application's answer - False.
    """

    found = VALUE_CHECK_FAILED.search(message or "")
    if not found:
        return False
    shown, expected = set(value_words(found.group("shown"))), set(value_words(found.group("expected")))
    label = set(tokenize_text(text)) - expected
    return bool(shown) and bool(expected) and not shown & expected and shown <= label


CLOSE_SCHEMA = {
    "type": "object",
    "properties": {"control": {"type": "string"}, "why": {"type": "string"}},
    "required": ["control"],
}


def close_control(covered, text, logs, build):
    """
    (control, by) closing the popup that covered a step's element
    (run_capture "covered"): the control the crawler's rules found, else
    the one the local model, else Claude, picks from the popup's controls
    (one that only closes it: not a sign-up, a purchase or the step's own
    control); (None, why) when none does.
    """

    covered = covered or {}
    if covered.get("control"):
        return covered["control"], "code"
    controls = covered.get("controls") or []
    if not controls:
        return None, covered.get("error") or "the popup shows no control"
    prompt = (
        "A popup covers the element a step of an automated web test acts on. Pick the popup's control that "
        "only closes it, as a user would to go on (accept, close, no thanks, continue): never one that signs up, "
        "buys, opens settings or does what the step does. Answer with the control's name exactly as listed, "
        "or an empty string when none only closes it.\n\n"
        f"Step: {text}\nPopup: {covered.get('popup') or ''}\nIts controls: {json.dumps(controls)}"
    )
    # A name the popup does not show is no answer: the next backend.
    control, backend = ask_models(
        prompt, CLOSE_SCHEMA, DISCOVERY_ACTIVITY, "discovery: the control closing a popup", logs, build,
        lambda answer: (str(answer.get("control") or "").strip().lower() in controls,
                        str(answer.get("control") or "").strip().lower()))
    if control is None:
        return None, "no model picked one of the popup's controls"
    return control, backend


def changing_step(steps, out, library, settings=None):
    """
    (what, why) of the first of `steps` [(step, action kind, text)] that changes data, else (None, None): a
    deny_actions phrase in its text (when "Respect deny actions" is on), a never_repeat_actions phrase in a step
    that sends or confirms (sends), else a confirmation dialog's button the step pressed (confirms). A discovery
    round stops before such a step would run again; a Rerun of the test asks first (rerun_change, NEW-124).
    """

    denied = next((p for p in deny_phrases(library) for _, _, t in steps if p in t.lower()), None) \
        if (settings or build_settings()).discover_deny else None
    if denied:
        return denied, "deny_actions"
    try:
        step_plan = load(Path(out) / "step_plan.json")
    except (OSError, ValueError):
        step_plan = {}
    submitted = [t for step, kind, t in steps if sends(kind, step, step_plan)]
    denied = next((p for p in never_repeat_phrases(library) for t in submitted if p in t.lower()), None)
    if denied:
        return denied, "never_repeat_actions"
    denied = next(filter(None, (confirms(step, step_plan) for step, kind, _ in steps if kind == "CLICK")), None)
    return (denied, "a dialog's confirm button") if denied else (None, None)


def rerun_change(out, library, settings=None):
    """What running the built test again would change (changing_step over its steps that act), or None."""

    steps = [(step, kind, text) for step, (action, text) in step_texts(out).items()
             if (kind := classify_action(action, text)) not in OBSERVING_ACTIONS]
    return changing_step(steps, out, library, settings)[0]


def step_texts(out):
    """{step number: (action, text)} of the steps the build ran (test_case.expanded.json)."""

    try:
        steps = load(Path(out) / "test_case.expanded.json").get("steps") or []
    except (OSError, ValueError):
        return {}
    return {s.get("step"): (s.get("action") or "", s.get("description") or "") for s in steps if isinstance(s, dict)}


def placed_before(out, label):
    """
    {"page", "state_id"} of the state the route placed the last step
    before `label` in (route.json step_states), None when no step before
    it was placed; and the route's identity.
    """

    try:
        route = load(Path(out) / ROUTE_FILE)
    except (OSError, ValueError):
        return None, None
    before = None
    for state in route.get("step_states") or []:
        if str(state.get("step")) == str(label):
            break
        if state.get("scan"):
            # a click made on the link to another page: the steps after it start on that page (NEW-112)
            before = state.get("opens") or {"page": state["page"], "state_id": state["state_id"]}
    return before, (route.get("identity") or {}).get("name")


def discovery_round(number, report, out, library, test, rounds, logs, settings=None):
    """
    What one discovery round decides after a run (round_decision), with
    its failure's category (run_repair: "category", "category_name").
    """

    decision = round_decision(number, report, out, library, test, rounds, logs, settings)
    if decision.get("kind") == "unbuilt":
        found = run_repair.category(run_repair.DATA if "person's answer" in decision["why"] else run_repair.LOCATOR,
                                    decision["why"])
    elif decision.get("kind"):
        found = run_repair.of_kind(decision["kind"], decision.get("why") or "", decision.get("by") or "code")
    else:
        found = run_repair.classify(report)
    if found:
        decision.update(category=found["category"], category_name=found["name"])
    return decision


def round_decision(number, report, out, library, test, rounds, logs, settings=None):
    """
    What one discovery round decides after a run (see the section's
    comment): {"round", "result", "step", "label", "message", "kind", "by",
    "why", "captured", "repair", "next"} - next: the stage to build again
    from ("route", "pages", "generate", "run"), None to stop; "claude": the
    round lets Claude's run check look (the last try before a person).
    """

    robot = run_entry(report)
    entry = {"round": number, "result": robot.get("result") or ("ERROR" if report.get("error") else None),
             "next": None}
    partial = report.get("partial") or {}
    if partial.get("failed_step") and robot.get("result") == "PASS":
        return unbuilt_round(entry, partial, report, out, library, test, rounds, number)
    # A partial build's test that failed (a step before the one left out) is a run's failure like any other.
    if report.get("error") and not (partial and robot.get("result") == "FAIL"):
        if run_repair.BUILD_STOPPED in report["error"] and not any(r.get("kind") == "code" for r in rounds):
            # The published test or its pages fail robot_check: the code's (category 5).
            return {**entry, "kind": "code", "by": "code", "next": "generate", "repair": {"repair": "code"},
                    "why": f"{report['error']}: the test's code written and published again (Write code)"}
        return {**entry, "why": f"the build failed before its run: {report['error']}"}
    if robot.get("result") != "FAIL":
        return {**entry, "why": "passed" if robot.get("result") == "PASS" else f"the run ended {robot.get('result')}"}

    failure = robot.get("failure") or {}
    label, message = str(failure.get("label") or failure.get("step") or ""), failure.get("message") or ""
    texts = step_texts(out)
    action, text = texts.get(failure.get("step"), ("", ""))
    entry.update(step=failure.get("step"), label=label, text=text, keyword=failure.get("keyword"), message=message)

    # Only a step that acts did what it names: a check that the "Sign out" button is shown signs nothing out.
    ran = []
    for s in robot.get("steps") or []:
        step_action, step_text = texts.get(s["step"], ("", ""))
        kind = classify_action(step_action, step_text)
        if s.get("status") == RUN_PASS and kind not in OBSERVING_ACTIONS:
            ran.append((s["step"], kind, step_text))
    denied, source = changing_step(ran, out, library, settings)
    if denied:
        stop = {**entry, "why": f"a step that does '{denied}' ({source}) already ran: another round would do "
                                f"it again"}
        # The page the run stopped on is still saved into the crawl (a capture only reads): the next run starts
        # with it and gets past the step.
        capture = Path(out) / CAPTURE_DIR / "run"
        if (capture / "scan.json").exists():
            record = load(capture / "capture.json") if (capture / "capture.json").exists() else {}
            after, identity = placed_before(out, label)
            name = captured_key(test, label)
            folder = save_captured(library, name, capture, {"test": test, "step": label, "text": text,
                                                             "after": after, "popups_closed": []}, identity)
            # NEW-115: no rebuild for it - the code changes only for a step healed in the run (published_fixes);
            # the next build a person starts places the page.
            stop.update(captured=str(folder), url=record.get("url"))
            stop["why"] += f"; the page it stopped on is saved into the crawl as {folder.name}"
        return stop

    if run_repair.message_kind(message)[0] == "state":
        # NEW-118: the control is there but disabled - by code, whichever step failed before: no capture, no repair
        # and no other round changes the page's state; never "the test case is out of date".
        kind, by, why = failure_kind(text, action, message, logs, report.get("build") or "discover")
        if kind == "state":
            return {**entry, "kind": kind, "by": by, "why": f"{run_repair.disabled_why(out, label)} ({why})"}

    previous = next((r for r in reversed(rounds) if r.get("label")), None)
    if previous and isinstance(previous.get("step"), int) and isinstance(failure.get("step"), int) \
            and failure["step"] < previous["step"]:
        return {**entry, "why": f"step {label} failed, before step {previous['label']} of the round before"}

    kind, by, why = failure_kind(text, action, message, logs, report.get("build") or "discover")
    if kind == "step" and PAGE_DEPENDENT_VERDICT.search(message) and state_inherited(out, label):
        # The build put the step on the page of an earlier step (no page of its own), so its verdict - the
        # words are on no element - was made against a page the run had already left. The run did get here:
        # the page it is on is captured, and the step found again there.
        kind, why = "gap", f"the step had no page of its own when it was built ({why})"
    elif kind == "step" and PAGE_DEPENDENT_VERDICT.search(message) and capture_shows_step(out, label):
        # NEW-104: the page the run stopped on shows the step's words, which no recorded page did - a page not
        # recorded yet, saved for the next build; never the test case's (a correct step must not be changed).
        kind, why = "gap", f"page not recorded yet: the page the run stopped on shows the step's words ({why})"
    if kind == "app" and shows_only_the_label(text, message):
        # NEW-121: the checked element shows the name of what is checked ("Gift wrap"), none of the value ("Yes"):
        # the wrong element, found again on the page the run stopped on - not the application's answer.
        kind, why = "gap", f"the element checked shows the step's label, not a value ({why})"
    entry.update(kind=kind, by=by, why=why)
    if kind == "app":
        return {**entry, "why": f"the application or its data, not the crawl: {why}"}
    if kind == "data":
        return {**entry, "why": f"the test data: a person's answer is needed ({why})"}
    if kind == "step":
        return {**entry, "why": f"the step as written: a person's answer is needed ({why})"}
    if kind == "unknown":
        return {**entry, "why": f"why the step failed is not known: {why}"}
    if kind == "code":
        if any(r.get("kind") == "code" and r.get("label") == label for r in rounds):
            return {**entry, "why": f"step {label}'s code fails again after it was written again: a developer is "
                                    f"needed ({why})"}
        return {**entry, "next": "generate", "repair": {"repair": "code"},
                "why": f"{why}: the test's code written and published again (Write code)"}
    if previous and previous.get("label") == label and previous.get("kind") == kind:
        if not any(r.get("claude") for r in rounds) and supervisor.mode("run") != "off":
            # The rounds brought no progress: Claude's check of the run is the last try. The test only runs
            # again for it (no rebuild, which would make the same test): a fix Claude makes builds again from
            # the stage it needs (supervise).
            return {**entry, "claude": True, "next": "run",
                    "why": f"step {label} failed again ({kind}): Claude checks the run before a person does"}
        return {**entry, "why": f"step {label} failed again for the same reason: a person is needed"}
    if kind == "flaky":
        return {**entry, "next": "run", "why": f"run again once: {why}"}

    capture = Path(out) / CAPTURE_DIR / "run"
    record = load(capture / "capture.json") if (capture / "capture.json").exists() else {}
    if not (capture / "scan.json").exists():
        return {**entry, "why": f"no capture of the page: {record.get('error') or 'the capture made no scan'}"}

    after, identity = placed_before(out, label)
    closed, how = [], ""
    if record.get("covered"):
        control, by = close_control(record["covered"], text, logs, report.get("build") or "discover")
        if control:
            closed = [{"popup": record["covered"].get("popup"), "control": control, "by": by}]
            how = f"; '{control}' closes the popup covering it ({by})"
        else:
            how = f"; nothing found to close the popup covering it: {by}"
    name = captured_key(test, label)
    folder = save_captured(library, name, capture, {"test": test, "step": label, "text": text, "after": after,
                                                     "popups_closed": closed}, identity)
    kept = Path(out) / CAPTURE_DIR / f"round-{number}"
    shutil.rmtree(kept, ignore_errors=True)
    shutil.copytree(capture, kept)
    entry.update(captured=str(folder), url=record.get("url"), popups_closed=closed)
    why = f"{why}; the page captured as {folder.name}{how}"
    error = run_repair.page_error(captured_scan(folder, capture), text)
    if error:
        # The application refused what a step before did (a sign-in, a form's data): no repair of this step
        # gets past it, and another round meets it again.
        return {**entry, "kind": "app", "by": "code",
                "why": f"the page shows an error: '{error}' - the application refused a step before step {label} "
                       f"(its test data or the application, not the crawl)"}
    if record.get("covered"):
        # The popup's close control joins the clicks through the route (captured_popups).
        return {**entry, "next": "route", "why": why}
    if partial:
        # A partial test is built again from the start (its steps left out stop the build): the crawl's capture
        # places the step then, a repair of its step plan would be made again.
        return {**entry, "next": "route", "why": f"{why}; a partial test is built again from the start"}
    return repair_round(entry, out, label, text, folder, why, logs, report.get("build") or "discover")


# What a "fix in test case" verdict says when it judged the step against the page it was placed on: the words
# match no (or no fitting) element there. A step with no value, or one that cannot be built whatever the page
# shows, is the test case's own.
PAGE_DEPENDENT_VERDICT = re.compile(
    r"names no element|fails the evidence check|spread over different elements|likely typo|"
    r"not on the element", re.I)


def capture_shows_step(out, label):
    """True when the page the run captured where it failed shows the step's value or quoted words (failure_type)."""

    try:
        plan = load(Path(out) / "step_plan.json")
        scan = load(Path(out) / CAPTURE_DIR / "run" / "scan.json")
    except (OSError, ValueError):
        return False
    return failure_type.step_shown(failure_type.scan_text(scan), run_repair.plan_entry(plan, label))


def state_inherited(out, label):
    """
    True when the build gave the step no page of its own: it is on the current state - the page of an earlier
    step (route.json: "how": "current state") - or has none. label: the step's label as the run reports it;
    the plan numbers its steps itself (a step the build adds shifts them), so its number is looked up.
    """

    try:
        states = load(Path(out) / ROUTE_FILE).get("step_states") or []
    except (OSError, ValueError):
        return False
    try:
        plan = load(Path(out) / "step_plan.json").get("steps") or []
    except (OSError, ValueError):
        plan = []
    numbers = {str(s.get("step")) for s in plan if str(s.get("label", s.get("step"))) == str(label)} or {str(label)}
    own = [s for s in states if str(s.get("step")) in numbers]
    return not any(s.get("page") and s.get("how") != "current state" for s in own)


def repair_round(entry, out, label, text, folder, why, logs, build):
    """
    A gap repaired where it failed (run_repair.py): the step's element
    found again on the captured page (the build goes on from Assign
    pages), else a close step whose control did not show made optional
    (from Write code), else the test built again from Identify pages.
    """

    scan = captured_scan(folder, Path(out) / CAPTURE_DIR / "run")     # the state on a crawled page (NEW-114)
    if run_repair.AMBIGUOUS.search(entry.get("message") or ""):
        # The selector found several elements: the element stays, its selector changes (never another element).
        kept = run_repair.reselect(out, label, scan)
        if kept["element"] is not None:
            repair = {"repair": "reselect", "label": label, "text": text, "key": kept["key"], "by": kept["by"],
                      "why": kept["why"]}
            run_repair.record(out, repair)
            return {**entry, "next": "pages", "repair": repair,
                    "why": f"{why}; {kept['why']}, built again from Assign pages"}
        why = f"{why}; its element not kept ({kept['why']})"
    with usage_logged(logs, build, "repair"):
        found = run_repair.relocate(out, label, scan)
    if found["element"] is not None:
        repair = {"repair": "relocate", "label": label, "text": text, "key": found["key"], "by": found["by"],
                  "why": found["why"]}
        run_repair.record(out, repair)
        more = run_repair.relocate_following(out, label, scan)
        for other in more:
            run_repair.record(out, {"repair": "relocate", "label": other["label"], "key": other["key"],
                                    "by": other["by"], "why": other["why"], "text": ""})
        also = (f"; the next steps found on it too: {', '.join(m['label'] + ' -> ' + m['key'] for m in more)}"
                if more else "")
        return {**entry, "next": "pages", "repair": repair,
                "why": f"{why}; its element found again there: {found['key']} ({found['by']}: {found['why']})"
                       f"{also}, built again from Assign pages"}
    if run_repair.make_optional(out, label, text, f"not shown where step {label} failed"):
        return {**entry, "next": "generate", "repair": {"repair": "optional", "label": label, "text": text},
                "why": f"{why}; what step {label} closes is not shown there: the step runs only when it shows"}
    if run_repair.page_lacks_step(out, label, scan):
        # Nothing the build or the capture holds shows the step's words: a rebuild would find the same.
        shot = next((str(p) for p in (Path(folder) / "scans").glob("*.png")), None)
        return {**entry, "kind": "step", "by": "code", "screenshot": shot,
                "why": f"the page doesn't show this step - the application changed or the test case is out of "
                       f"date (its words are on no element of the captured page or of any scan)"
                       + (f"; screenshot: {shot}" if shot else "")}
    return {**entry, "next": "route", "why": f"{why}; not repaired there ({found['why']}): built again from "
                                             f"Identify pages"}


def unbuilt_round(entry, partial, report, out, library, test, rounds, number):
    """
    A discovery round after a partial build's test passed (see the
    section's comment): the page it ended on captured into the crawl as
    the page of the step that was not built, and the test built again
    from the start; else why the rounds stop.
    """

    step = partial["failed_step"]
    label = str(step)
    failure = report.get("failure") or {}
    left_out = next((s for s in failure.get("steps") or [] if str(s.get("step")) == label), {})
    cause = partial.get("cause") or left_out.get("cause") or failure.get("message") or ""
    text = partial.get("text") or left_out.get("text") or ""
    entry.update(step=step, label=label, kind="unbuilt", unbuilt=step)
    if left_out.get("needs_data") or partial.get("needs_data"):
        return {**entry, "why": f"step {label} needs a person's answer ({cause}): a capture cannot supply it"}
    if any(r.get("unbuilt") == step and r.get("captured") for r in rounds):
        return {**entry, "why": f"step {label} is still not built with its page captured: a person is needed "
                                f"({cause})"}

    capture = Path(out) / CAPTURE_DIR / "run"
    record = load(capture / "capture.json") if (capture / "capture.json").exists() else {}
    if not record.get("at_end") or not (capture / "scan.json").exists():
        return {**entry, "why": f"steps 1-{partial.get('until_step')} passed, but the page they ended on was not "
                                f"captured: {record.get('error') or 'no capture'}"}

    after, identity = placed_before(out, label)
    name = captured_key(test, label)
    folder = save_captured(library, name, capture, {"test": test, "step": label, "text": text, "why": cause,
                                                     "after": after, "popups_closed": []}, identity)
    kept = Path(out) / CAPTURE_DIR / f"round-{number}"
    shutil.rmtree(kept, ignore_errors=True)
    shutil.copytree(capture, kept)
    return {**entry, "captured": str(folder), "url": record.get("url"), "next": STAGE_NAMES[0],
            "why": f"steps 1-{partial.get('until_step')} passed and step {label} was not built ({cause}): the page "
                   f"they ended on captured as {folder.name}, the test built again from the start"}


def published_fixes(decision, report):
    """
    NEW-115 (owner): the stage a stopped round builds the test again from, up to publish, not run - only when a step
    was fixed: the round's own "build", else the heals of a failed run written back into the build (apply_heals:
    report "heals" "applied"), from Assign pages, so only the healed steps change (a passed step keeps its element,
    NEW-111). None: nothing was healed or repaired - no rebuild, no publish, no Claude check; the page the run
    stopped on is saved either way. A passing run's heals are built already (heals_written).
    """

    if decision.get("build"):
        return decision["build"]
    applied = (report.get("heals") or {}).get("applied") or []
    return "pages" if applied and run_entry(report).get("result") == RUN_FAIL else None


def built_not_run(test_case_file, out, scan_source, args, report, start_at):
    """
    The test built again from `start_at` up to publish, not run: the report of the build, with the run (and its
    heals) of the round before - the job's result is still the run that was made.
    """

    built = argparse.Namespace(**dict(vars(args), start_at=start_at, stop_after="publish", discover=0,
                                      discovering=False))
    rebuilt = run_test(test_case_file, out, scan_source, built)
    for key in (RUN_ENTRY, "heals"):
        rebuilt[key] = report.get(key)
    return rebuilt


def run_with_discovery(test_case_file, out, scan_source, args):
    """
    run_test, then the discovery rounds when --discover asks for them
    (report["discovery"]: each round's decision and why the rounds
    stopped). The crawl is the build's (route.json "library": a run job
    starting at the run stage gets no --scans-dir), else the scan
    source's; every round builds from it. Returns the last build's report,
    its "seconds" the whole job's (each round's in its round's "seconds").
    """

    rounds_asked = int(getattr(args, "discover", 0) or 0)
    if not rounds_asked:
        return run_test(test_case_file, out, scan_source, args)
    started = time.time()

    # A run job after a build that was partial runs that build's partial test: which step it left out.
    try:
        built = load(Path(out) / "run_report.json") if getattr(args, "start_at", None) == "run" else {}
    except (OSError, ValueError):
        built = {}
    round_args = argparse.Namespace(**dict(vars(args), discovering=True))
    report = run_test(test_case_file, out, scan_source, round_args)
    if built.get("partial") and not report.get("partial"):
        failure = built.get("failure") or {}
        left_out = next((s for s in failure.get("steps") or []
                         if str(s.get("step")) == str(built["partial"].get("failed_step"))), {})
        report["partial"] = {**built["partial"], "text": left_out.get("text"),
                             "cause": left_out.get("cause") or failure.get("message"),
                             "needs_data": bool(left_out.get("needs_data"))}
    try:
        library = load(Path(out) / ROUTE_FILE).get("library")
    except (OSError, ValueError):
        library = None
    library = library or scan_source(Path(test_case_file))[1]
    scan_source = lambda test_case: ([], Path(library))     # noqa: E731 - the crawl, for every round
    if not library or not is_crawl_output(library):
        report["discovery"] = {"rounds": [], "stopped": "discovery needs a crawl (--scans-dir a crawler output)"}
        report["seconds"] = round(time.time() - started, 1)
        save(out / "run_report.json", report)
        return report

    report = heals_written(test_case_file, out, scan_source, args, library, report)
    rounds = []
    for number in range(1, rounds_asked + 1):
        decision = discovery_round(number, report, out, library, test_name(test_case_file), rounds, out / "logs",
                                  build_settings(args))
        decision["seconds"] = report.get("seconds")       # the run (and build) the round decided after
        rounds.append(decision)
        print(f"  [discover] round {number}: {decision.get('result')}"
              + (f" at step {decision['label']}" if decision.get("label") else "") + f" - {decision['why']}")
        print(plain_log.discovery_line(decision))
        if not decision["next"]:
            build = published_fixes(decision, report)
            if build:
                # The steps the run healed built into the test, up to publish - not run (a step must not run twice).
                report = built_not_run(test_case_file, out, scan_source, args, report, build)
                decision["why"] += "; the test built again with its healed steps up to publish, not run"
            elif decision.get("captured"):
                decision["why"] += "; no step was healed or repaired: the test's code is not changed"
            break
        if number == rounds_asked:
            rounds.append({"round": number + 1, "next": None, "why": f"{rounds_asked} round(s) used"})
            if decision.get("repair") and decision["next"] in ("pages", "generate"):
                # The round's repair is saved in the build's files but not built: the next run would run the
                # published test without it (and find "the same element" as no repair). Built now, up to publish.
                report = built_not_run(test_case_file, out, scan_source, args, report, decision["next"])
                rounds[-1]["why"] += f"; the last repair ({decision['repair'].get('repair')}) built, not run"
            break
        round_args = argparse.Namespace(**dict(vars(args), start_at=decision["next"],
                                               discovering=not decision.get("claude")))
        report = run_test(test_case_file, out, scan_source, round_args)
        report = heals_written(test_case_file, out, scan_source, args, library, report)

    last = rounds[-1] if rounds else {}
    report["discovery"] = {"rounds": rounds, "stopped": last.get("why"),
                           "captured": [r["captured"] for r in rounds if r.get("captured")],
                           "repairs": [r["repair"] for r in rounds if r.get("repair")]}
    if last.get("category") and last.get("result") != "PASS":
        report["failure_category"] = run_repair.category(last["category"], last.get("why") or "",
                                                         last.get("by") or "code")
    # What to do next, with the rounds' evidence (the pages they saved, their repairs: NEW-124).
    report["next_action"] = run_outcome.next_action(report, out, test_case_file, library)
    failure_type.follow(report)     # NEW-129: the stored next step is the next action's
    # The job's time, every round's build and run (a round's report has its own only).
    report["seconds"] = round(time.time() - started, 1)
    save(out / "run_report.json", report)
    print(f"  [discover] stopped: {last.get('why')} ({report['seconds']}s in all)")
    if plain_log.next_line(report.get("next_action")):
        print(plain_log.next_line(report["next_action"]))
    return report
