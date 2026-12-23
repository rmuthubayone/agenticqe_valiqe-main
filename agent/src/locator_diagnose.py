"""Why a step found nothing: diagnoses against the scan vocabulary."""

import difflib
import re
from qe_common import (element_context_tokens, element_evidence_tokens, extract_quoted_phrases, normalize_text,
                       tokenize_text, element_shown_text)
from locator_settings import (MAX_SECTION_TEXT, MAX_SECTION_TEXT, MIN_TYPO_LENGTH, MIN_TYPO_LENGTH, NAMED_COVERAGE,
                              NAMED_COVERAGE, TYPO_SIMILARITY, TYPO_SIMILARITY)
from locator_actions import (ACTION_SYNONYMS, ENTERED_VALUE_ACTIONS, OPTIONAL_ELEMENT_ACTIONS, PAGE_STATE, PAGE_TEXT,
                             READ_ACTIONS, UNKNOWN_ACTION)
from locator_states import NEGATED_VALUE, STATE_KINDS
from locator_evidence import compact_text
from locator_gate import element_label, NEARBY_LABEL_ACTIONS
from locator_read import named_words
from locator_gate_actions import evaluate_action_evidence
from locator_pages import blocked_target
import run_outcome


# ============================================================
# Diagnosis
# ============================================================
#
# Why a step was not located, from the evidence already collected (no
# model call), and where to fix it:
#   test case - the wording: no known action word, no element named, no
#               value, a likely typo, words spread over several
#               elements, the wrong kind of element
#   scan      - the element is not recorded, is only in an earlier page
#               state, or is blocked in every recorded state
#   pipeline  - a model call failed, the model passed over a valid
#               element, or the action is not supported

FIX_TEST_CASE = "test case"
FIX_SCAN = "scan"
FIX_PIPELINE = "pipeline"

# Gate reasons meaning the element is the wrong kind for the action.
WRONG_KIND_REASONS = (
    "is not an editable", "is not a checkbox", "is not a file input",
    "is not clickable",
)


def make_diagnosis(fix_in, cause, evidence, suggestion=None):
    """A diagnosis. One whose cause is in the test case (a step the build cannot read yet) stores the outcome table's
    next step, never advice to change the step or the test case (NEW-129): the cause and the evidence say what was
    not understood."""

    if fix_in == FIX_TEST_CASE:
        suggestion = run_outcome.failure_next("wording")
    return {
        "fix_in": fix_in,
        "cause": cause,
        "evidence": evidence,
        "suggestion": suggestion,
    }


def shown_text(element):
    """
    Text recorded on and around an element (label, name, title,
    placeholder, nearby text, section).
    """

    return element_shown_text(element, ("text", "accessible_name", "title", "placeholder", "nearby_text"),
                              section=True)


class ScanVocabulary:
    """
    Every word and text recorded in the scans, and the recorded page
    names and titles: what a step's words can be checked against.
    """

    def __init__(self, elements, sources):

        self.words = set()
        self.texts = set()

        for element in elements:
            self.words |= element_evidence_tokens(element) | element_context_tokens(element)
            text = shown_text(element)

            if text:
                self.texts.add(text)

        self.page_words = set(tokenize_text(" ".join(
            f"{source.get('page') or ''} {source.get('title') or ''}"
            for source in sources
        )))
        self.phrases = {}

    def close_word(self, word):
        if len(word) < MIN_TYPO_LENGTH:
            return None

        found = difflib.get_close_matches(word, self.words, n=1, cutoff=TYPO_SIMILARITY)

        return found[0] if found else None

    def has_phrase(self, phrase):
        phrase = normalize_text(phrase)

        return any(phrase in text for text in self.texts)

    def close_phrase(self, phrase):
        """
        The recorded run of words most like the phrase, or None.
        """

        phrase = normalize_text(phrase)
        size = len(phrase.split())

        if size not in self.phrases:
            runs = set()

            for text in self.texts:
                words = text.split()
                runs.update(
                    " ".join(words[i:i + size])
                    for i in range(len(words) - size + 1)
                )

            self.phrases[size] = runs

        found = difflib.get_close_matches(
            phrase, self.phrases[size], n=1, cutoff=TYPO_SIMILARITY,
        )

        return found[0] if found else None


