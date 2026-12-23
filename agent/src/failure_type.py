"""
Failure type: why a build or a run stopped, in one of three plain kinds a
test lead can act on - and the others it can be:

    Page not found      the crawl has no page (or page state) where the step happens
                        -> crawl or record the page; a discovery run captures it
    Locator issue       the page is known and the element is on it, but the test cannot
                        point at it reliably (two match, hidden, covered, not recorded
                        in this state, the wrong one chosen)
                        -> find elements again, or crawl the state that shows it
    Data issue          the element was found, but the value the test asks for is not
                        there (an option, a text) - the test data does not match the app
                        -> look at the test data, not the crawl or the locator
    Page state          the control is there but disabled: the page is not in the state
                        the step expects (an earlier round or run made the change)
                        -> check the data the test starts from
    Step wording        the step as written cannot be built (no action word, a typo,
                        several actions, no value) -> the build learns to read it; the
                        step stays as written
    Application         the page answered with something else than the test expects
    Generated code      the test's own code failed (a keyword, a variable, a file)
    Other               no rule knows it

Decided by code from what the build and the run recorded: the failing step's
diagnosis (locator_agent), the near misses of its search, the run's message
and, when the run captured the live page, what that page shows. Nothing here
calls a model or changes what the pipeline does.

    explain(report, plan=None, live_text="", live_scan=None)  -> {"type", "title", "what", "evidence", "next", "step"} | None
"""

import run_outcome
import run_repair
from qe_common import extract_quoted_phrases, tokenize_text
from run_results import run_entry


# ============================================================
# Configuration
# ============================================================

PAGE, LOCATOR, DATA, STATE, WORDING, APPLICATION, CODE, OTHER = (
    "page", "locator", "data", "state", "wording", "application", "code", "other")

TITLES = {
    PAGE: "Page not found", LOCATOR: "Locator issue", DATA: "Data issue", STATE: "Page state",
    WORDING: "Step wording",
    APPLICATION: "Application behaviour", CODE: "Generated code", OTHER: "Other",
}

# What each kind means. What to do about it is the outcome table's (run_outcomes.json "failure_types", NEW-129): one
# place for every next step, which never advises changing the step or the test case.
MEANING = {
    PAGE: "The crawl has no page (or page state) where this step happens.",
    LOCATOR: "The page is known and the element is on it, but the test cannot point at it reliably.",
    DATA: "The element was found, but the value the test asks for is not there: "
          "the test data does not match the application.",
    STATE: "The control is there but disabled: the page is not in the state the step expects (for example the "
           "change was already made by an earlier round or run).",
    WORDING: "The step as written cannot be built.",
    APPLICATION: "The page answered with something other than the test expects.",
    CODE: "The test's own code failed (a keyword, a variable or a file).",
    OTHER: "No rule knows this failure.",
}

# Diagnosis causes (locator_agent.diagnose_*) that are about the page, not the element.
PAGE_CAUSES = ("the page the step names is not in the recorded scans",
               "value is in no recorded scan",
               "is only recorded before the previous step's page state")
UNRECORDED_VALUE = "the value to verify is on no recorded element"
# ... about the value, not the element.
DATA_CAUSES = ("does not show the step's value", "needs data", "the step has no value")
LOCATOR_CAUSES = ("is blocked (readonly / disabled)", "no usable selector", "the model passed over",
                  "is not in the scans", "is closed in every scan", "spread over different elements",
                  "closest element fails the evidence check")
# A near miss this close to the step's element words is the element the step names.
FIELD_FOUND_WORDS = 2
VALUE_GATE = "requested value"
MAX_TEXT = 280


# ============================================================
# Small helpers
# ============================================================

def clip(text, limit=MAX_TEXT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def plan_entry(plan, label):
    return next((s for s in (plan or {}).get("steps") or [] if str(s.get("label", s.get("step"))) == str(label)), None)


def live_lacks(live_text, value):
    """True when the page the run captured does not show the value (every word of it): the app has no such value."""

    words = set(tokenize_text(value))
    return bool(live_text) and bool(words) and not words <= set(tokenize_text(live_text))


def step_shown(live_text, entry):
    """
    True when the page the run captured shows the step's value - else its quoted words - every word of it: the
    step's page was there, only not recorded (a step the build located nowhere).
    """

    entry = entry or {}
    value = entry.get("expected_value") or " ".join(extract_quoted_phrases(str(entry.get("description") or "")))
    words = set(tokenize_text(value))
    return bool(live_text) and bool(words) and words <= set(tokenize_text(live_text))


# NEW-104: the step's words are on no recorded page and the page the run stopped on shows them.
NOT_RECORDED = ("Page not recorded yet: the run reached the page where this step happens, which no build had "
                "recorded; it is saved for the next build. The test case and the test data are fine.")


def next_step(kind):
    """What to do about a failure of this kind (the outcome table's "failure_types")."""

    return run_outcome.failure_next(kind)


def result(kind, step, evidence, what=None, then=None):
    return {"type": kind, "title": TITLES[kind], "step": step, "what": what or MEANING[kind],
            "evidence": clip(evidence), "next": then or next_step(kind)}


def follow(report):
    """
    A failed run's stored next step is its next action's (NEW-129): report["failure_type"]["next"] set to the words
    of report["next_action"] (run_outcome.action_words), so the report, the log and the portal say one thing. The
    report, changed in place; a build that stopped (no next action) keeps its kind's next step.
    """

    kind, action = report.get("failure_type"), report.get("next_action")
    words = run_outcome.action_words(action)
    if isinstance(kind, dict) and words:
        kind["next"] = words
    return report


# ============================================================
# A step the build could not locate
# ============================================================

def locate_failure(label, entry, live_text):
    """The failure type of a step with no element (the plan's entry for it), or None when it says nothing."""

    if not entry:
        return None
    diagnosis = entry.get("diagnosis") or {}
    cause = str(diagnosis.get("cause") or "")
    near = next((n for n in entry.get("near_misses") or [] if VALUE_GATE in str(n.get("gate"))), None)
    value = entry.get("expected_value") or ""

    if step_shown(live_text, entry):
        # Not the data or the wording: the page the run stopped on shows what no recorded page does.
        return result(PAGE, label, f"the page the run stopped on shows the step's words; no recorded page does"
                                   f" ({cause or 'not located'})", what=NOT_RECORDED)
    if UNRECORDED_VALUE in cause:
        # A value to verify on no recorded page (locator_diagnose): its page state was not recorded - before any
        # near miss, which is no field of the step's (a check of shown text names none).
        return result(PAGE, label, f"{cause}: {diagnosis.get('evidence')}")

    # The field is there and carries the step's words; its options do not have the value.
    if near and int(near.get("shared_words") or 0) >= FIELD_FOUND_WORDS:
        seen = ("; the page as the run saw it does not show it either" if live_lacks(live_text, value)
                else "; it is on no page recorded or captured so far")
        return result(DATA, label,
                      f"found '{near['key']}' ({clip(near.get('text'), 50)}) but it does not show '{value}'{seen}",
                      what=f"The step's field was found, but '{value}' is not one of its values: "
                           "the test data does not match the application.")
    if any(text in cause for text in DATA_CAUSES):
        return result(DATA, label, f"{cause}: {diagnosis.get('evidence')}")
    if any(text in cause for text in PAGE_CAUSES):
        return result(PAGE, label, f"{cause}: {diagnosis.get('evidence')}")
    if diagnosis.get("fix_in") == "test case" and not any(text in cause for text in LOCATOR_CAUSES):
        return result(WORDING, label, f"{cause}: {diagnosis.get('evidence')}")
    if diagnosis:
        return result(LOCATOR, label, f"{cause}: {diagnosis.get('evidence')}")
    return None


# ============================================================
# The report
# ============================================================

def run_failure(report, plan, live_text, live_scan=None):
    robot = run_entry(report)
    failure = robot.get("failure") or {}
    label = failure.get("label") or failure.get("step")
    message = failure.get("message") or ""
    found = locate_failure(label, plan_entry(plan, label), live_text) if failure.get("located") not in (
        "MATCH", "NOT_REQUIRED", None) else None
    if found:
        return found

    kind, words = run_repair.message_kind(message)
    if kind == "state":
        refused = run_repair.refused_before(plan, live_scan, label)
        if refused:
            # NEW-136: the page marks the field an earlier step filled as refused - that step's value, not the
            # data the test starts from; the next step is the outcome table's rule for it
            then = run_outcome.action_words(run_outcome.decide({"step": str(label), "result": "FAIL", "kind": kind,
                                                                "refused": refused["label"],
                                                                "field": refused["field"]}))
            return result(STATE, label, f"{clip(message, 150)}; the page marks '{refused['field']}' (step "
                                        f"{refused['label']}) as refused",
                          what=f"The control is there but disabled: the page refused the value step "
                               f"{refused['label']} filled into '{refused['field']}', which the control waits for.",
                          then=then)
        return result(STATE, label, clip(message))
    if kind == "gap":
        # The step had an element, the run could not use it: two match, hidden, covered, gone.
        return result(LOCATOR, label, f"{clip(message, 150)}",
                      what="The element was found in the crawl, but the run could not use it "
                           f"({words}): two elements match, it is hidden or covered, or the page differs.")
    if kind == "app":
        return result(APPLICATION, label, clip(message))
    if kind == "code":
        return result(CODE, label, clip(message))
    if kind == "step":
        return result(WORDING, label, clip(message))
    return result(OTHER, label, clip(message))


def build_failure(report):
    """The failure type of a build that stopped (report["failure"]): the blocking step's own fix_in, else the stage."""

    failure = report.get("failure") or {}
    steps = failure.get("steps") or []
    blocking = next((s for s in steps if s.get("blocking")), steps[0] if steps else None)
    label = blocking.get("step") if blocking else None
    cause = str((blocking or {}).get("cause") or report.get("error") or "")

    if blocking and blocking.get("needs_data") and blocking.get("fix_in") == "test data":
        return result(DATA, label, cause)
    if blocking and "abstract step" in cause:
        # Make concrete found no crawled page with the controls the step needs: the page is not in the crawl.
        return result(PAGE, label, cause,
                      what="Make concrete could not map the step to a crawled page: the page or the controls "
                           "it needs are not in the crawl.")
    if blocking and (blocking.get("not_crawled") or "has no recorded page" in cause):
        return result(PAGE, label, cause)
    if blocking and blocking.get("fix_in") == "test case":
        return result(WORDING, label, cause)
    if failure.get("stage") in ("route", "prune", "merge", "locate"):
        return result(LOCATOR, label, cause)
    if failure.get("stage") in ("plan", "pages", "generate", "publish", "run"):
        return result(CODE, label, cause)
    return result(OTHER, label, cause)


def explain(report, plan=None, live_text="", live_scan=None):
    """
    The failure type of a build or a run report, or None when it did not fail. plan: the test's step_plan.json
    as a dict; live_text: the text of the page the run captured where it failed (its scan's texts); live_scan: that
    scan itself (a field it marks refused, NEW-136).
    """

    if report.get("error"):
        return build_failure(report)
    robot = run_entry(report)
    if robot.get("result") in (None, "PASS"):
        return None
    return run_failure(report, plan, live_text, live_scan)


def scan_text(scan):
    """The texts of a captured scan: what the live page showed (labels, names, options)."""

    parts = []
    for item in (scan or {}).get("elements") or []:
        element = item.get("element", item) if isinstance(item, dict) else {}
        # a capture's scan spells them as the recorder does (accessibleName, nearbyText); a pruned one in snake case
        parts += [str(element.get(f) or "") for f in ("text", "accessibleName", "accessible_name", "nearbyText",
                                                      "nearby_text", "placeholder")]
    return " ".join(parts)


def summary_line(found):
    return f"{found['title']}: {found['evidence']}" if found else ""