def closest_element(step, words, elements):
    """
    (element, shared words) of the element carrying most of the words.
    """

    best, best_shared = None, set()

    for element in elements:
        tokens = element_evidence_tokens(element)

        if step["action_type"] in NEARBY_LABEL_ACTIONS:
            tokens |= set(tokenize_text(element.get("nearby_text")))

        shared = words & tokens

        if len(shared) > len(best_shared):
            best, best_shared = element, shared

    return best, best_shared


def describe_element(element):
    return f"{element['key']} \"{compact_text(element_label(element), MAX_SECTION_TEXT)}\""


def diagnose_quoted_text(phrase, vocabulary, what):
    """
    Diagnosis for quoted text that is on no recorded element: a typo
    when a recorded text is close, else not recorded.
    """

    close = vocabulary.close_phrase(phrase)

    if close and re.findall(r"\d+", normalize_text(phrase)) != re.findall(r"\d+", normalize_text(close)):
        # Other numbers (another item, amount or total: "Gold ••••0008 — $21,000.00" against the
        # crawled "Gold ••••0001 — $75,000.00") are other data, not a misspelling: the page showing
        # this value was not recorded - the run's page is captured and the step found again there.
        return make_diagnosis(
            FIX_SCAN,
            f"the {what} is on no recorded element",
            f"'{phrase}' is in none of the scans; recorded with other numbers: '{close}'",
            "record the page state that shows it (a discovery run captures it)",
        )

    if close and close == normalize_text(phrase):
        # The same words, recorded only around elements (a nearby or section text): no typo to fix (NEW-104).
        return make_diagnosis(
            FIX_SCAN,
            f"the {what} is on no recorded element",
            f"'{phrase}' is recorded only around other elements (nearby or section text), as no element's own text",
            "record the page state that shows it",
        )

    if close:
        return make_diagnosis(
            FIX_TEST_CASE,
            f"likely typo in the {what}",
            f"'{phrase}' is on no recorded element; recorded text: '{close}'",
        )

    return make_diagnosis(
        FIX_SCAN,
        f"the {what} is on no recorded element",
        f"'{phrase}' is in none of the scans, and no recorded text is close to it",
        "record the page state that shows it",
    )


def diagnose_closest(step, result, element):
    """
    Diagnosis when an element carries the step's words but was not
    located: why the gate, the timeline or the model passed it over.
    """

    accepted, reason = evaluate_action_evidence(step, element)
    found = describe_element(element)

    if accepted:
        dropped = any(
            r.get("round") == "timeline" and element["key"] not in r["candidates"]
            for r in result.get("rounds", [])
        ) or any(
            d.get("key") == element["key"] and "before page state" in str(d.get("rejected"))
            for d in result.get("decisions", [])
        )

        if dropped:
            return make_diagnosis(
                FIX_SCAN,
                "the element is only recorded before the previous step's page state",
                f"{found} is in scans {element.get('scans')}",
                "record the page state after the previous step that shows it",
            )

        return make_diagnosis(
            FIX_PIPELINE,
            "the model passed over an element that passes the checks",
            f"{found} passes the evidence check",
            "rerun; report it if it repeats",
        )

    if "one option of the list control" in reason:
        return make_diagnosis(
            FIX_SCAN,
            "the step names an option of a list that is closed in every scan",
            f"{found}: {reason}",
            "open the list on the page and scan the tab; the option is then "
            "found, and the list is opened before it is clicked",
        )

    if "quoted label" in reason:
        return make_diagnosis(
            FIX_TEST_CASE,
            "the quoted text is not on the element the step names",
            f"{found}: {reason}",
        )

    if any(text in reason for text in WRONG_KIND_REASONS):
        return make_diagnosis(
            FIX_TEST_CASE,
            f"the element named cannot take the action {step['action_type']}",
            f"{found}: {reason}",
        )

    if "no usable selector" in reason:
        return make_diagnosis(
            FIX_SCAN,
            "the element has no usable selector in the scans",
            found,
            "rescan with the current recorder",
        )

    if "requested value" in reason:
        return make_diagnosis(
            FIX_SCAN,
            "the element named does not show the step's value in any scan",
            f"{found}: {reason}",
            "record the page state where it shows the value; or check the value",
        )

    return make_diagnosis(
        FIX_TEST_CASE,
        "the closest element fails the evidence check",
        f"{found}: {reason}",
    )


def diagnose_step(step, result, elements, vocabulary):
    """
    {"fix_in", "cause", "evidence", "suggestion"} for a step that was
    not located (or a page-text check with no evidence), else None.
    """

    status = result.get("status")
    action_type = step["action_type"]

    if status == "ERROR":
        return make_diagnosis(
            FIX_PIPELINE,
            "a model call failed while searching",
            result.get("reason", ""),
            "rerun the locate stage; check that Ollama is running",
        )

    if status == "UNSUPPORTED":
        return make_diagnosis(
            FIX_PIPELINE,
            ("a check that a value is not shown is not generated yet" if result.get("verify_kind") == NEGATED_VALUE
             else f"a check of the state '{result['verify_kind']}' is not generated yet"
             if result.get("verify_kind") in STATE_KINDS
             else f"action {action_type} is not supported yet"),
            result.get("reason", ""),
            "automate this step by hand until it is supported",
        )

    if status == PAGE_TEXT:
        if result.get("seen_on") or result.get("entered_in"):
            return None

        return diagnose_quoted_text(step["expected_value"], vocabulary, "value to verify")

    if status == PAGE_STATE:
        if not result.get("warnings"):
            return None

        kind = result["page_check"]["kind"]
        return make_diagnosis(
            FIX_SCAN,
            f"the page {kind} value is in no recorded scan",
            result["warnings"][0],
            f"record the page whose {kind} shows it; or check the value",
        )

    if result.get("page_reference"):
        return make_diagnosis(
            FIX_SCAN,
            "the page the step names is not in the recorded scans",
            f"page words: {', '.join(result['page_reference'])}; no recorded page "
            "label, title or URL carries them",
            "record that page",
        )

    if result.get("unrecorded_value"):
        # A value to verify that no recorded page shows (locator_run): the page state showing it was not recorded
        # yet - a discovery run saves it - unless a recorded text is close to it (a likely typo). Never "the step
        # names no element": its words are the value, not an element's name (NEW-104).
        return diagnose_quoted_text(result["unrecorded_value"], vocabulary, "value to verify")

    if action_type == UNKNOWN_ACTION:
        close = difflib.get_close_matches(
            normalize_text(step["action"]), ACTION_SYNONYMS, n=3, cutoff=0.6,
        )
        return make_diagnosis(
            FIX_TEST_CASE,
            f"action '{step['action']}' is not an action word",
            "not in agent/src/action_catalog.json" + (f"; close action words: {' / '.join(close)}" if close else ""),
        )

    if (
        action_type in ENTERED_VALUE_ACTIONS - OPTIONAL_ELEMENT_ACTIONS
        and not step.get("entered_value")
    ) or (action_type == "SELECT" and not step.get("expected_value")):
        return make_diagnosis(
            FIX_TEST_CASE,
            "the step has no value",
            f"{action_type} needs the data to use, none was found",
        )

    blocked = blocked_target(step, elements, result.get("near_misses", []))

    if blocked:
        return make_diagnosis(
            FIX_SCAN,
            "the element is blocked (readonly / disabled) in every recorded page state",
            f"{blocked['key']}: {blocked['reason']}",
            "record the page state where it is enabled",
        )

    words = named_words(step)
    unverified = result.get("unverified_candidate")
    guess = (
        f"; the model's unverified guess: {unverified['key']} ({unverified['gate']})"
        if unverified else ""
    )

    # A quoted label (not data, not a value to verify, not the name of
    # what a Read step reads) must be recorded.
    if action_type not in ENTERED_VALUE_ACTIONS | READ_ACTIONS and action_type != "VERIFY":
        for phrase in extract_quoted_phrases(step["description"]):
            if not vocabulary.has_phrase(phrase):
                what = "option" if action_type == "SELECT" else "quoted text"
                return diagnose_quoted_text(phrase, vocabulary, what)

    # A Click / Hover on a data value ('Click on the ||Add $20,000.00|| button in the dialog'): the data names
    # the element, so no words are left to name it. That is no wording to rewrite: the page state showing
    # it was not recorded.
    if (not words and step.get("data_value") and action_type not in ENTERED_VALUE_ACTIONS | READ_ACTIONS
        and action_type != "VERIFY"):
        return make_diagnosis(
            FIX_SCAN,
            "the data value's element is on no recorded page state",
            f"'{step['data_value']}' (data) names the element, and no recorded element has that wording"
            + guess,
            "record the page state that shows it (the dialog or list the step acts in)",
        )

    unknown = words - vocabulary.words
    page_words = words & vocabulary.page_words & unknown

    if not words or (page_words and not words - unknown):
        named = f" (it names the page: {', '.join(sorted(page_words))})" if page_words else ""
        return make_diagnosis(
            FIX_TEST_CASE,
            f"the step names no element on the page{named}",
            (
                f"words naming the element: {', '.join(sorted(words)) or 'none'}; "
                "none is on a recorded element" + guess
            ),
        )

    typos = {word: vocabulary.close_word(word) for word in sorted(unknown)}
    typos = {word: close for word, close in typos.items() if close}

    if typos:
        return make_diagnosis(
            FIX_TEST_CASE,
            "likely typo in the element's name",
            "; ".join(
                f"'{word}' is on no recorded element, recorded: '{close}'"
                for word, close in typos.items()
            ) + guess,
        )

    element, shared = closest_element(step, words, elements)

    if element is not None and len(shared) / len(words) >= NAMED_COVERAGE:
        return diagnose_closest(step, result, element)

    closest = (
        f"; closest: {describe_element(element)} has "
        f"{', '.join(sorted(shared))}" if element is not None else ""
    )

    if unknown:
        return make_diagnosis(
            FIX_SCAN,
            "the element is not in the scans",
            f"not on any recorded element: {', '.join(sorted(unknown))}{closest}{guess}",
            "record the page state that shows it",
        )

    return make_diagnosis(
        FIX_TEST_CASE,
        "the step's words are spread over different elements; none carries enough of them",
        f"words: {', '.join(sorted(words))}{closest}{guess}",
    )


def add_diagnoses(results, steps, elements, sources):

    vocabulary = None
    by_number = {step["step"]: step for step in steps}

    for result in results:

        if result.get("status") in ("MATCH", "NOT_REQUIRED"):
            continue

        vocabulary = vocabulary or ScanVocabulary(elements, sources)
        diagnosis = diagnose_step(by_number[result["step"]], result, elements, vocabulary)

        if diagnosis:
            result["diagnosis"] = diagnosis
            print(
                f"Step {result['step']}: fix in {diagnosis['fix_in']} - "
                f"{diagnosis['cause']} ({diagnosis['evidence']})"
            )


# ============================================================
# Recorded pages
# ============================================================

def page_part(label):
    """
    The page of a recorded page label: "Home / Country selector" ->
    "Home" (the part after "/" names the state / component).
    """

    return str(label or "").split("/")[0].strip()


def add_recorded_pages(results, sources, test_case):
    """
    Adds the recorder's page label (scan metadata "page") to every
    located step and pre-action. When the test case names a step's
    page ("page" field), a different recorded page is a warning: the
    step may have been placed in the wrong page state.
    """

    pages = {
        source.get("scan"): source.get("page")
        for source in sources
        if source.get("page")
    }

    # the page's address the step was placed on: kept in the build report, so a failure can be matched to the
    # crawl's page by URL later (the portal's telemetry)
    urls = {
        source.get("scan"): str(source["url"]).strip()
        for source in sources
        if source.get("url")
    }

    for result in results:
        if result.get("scan") in urls:
            result["url"] = urls[result["scan"]]

    if not pages:
        return

    expected = {}

    for number, step in enumerate(test_case.get("steps", []), start=1):
        if isinstance(step, dict) and step.get("page"):
            expected[step.get("step", number)] = str(step["page"])

    for result in results:

        for pre_action in result.get("pre_actions", []):
            if pre_action.get("scan") in pages:
                pre_action["page"] = pages[pre_action["scan"]]

        page = pages.get(result.get("scan"))

        if page is None:
            continue

        result["page"] = page
        wanted = expected.get(result["step"])

        if wanted and normalize_text(wanted) not in {
            normalize_text(page),
            normalize_text(page_part(page)),
        }:
            warning = (
                f"test case expects page '{wanted}', but the element "
                f"was found in scan {result['scan']} (page '{page}')"
            )
            result.setdefault("warnings", []).append(warning)
            print(f"Step {result['step']}: WARNING {warning}")
