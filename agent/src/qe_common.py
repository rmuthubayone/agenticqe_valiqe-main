"""
Shared helpers for the Agentic QE agents: test-case step parsing,
expected-value extraction, recorder element evidence, the step
evidence gate and stable selector choice.

Used by locator_agent.py, scan_merger.py, local_Agent.py and
robot_generator.py (moved here unchanged from robot_generator.py).
"""

import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import state_home
import dated_values
from dated_values import holds_value, undated, undated_entry


# Recorder selector kinds, most stable first. Kinds not listed here
# (getBy* / internal:, *-low variants) are never emitted - except an
# id-low / name-low the recorder rated low for its length only (see
# LOW_TRUSTED_RANK). "class-text" is derived from the scan, not recorded
# (stable_selectors.py: a shared class narrowed by the element's text).
SELECTOR_KIND_PRIORITY = {
    "id": 0,
    "role-exact": 1,
    "data": 2,
    "testid": 2,          # the recorder's test id attribute ([data-testid="..."], profile.js): a data attribute
    "aria-label": 3,
    "name": 4,
    "anchored": 5,
    "anchored-role": 6,
    "role": 7,
    "class": 8,
    "class-text": 8.5,
    "href": 9,
    "css-path": 10,
    "xpath": 11,
}


# Selector-engine syntax that picks an element by its position among others: it breaks when the page's
# layout changes (an item added, a frame moved). Playwright's engine (Robot Browser and Playwright alike),
# CSS and XPath. Data, not code: extend the list for another engine's syntax. "iframe >> nth=2" is the
# first pattern's case.
POSITION_SELECTOR_PATTERNS = [
    r">>\s*nth\s*=\s*-?\d+",                       # chain ">> nth=2", "iframe >> nth=0"
    r":nth-(?:last-)?(?:of-type|child)\(",            # CSS positions by number
    r":(?:first|last|only)-(?:child|of-type)(?![\w-])",   # CSS positions by place
    r":nth-match\(",                                   # Playwright's position among matches
    r"^(?:xpath=)?\(?/.*\[\s*(?:\d+|last\(\)|position\(\))",   # XPath [n], [last()], [position()...]
]
_POSITION_SELECTORS = [re.compile(p) for p in POSITION_SELECTOR_PATTERNS]
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"|' + r"'(?:[^'\\]|\\.)*'")      # an attribute value or text: never a position


def is_position_selector(selector: Any) -> bool:
    """True when the selector picks its element by position (see POSITION_SELECTOR_PATTERNS)."""
    if isinstance(selector, str):
        selector = dated_values.without_newest_row_pick(selector)   # [data-x^="stable-"] >> nth=0 names a row
    text = _QUOTED.sub('""', selector) if isinstance(selector, str) else ""
    return any(p.search(text) for p in _POSITION_SELECTORS)


# Icon-font glyphs (Unicode private-use area) make role names brittle.
PRIVATE_USE_PATTERN = re.compile(r"[-]")


# The recorder rates an id or a form field name "low" when it looks
# generated - digits, hex runs, framework counters - or is long (over
# 40 characters, e.g. signInSignUp_dwfrm_profile_customer_submit). One
# with none of the generated marks is a form's own name: ranked just
# above the selectors built from the page's structure (anchored,
# class, positional), below the element's own attributes.
LOW_TRUSTED_KINDS = {"id-low", "name-low"}
LOW_TRUSTED_RANK = SELECTOR_KIND_PRIORITY["anchored"] - 0.5
GENERATED_MARKS = re.compile(
    r"\d|[0-9a-f]{8,}|uuid|guid|autoid|gwt-uid|ext-|ember|yui|dijit|mat-|ui-id|j_id|^__|^:", re.IGNORECASE)
LOW_VALUE = re.compile(r"""^#(.+)$|\[name=["']?([^"'\]]+)["']?\]$""")


def low_but_stable(selector: str) -> bool:
    """An id-low / name-low selector whose id or name shows none of the generated marks (only its length)."""

    match = LOW_VALUE.search(selector.strip())
    if not match:
        return False
    value = (match.group(1) or match.group(2) or "").replace("\\", "")
    return bool(value) and not GENERATED_MARKS.search(value)


# The share of a step's target words an element must show to be the
# element the step names (the evidence gates of qe_common and the
# locator agent; one value, so the gates never drift apart).
TARGET_COVERAGE = 0.6


# Rules that read English sentences in code, without the model (RUL-08):
# one switch per block, on by default (the behaviour as it was). Off, the
# block reads nothing, as if the step had no such phrase. A replay of past
# builds with one switch off (replay_builds.py rules) measures what it is
# worth. Set in the settings' "qe_common.py" entry (applied at the end of
# this file).
# PLACE_PATTERN (split_place, place_matches): "... in the <container>",
# "... next to <neighbour>" names where the element is, not the element.
RULE_PLACE_PHRASES = True
# The step's own phrasing: extract_expected_value's trailing "is / equals /
# shows X", extract_target's "click on X" / "verify that X" and
# READ_REFERENCE_PATTERN's "the X read in step N".
RULE_STEP_PHRASES = True


# ============================================================
# Language words: general English and web vocabulary (data)
# ============================================================
#
# The words the stages read steps and pages with: general language
# knowledge, never an application's. A project adds its own, in any
# language, in its settings - the "action_catalog.json" entry's
# "step_words", e.g. {"step_words": {"table_places": ["tabelle"]}} -
# after these defaults, which are never removed or changed (applied at
# the end of this file: STOPWORDS ... and language_words()). The local
# model is taught the rest by examples (learning_store.py), not by more
# words here.
LANGUAGE_WORDS = {
    # Words that carry no target meaning when matching steps to elements (STOPWORDS).
    "stopwords": ["a", "an", "and", "appear", "button", "click", "displayed", "for", "from", "in", "is", "of", "on",
                  "or", "select", "that", "the", "to", "verify", "wait"],
    # Words phrasing a statement, not naming a target ("Verify that we have the total in the page", "there is",
    # "you can") (STATEMENT_WORDS).
    "statement_words": ["can", "has", "have", "i", "must", "should", "there", "we", "will", "you"],
    # Words a reference phrase may start with that belong to the sentence (REFERENCE_CUE_WORDS).
    "reference_cues": ["is", "are", "equals", "equal", "to", "as", "with", "contains", "shows", "matches"],
    # Words after an unquoted value that name what it is, not the value ("Total text") (VALUE_KIND_WORDS).
    "value_kinds": ["label", "message", "text", "value", "word", "words"],
    # Words joining an action to its element ("hover over", "scroll to") (ACTION_FILLER_WORDS).
    "action_fillers": ["at", "into", "on", "onto", "over", "to"],

    # locator_agent.py
    # Words naming the action or a generic control kind, not the target (TARGET_NOISE_WORDS).
    "target_noise": ["check", "clear", "drag", "enter", "fill", "focus", "hit", "hover", "mouse", "over", "press",
                     "scroll", "tick", "type", "uncheck", "untick", "upload",
                     "area", "banner", "box", "checkbox", "control", "dropdown", "element", "field", "file",
                     "heading", "icon", "image", "input", "key", "label", "link", "list", "menu", "option", "page",
                     "radio", "switch", "tab", "text", "textbox",
                     "into", "it", "until", "value", "with"],
    # A step about the page itself: words naming a page (PAGE_KIND_WORDS), a page's property and which one it is
    # (PAGE_PROPERTY_WORDS), the browser around it (PAGE_CONTEXT_WORDS).
    "page_kinds": ["app", "application", "page", "portal", "screen", "site", "view", "website", "webpage"],
    "page_properties": {"title": ["title"], "url": ["url", "address"]},
    "page_context": ["browser", "current", "web", "tab"],
    # How a property is compared with the value ("the URL contains ...") (COMPARISON_WORDS).
    "comparison": ["begins", "contain", "contains", "end", "ends", "equal", "equals", "has", "have", "include",
                   "includes", "match", "matches", "show", "shows", "start", "starts"],
    # Words saying a page arrives, not which page (LOAD_WORDS).
    "load": ["load", "loaded", "loading", "loads", "open", "opened", "opens", "navigate", "navigated", "navigates",
             "redirect", "redirected", "redirects", "land", "landed", "lands", "reach", "reached", "reaches",
             "display", "displayed", "displays", "shown", "show", "shows", "appear", "appears", "appeared",
             "visible", "present", "user", "until", "fully", "successfully", "get", "gets", "got", "taken",
             "complete", "completely", "finish", "finished", "finishes"],
    # An element kind after the page word means an element on the page ("the login page heading")
    # (ELEMENT_KIND_WORDS).
    "element_kinds": ["banner", "box", "button", "checkbox", "dialog", "dropdown", "field", "heading", "icon",
                      "image", "label", "link", "list", "menu", "message", "option", "popup", "radio", "section",
                      "switch", "tab", "text", "textbox", "title"],
    # Words naming a list control's kind (LIST_KIND_WORDS) and one of its entries (OPTION_KIND_WORDS).
    "list_kinds": ["combo", "combobox", "down", "drop", "dropdown", "list", "listbox", "picker", "select",
                   "selector"],
    "option_kinds": ["entry", "item", "option", "options", "value"],
    # Words of a Read step saying how the value shows, not what it reads (READ_NOISE_WORDS, with the page words).
    "read_noise": ["values", "selected", "chosen", "checked", "entered", "typed", "filled"],
    # English word endings left out when comparing words ("price" / "prices" / "pricing"), in this order
    # (WORD_ENDINGS).
    "word_endings": ["ing", "ed", "es", "s", "e"],
    # Attributes naming an element for tests and forms, most specific first (IDENTITY_ATTRIBUTES).
    "identity_attributes": ["data-testid", "data-test", "data-qa", "id", "name"],
    # A place a step names that is a table (TABLE_PLACE_WORDS) or a list (LIST_PLACE_WORDS), and class words
    # showing an element sits in a table (TABLE_CLASS_WORDS; not "row": a key-value list has rows too).
    "table_places": ["table", "grid"],
    # A table row a step names by a cell's value ("in the row where Name is Ann, click Edit", "Verify the row where
    # Order is 42 shows Shipped", table_rows.py): the row's words, the words before its column, between the column
    # and the value, before what the row should show, and before the row phrase that do not name the control.
    "row_words": ["row", "record", "line", "entry"],
    "row_where_words": ["where", "whose", "with"],
    "row_is_words": ["is", "equals", "equal to", "of", "=", ":"],
    "row_shows_words": ["shows", "show", "contains", "contain", "displays", "has", "reads", "is"],
    "row_lead_words": ["in", "on", "for", "within", "inside", "of"],
    "list_places": ["list"],
    "table_classes": ["table", "grid", "datatable", "tr", "td"],
    # A place named by a container (CONTAINER_PLACE_WORDS); places of the page's own structure
    # (STRUCTURAL_PLACE_WORDS); words between a place's name and the rest of the sentence (COPULA_WORDS).
    "container_places": ["table", "grid", "section", "card", "list", "panel", "region", "area", "box"],
    # Words naming a frame ("in the payment frame"): an element inside one is around them (frame_tokens).
    "frame_places": ["frame", "iframe", "embedded"],
    "structural_places": ["header", "footer", "navigation", "nav", "menu", "dialog", "popup", "modal", "overlay",
                          "banner", "sidebar", "tab", "toolbar", "page", "form", "field", "button", "dropdown"],
    "copulas": ["is", "are", "be", "was", "were", "shown", "displayed", "visible", "present", "and", "or", "of",
                "for", "with", "the", "a", "an"],
    # Words naming a popup (POPUP_WORDS) and linking a value to its label (LINKING_WORDS).
    "popups": ["dialog", "flyout", "lightbox", "modal", "overlay", "popup", "window"],
    # Words saying a dialog asks to confirm what the step before started (discovery_rounds.confirms; a dialog
    # asking a question - its heading ends with "?" - is one too): "the confirmation dialog", "Are you sure?".
    "confirmations": ["are you sure", "confirm", "confirmation", "really"],
    "linking": ["contains", "displays", "equal", "equals", "match", "matches", "reads", "says", "shows"],

    # local_Agent.py
    # Linking words skipped when an argument is named after the keyword's object (ARGUMENT_SKIP_WORDS).
    "argument_skip": ["a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on", "over", "the",
                      "to", "with"],
    # Verbs a verification may be written with (VERIFY_VERBS).
    "verify_verbs": ["assert", "check", "confirm", "ensure", "validate", "verify"],
    # Joining words kept between two target words of a name made by code (JOINING_WORDS).
    "joining": ["and", "for", "of", "or", "to", "with"],
}


CLICKABLE_TAGS = {"a", "button", "input", "label", "option", "select", "summary"}


CLICKABLE_ROLES = {
    "button", "checkbox", "combobox", "link", "menuitem",
    "option", "radio", "switch", "tab",
}


# Controls that act when used and hold no value of their own: a button, a link, a menu item, a tab. A field
# (a text box, a list, a check box) holds a value; these do not.
ACTING_TAGS = {"a", "summary"}
ACTING_ROLES = {"link", "menuitem", "tab"}
BUTTON_INPUT_TYPES = {"button", "submit", "reset", "image"}


def is_button(element) -> bool:
    """Whether the element is a button: a button tag or role, or an input of a button type (BUTTON_INPUT_TYPES)."""

    tag = str(element.get("tag") or "").lower()
    attributes = element.get("attributes") if isinstance(element.get("attributes"), dict) else {}
    kind = str(element.get("type") or attributes.get("type") or "").lower()

    return tag == "button" or str(element.get("role") or "").lower() == "button" \
        or (tag == "input" and kind in BUTTON_INPUT_TYPES)


def is_acting_control(element) -> bool:
    """Whether the element is a control that acts when used and holds no value of its own: a button, a link,
    a menu item, a tab (ACTING_*)."""

    return is_button(element) or str(element.get("tag") or "").lower() in ACTING_TAGS \
        or str(element.get("role") or "").lower() in ACTING_ROLES


def load_json(path: str) -> Any:
    file_path = Path(path)

    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    with file_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def normalize_text(value: Any) -> str:
    if value is None:
        return ""

    text = str(value)

    text = re.sub(r"\s+", " ", text)
    text = text.strip().lower()

    return text


def tokenize_text(value: Any) -> List[str]:
    """The words of a text: runs of letters (of any script) and digits, lower case ("Café crème" -> café, crème)."""

    text = normalize_text(value)

    if not text:
        return []

    return re.findall(r"[^\W_]+", text)


def extract_test_steps(test_case: Dict[str, Any]) -> List[Dict[str, Any]]:
    steps = test_case.get("steps", [])

    if not isinstance(steps, list):
        raise ValueError("test_case.json 'steps' must be a list.")

    result = []

    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue

        entry = {
            "step": step.get("step", index),
            "action": str(step.get("action", "")).strip(),
            "description": str(
                step.get("description", "")
            ).strip(),
        }

        # Expanded test cases (expected_results.py): the step's own
        # number, and the expected result an added check came from.
        # "element" / "state": the recorded element (and page state) a
        # generated step is bound to; "route_scan": the scan of the state
        # the crawl route ran it in (its elements are in it or before it).
        for field in ("label", "derived_from", "element", "state", "route_scan"):
            if step.get(field):
                entry[field] = step[field]

        # Test data kept apart from the step text (e.g. an Excel "Test
        # Data" column): the step's value. "data_kind" / "data_example"
        # (test_data.py): its kind, and the crawled element standing for
        # it when the value itself was not crawled.
        if str(step.get("data") or "").strip():
            entry["data"] = str(step["data"]).strip()

        for field in ("data_kind", "data_example"):
            if step.get(field):
                entry[field] = step[field]

        result.append(entry)

    return result


def get_dom_name(element: Dict[str, Any]) -> str:
    return str(
        element.get("name")
        or element.get("accessible_name")
        or element.get("aria_label")
        or ""
    )


def get_dom_text(element: Dict[str, Any]) -> str:
    return str(
        element.get("text")
        or element.get("inner_text")
        or ""
    )


def get_dom_role(element: Dict[str, Any]) -> str:
    return str(element.get("role") or "")


def get_dom_tag(element: Dict[str, Any]) -> str:
    return str(
        element.get("tag")
        or element.get("tag_name")
        or ""
    )


def get_dom_selector(element: Dict[str, Any]) -> str:
    """
    Extract the actual selector string from the recorder output.

    Recorder selector may be either:

        "selector": "a[data-key='ChangeShippingCountry']"

    or:

        "selector": {
            "selector": "a[data-key='ChangeShippingCountry']",
            "kind": "data",
            "unique": True
        }

    Never return the whole selector metadata object.
    """

    # A test id or data value holding a date names one day: matched by its stable part instead (dated_values).
    return undated(_recorded_selector(element))


def _recorded_selector(element: Dict[str, Any]) -> str:
    selector = element.get("selector")

    # ---------------------------------------------
    # Selector is already a string
    # ---------------------------------------------

    if isinstance(selector, str):
        return selector.strip()

    # ---------------------------------------------
    # Selector is structured metadata
    # ---------------------------------------------

    if isinstance(selector, dict):

        value = selector.get("selector")

        if isinstance(value, str):
            return value.strip()

        # Support a few possible recorder structures.
        for key in (
            "css",
            "playwright",
            "value",
        ):
            value = selector.get(key)

            if isinstance(value, str):
                return value.strip()

    # ---------------------------------------------
    # Separate selectors object
    # ---------------------------------------------

    selectors = element.get("selectors")

    # Recorder / pruner format: a list of
    # {"selector": ..., "kind": ..., "unique": ...} entries.
    if isinstance(selectors, list):
        return choose_stable_selector(selectors)

    if isinstance(selectors, str):
        return selectors.strip()

    if isinstance(selectors, dict):

        for key in (
            "unique",
            "selector",
            "css",
            "playwright",
            "role",
            "xpath",
        ):
            value = selectors.get(key)

            if isinstance(value, str):
                return value.strip()

            # Sometimes "unique" itself may be metadata.
            if isinstance(value, dict):
                nested = value.get("selector")

                if isinstance(nested, str):
                    return nested.strip()

    # ---------------------------------------------
    # Nothing usable
    # ---------------------------------------------

    return ""


def selector_kind_rank(entry: Dict[str, Any]) -> Optional[int]:
    """
    Stability rank for one recorder selector entry, or None when the
    selector must not be emitted into Robot code.
    """

    selector = entry.get("selector")

    if not isinstance(selector, str) or not selector.strip():
        return None

    # The recorder verified uniqueness; never emit an ambiguous one.
    if entry.get("unique") is False:
        return None

    # Playwright-internal engines are not stable public selectors.
    if selector.startswith("internal:"):
        return None

    if PRIVATE_USE_PATTERN.search(selector):
        return None

    # A test id or data value holding a date is only true on that day (dated_values: the build matches its
    # stable part instead); one that reaches here exact is never emitted, nor a name, text or href holding one.
    if holds_value(selector):
        return None

    kind = str(entry.get("kind") or "").lower()

    # Exact role+name ("..."s]) is preferred over the regex form.
    if kind == "role" and selector.rstrip().endswith('"s]'):
        kind = "role-exact"

    if kind in LOW_TRUSTED_KINDS:
        return LOW_TRUSTED_RANK if low_but_stable(selector) else None

    return SELECTOR_KIND_PRIORITY.get(kind)


# Between a frame's selector and the selector of an element inside it ("iframe#pay >>> role=button[name=\"Pay\"s]"):
# the frame path every framework's runtime splits (crawler, dom_pruner, framework_publisher).
FRAME_HOP = ">>>"


def framed(element: Dict[str, Any], selector: str) -> str:
    """
    The selector through the element's frame path when the element is in a frame (element["frame"], the crawler's
    "iframe#a >>> iframe#b") and the selector does not go through one yet - one built from the element's role,
    name or text, or a table's row (GAP-06): found inside the frame, not on the page. Else the selector as it is.
    """

    frame = str((element or {}).get("frame") or "").strip()
    selector = str(selector or "")
    if not frame or not selector.strip() or FRAME_HOP in selector:
        return selector
    return f"{frame} {FRAME_HOP} {selector}"


def scoped_in(scope: str, selector: str) -> str:
    """The selector searched inside scope ("scope >> selector"), inside its frame when it is in one (GAP-06)."""

    frame, hop, inner = str(selector).rpartition(FRAME_HOP)
    if not hop:
        return f"{scope} >> {selector}"
    return f"{frame.strip()} {FRAME_HOP} {scope} >> {inner.strip()}"


def choose_stable_selector(selectors: List[Any]) -> str:
    """
    Pick the most stable usable selector from the recorder list.
    The list order is kept as the tie-breaker.
    """

    best: Optional[Tuple[int, int, str]] = None

    for position, entry in enumerate(selectors):

        entry = undated_entry(entry)        # a dated test id or data value: its stable part (dated_values)

        if isinstance(entry, str):
            entry = {"selector": entry, "kind": ""}

        if not isinstance(entry, dict):
            continue

        rank = selector_kind_rank(entry)

        # Unknown kinds are allowed, but only after all known ones.
        if rank is None:
            if entry.get("kind") or entry.get("unique") is False:
                continue

            selector = str(entry.get("selector") or "")

            if not selector or selector.startswith("internal:") or holds_value(selector):
                continue

            rank = len(SELECTOR_KIND_PRIORITY)

        candidate = (rank, position, str(entry["selector"]).strip())

        if best is None or candidate < best:
            best = candidate

    return best[2] if best else ""


def split_identifier(value: Any) -> str:
    """
    "changeYourShippingCountryLink" -> "change Your Shipping Country Link"
    "promo_popup" -> "promo popup"
    """

    text = str(value or "")
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)

    return re.sub(r"[_\-]+", " ", text)


# A value's words for comparing it with what an element shows: a number
# with its separators is one word ("1,100.00"), so "$100.00" is not
# found in "$1,100.00"; letters of any script are words.
VALUE_WORD_PATTERN = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")
# Only a decimal part of zeros: the last separator followed by one or two
# zeros. A group of three digits after a separator is a thousands group
# ("5,000" is five thousand, not "5").
ZERO_DECIMALS = re.compile(r"[.,]0{1,2}$")
# A minus sign: the hyphen-minus or the minus sign.
MINUS_SIGNS = "-−"
# An amount's decimal part as an accounting negative writes it ("(100.00)").
CENT_DECIMALS = re.compile(r"[.,]\d{2}$")


def is_currency(char: str) -> bool:
    return unicodedata.category(char) == "Sc"


def is_negative_amount(text: str, start: int, end: int) -> bool:
    """
    Whether the number at text[start:end] is negative: a minus right
    before its digits or its currency symbol ("-$100.00", "$-100.00",
    "-5") that starts a word (after a space, an opening bracket or
    nothing; "5-3", "2024-01-05", "***-6789" are no signs); or an amount
    in parentheses, with a currency symbol or two decimals ("($100.00)",
    "(100.00)"; "(3)" is a count).
    """

    sign = start

    while sign > 0 and (is_currency(text[sign - 1]) or text[sign - 1] in MINUS_SIGNS):
        sign -= 1

    run = text[sign:start]

    if any(char in MINUS_SIGNS for char in run) and (
            sign == 0 or text[sign - 1].isspace() or unicodedata.category(text[sign - 1]) == "Ps"):
        return True

    after = end

    while after < len(text) and is_currency(text[after]):
        after += 1

    return (sign > 0 and text[sign - 1] == "(" and after < len(text) and text[after] == ")"
            and not any(char in MINUS_SIGNS for char in run)
            and (any(map(is_currency, run + text[end:after])) or bool(CENT_DECIMALS.search(text[start:end]))))


def value_words(value: Any) -> List[str]:
    """
    A value's words: numbers with their separators, a negative amount
    with a leading minus ("-$100.00" and "($100.00)" -> "-100.00"), and
    runs of letters of any script.
    """

    text = normalize_text(value)

    return [
        "-" + match.group() if match.group()[:1].isdigit() and is_negative_amount(text, *match.span()) else match.group()
        for match in VALUE_WORD_PATTERN.finditer(text)
    ]


def is_number_word(word: str) -> bool:
    """Whether a value word is a number ("100.00", "-5")."""

    return word.lstrip("-")[:1].isdigit()


def same_value_word(wanted: str, shown: str) -> bool:
    """
    One word of a value: equal, or the same amount written with zero
    decimals ("5" and "5.00"). A negative amount is never a positive one
    ("-100.00" and "100.00").
    """

    if wanted == shown:
        return True

    if is_number_word(wanted) and is_number_word(shown) and wanted[:1].isdigit() == shown[:1].isdigit():
        return ZERO_DECIMALS.sub("", wanted) == ZERO_DECIMALS.sub("", shown)

    return False


def has_value_words(wanted: List[str], shown: List[str]) -> bool:
    """Whether the value's words stand whole, in their order and next to each other, among the shown words."""

    return any(
        all(same_value_word(w, s) for w, s in zip(wanted, shown[start:start + len(wanted)]))
        for start in range(len(shown) - len(wanted) + 1)
    )


def shows_value(value: Any, element: Dict[str, Any], numbers: bool = True) -> bool:
    """
    Whether the element shows the value: its words, in their order and
    next to each other, in the element's name or text (or both read
    together). numbers=False leaves the numbers out on both sides (a
    list control showing the value's words with other numbers).
    """

    def words(text):
        found = value_words(text)
        return found if numbers else [w for w in found if not is_number_word(w)]

    wanted = words(value)

    if not wanted:
        return True

    name, text = get_dom_name(element), get_dom_text(element)

    return any(has_value_words(wanted, words(source)) for source in (text, name, f"{name} {text}"))


# A list control: its text is its options; one of them is chosen in it.
LIST_CONTROL_ROLES = {"combobox", "listbox"}
LIST_POPUPS = {"listbox", "true"}


def is_list_control(element: Dict[str, Any]) -> bool:
    attributes = element.get("attributes") or {}

    if not isinstance(attributes, dict):
        attributes = {}

    return (
        str(element.get("tag") or "").lower() == "select"
        or str(element.get("role") or "").lower() in LIST_CONTROL_ROLES
        or str(attributes.get("aria-haspopup") or "").lower() in LIST_POPUPS
    )


def element_text_tokens(element: Dict[str, Any]) -> set:
    """
    Tokens of what the user actually sees / hears for the element.
    """

    return set(
        tokenize_text(
            get_dom_name(element) + " " + get_dom_text(element)
        )
    )


# What an element shows, for comparing with a step's words: the fields
# read together, lower case, single spaces. One builder; the callers
# differ only in the fields they read (ARC-14).
SHOWN_FIELDS = ("text", "accessible_name", "title")


def element_shown_text(element: Dict[str, Any], fields=SHOWN_FIELDS, dom=False, section=False) -> str:
    """
    The element's fields read together and normalised. dom: its name and
    text (get_dom_name / get_dom_text, with their fallbacks) first;
    section: then the label and heading of the section it is in.
    """

    parts = [get_dom_name(element), get_dom_text(element)] if dom else []
    parts += [str(element.get(field) or "") for field in fields]

    if section:
        info = element.get("section") or {}
        if isinstance(info, dict):
            parts += [str(info.get("label") or ""), str(info.get("heading") or "")]

    return normalize_text(" ".join(parts))


def first_field(element: Dict[str, Any], fields) -> Any:
    """The first of the fields the element has a value for, else ""."""

    for field in fields:
        if element.get(field):
            return element[field]

    return ""


# ============================================================
# The local model (Ollama): one request shape for every client
# ============================================================
#
# The clients (locator_agent.QwenClient, local_Agent.call_llm) keep
# their own constants (the portal reads them from each file) and pass
# them here; their differences - num_predict, keep_alive, the answer
# room kept - are parameters (ARC-14).

def retry_options(attempt: int, retry_temperature: float) -> Tuple[float, int]:
    """(temperature, seed) of an attempt: the first at temperature 0, a retry warmer, each with its own seed."""

    return (0 if attempt == 1 else retry_temperature), attempt - 1


def ollama_request(model, prompt, schema, temperature, seed, num_ctx, num_predict=None, keep_alive=None):
    """The body of one /api/generate call."""

    body = {"model": model, "prompt": prompt, "stream": False, "format": schema}

    if keep_alive is not None:
        body["keep_alive"] = keep_alive

    options = {"temperature": temperature, "seed": seed, "num_ctx": num_ctx}

    if num_predict is not None:
        options["num_predict"] = num_predict

    body["options"] = options

    return body


def ollama_post(post, url, body, timeout):
    """One call (post: requests.post or a session's post); its JSON result. Raises on an HTTP error."""

    response = post(url, json=body, timeout=timeout)
    response.raise_for_status()

    return response.json()


def ollama_unload(post, url, model, timeout):
    """Unloads the model, and with it any cache another prompt left."""

    post(url, json={"model": model, "keep_alive": 0}, timeout=timeout).raise_for_status()


def prompt_overflow(result: Dict[str, Any], num_ctx: int, reserve: int) -> int:
    """
    The prompt's evaluated tokens when they leave under `reserve` of
    num_ctx for the answer, else 0: Ollama silently drops the start of a
    longer prompt.
    """

    evaluated = result.get("prompt_eval_count")

    return evaluated if evaluated and evaluated >= num_ctx - reserve else 0


# scan_merger.py tells apart same-named elements of different scans
# with "@<scan>[.<n>]" ("womenLink@7"): a scan number, not a word of the
# element ("Click 7" must not match every link of scan 7).
# ============================================================
# Local secrets: the agent's .env file
# ============================================================
#
# agent/.env (git-ignored) holds values a run reads from the
# environment - <APP>_LOGINPASSWORD=... for a recording's sign-in
# (recording_reader.py), <APP>_<ROLE>_PASSWORD for the Robot tests:
#     NAME=value        one per line; # starts a comment line;
#                       "quoted" or 'quoted' values keep their spaces
# A variable already set in the environment is kept (the file only fills
# in). A .env that git does not ignore is not read (it would be committed).



def in_git_work_tree(path):
    """Whether a .git folder (or file, in a linked worktree) is above the file: without one, git has nothing to say
    about it, so no git process is started (SEC-115: an installed copy, a zip or a container, runs without git)."""
    return any((parent / ".git").exists() for parent in Path(path).resolve().parents)


_WINDOWS = os.name == "nt"
_WARNED_READABLE = set()   # files already warned about in this process
_ICACLS_GROUPS = re.compile(r"(?:^|[\\\s])(Everyone|Users|Authenticated Users):(.*)$", re.IGNORECASE)
_ICACLS_READ = {"R", "RX", "F", "M", "RD", "GR", "GA"}


def _readable_by_others(path):
    """True when other users can read the file (POSIX: group or world read bit; Windows: best effort from icacls,
    Everyone / Users / Authenticated Users with read rights). False when not, or when it cannot be told."""
    import subprocess
    if not _WINDOWS:
        return bool(os.stat(path).st_mode & 0o044)
    try:
        listing = subprocess.run(["icacls", str(path)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for line in listing.splitlines():
        match = _ICACLS_GROUPS.search(line.strip())
        if match and "(DENY)" not in match.group(2).upper():
            if _ICACLS_READ & set(re.findall(r"\(([A-Z,]+)\)", match.group(2).upper())):
                return True
    return False


def warn_secrets_file_readable(path, stream=None):
    """SEC-115: with no git to check the file (in_git_work_tree is False), one plain warning, once per file per
    process, when other users can read a secrets file. Never refuses, never prints a value."""
    key = str(Path(path).resolve())
    if key in _WARNED_READABLE or in_git_work_tree(path):
        return
    try:
        if not _readable_by_others(path):
            return
    except OSError:
        return
    _WARNED_READABLE.add(key)
    print(f"WARNING: {path} holds secrets and other users of this computer can read it: restrict it to your own "
          f"account (chmod 600 on Linux/macOS; on Windows remove Everyone, Users and Authenticated Users).",
          file=stream or sys.stderr)


def load_env_file(path=None, environ=None):
    """
    Sets the .env file's variables that the environment does not have.
    Returns the names set. No file: nothing. A file git tracks (not
    ignored): ValueError, nothing set.
    """

    import subprocess

    path = Path(path) if path else state_home.env_file()      # agent/.env, or the installation home (DEC-41)
    environ = os.environ if environ is None else environ
    if not path.exists():
        return []
    try:
        ignored = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=str(path.parent),
                                 capture_output=True, timeout=10).returncode if in_git_work_tree(path) else None
    except (OSError, subprocess.SubprocessError):
        ignored = None
    if ignored is None:
        warn_secrets_file_readable(path)
    if ignored == 1:
        raise ValueError(f"{path} is not git-ignored: add .env to .gitignore before putting secrets in it")
    names = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if name.lower().startswith("export "):
            name = name[len("export "):].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and value and name not in environ:
            environ[name] = value
            names.append(name)
    return names


# The Robot framework the agents write to (its Apps/, Resources/,
# Libraries/): the environment variable QE_FRAMEWORK_DIR when it is set
# (the platform sets it to its active framework, so a build publishes
# there and nowhere else); else agent/framework.json
# {"framework_dir": "..\\ECommerce-Framework"}, relative to the folder
# holding agent/; without it, that folder (the agents and the framework in
# one repository).
FRAMEWORK_ENV = "QE_FRAMEWORK_DIR"
# A framework's own publish layout, over framework.json's "publish":
# <framework>/.agent/publish.json {"tests": "Tests/DemoShop", ...}.
OWN_LAYOUT_FILE = Path(".agent") / "publish.json"


def framework_dir(config_file=None):
    """The framework folder the agents write to (QE_FRAMEWORK_DIR, else the installation's framework.json)."""

    chosen = os.environ.get(FRAMEWORK_ENV, "").strip()
    if chosen:
        return Path(chosen).resolve()
    config_file = config_file or state_home.framework_file()
    home = state_home.config_base(config_file)    # the folder holding agent/ (also for the installation home's copy)
    try:
        folder = json.loads(Path(config_file).read_text(encoding="utf-8")).get("framework_dir")
    except (OSError, ValueError):
        folder = None
    return (home / folder).resolve() if folder else home


def publish_layout(config_file=None, root=None):
    """
    The publish layout of the framework the agents write to (root: another
    framework's folder - the one a build is about to publish into): framework.json's
    "publish", with the framework's own .agent/publish.json over it; else, when
    the tests folder it names is not in that framework, the framework's only
    sub-folder of that parent (Tests/DemoShop where framework.json says
    Tests/ECommerce). None when framework.json has no "publish" (agent/output
    is written).
    """
    config_file = config_file or state_home.framework_file()
    try:
        layout = json.loads(Path(config_file).read_text(encoding="utf-8")).get("publish") or None
    except (OSError, ValueError):
        layout = None
    if not layout:
        return None
    root = Path(root) if root else framework_dir(config_file)
    layout = dict(layout)
    try:
        layout.update(json.loads((root / OWN_LAYOUT_FILE).read_text(encoding="utf-8")) or {})
        return layout
    except (OSError, ValueError):
        pass
    tests = Path(layout.get("tests") or "tests")
    parent = root / tests.parent
    if tests.parent != Path(".") and not (root / tests).is_dir() and parent.is_dir():
        folders = [f for f in parent.iterdir() if f.is_dir() and not f.name.startswith((".", "_"))]
        if len(folders) == 1:
            layout["tests"] = (tests.parent / folders[0].name).as_posix()
    return layout


# The controls the crawl closed popups with, per test (generated/<test>/) and
# per framework application (Apps/<app>/).
POPUPS_FILE = "popup_controls.json"

MERGE_SUFFIX = re.compile(r"@\d+(?:\.\d+)?$")


def element_evidence_tokens(element: Dict[str, Any]) -> set:
    """
    Visible tokens plus recorder key and id tokens.
    """

    attributes = element.get("attributes")
    element_id = (
        attributes.get("id", "")
        if isinstance(attributes, dict)
        else ""
    )

    return element_text_tokens(element) | set(
        tokenize_text(
            split_identifier(MERGE_SUFFIX.sub("", str(element.get("key") or "")))
            + " "
            + split_identifier(element_id)
            + " "
            + str(element.get("title") or "")
            + " "
            + str(element.get("placeholder") or "")
        )
    )


def meaningful_tokens(value: Any) -> set:
    return {
        token
        for token in tokenize_text(value)
        if token not in STOPWORDS
    }


# A quoted phrase of a step: "...", “...”, or '...' / ‘...’ standing as
# words of their own (an apostrophe inside a word - "user's" - quotes
# nothing).
QUOTED_PATTERN = re.compile(
    r'"([^"]+)"|“([^”]+)”'
    r"|(?:^|(?<=\s))'([^']+)'(?=[\s.,;:!?]|$)"
    r"|(?:^|(?<=\s))‘([^’]+)’(?=[\s.,;:!?]|$)"
)


def quoted_phrase(match: "re.Match") -> str:
    """The phrase a QUOTED_PATTERN match quotes, without its quotes."""

    return next((group for group in match.groups() if group), "").strip()


def extract_quoted_phrases(description: str) -> List[str]:
    phrases = []

    for match in QUOTED_PATTERN.finditer(description or ""):
        phrase = quoted_phrase(match)

        if phrase:
            phrases.append(phrase)

    return phrases


def extract_expected_value(
    description: str,
    action: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> str:
    """
    The value a SELECT / VERIFY step is about.

    Priority:
    1. Capability-plan arguments for this step
    2. Quoted text in the step description
    3. Trailing "is / changes to / equals ... X" phrasing
    """

    action = action.upper().strip()

    if action not in {"SELECT", "VERIFY"}:
        return ""

    if isinstance(arguments, dict):
        for value in arguments.values():
            if isinstance(value, (str, int, float)) and str(value).strip():
                return str(value).strip()

    quoted = extract_quoted_phrases(description)

    if quoted:
        return quoted[0]

    if not RULE_STEP_PHRASES:
        return ""

    match = re.search(
        r"\b(?:is|are|equals?|changes?\s+to|shows?|displays?|contains?|ha(?:ve|s))"
        r"\s+(.+?)\.?$",
        description.strip(),
        flags=re.IGNORECASE,
    )

    if match:
        return trim_value(match.group(1))

    return ""


# A value read by an earlier Read step: "Verify that the bag total is
# the price read in step 4", "Enter the order number read at step 9 in
# the search field". The value is that step's variable at run time.
READ_REFERENCE_PATTERN = re.compile(
    r"\b(?:the\s+)?(?:[\w&'-]+\s+){0,2}?read\s+(?:in|at|from|on)\s+step\s+(\d+(?:\.\d+)?)\b",
    flags=re.IGNORECASE,
)

# Words a reference phrase may start with that belong to the sentence:
# REFERENCE_CUE_WORDS (LANGUAGE_WORDS "reference_cues").


def read_reference(description: str) -> Optional[Dict[str, str]]:
    """
    {"phrase", "step"} of a value the step takes from an earlier Read
    step ("the price read in step 4" -> step "4"), or None (always
    with RULE_STEP_PHRASES off).
    """

    if not RULE_STEP_PHRASES:
        return None

    match = READ_REFERENCE_PATTERN.search(description or "")

    if not match:
        return None

    words = match.group(0).split()

    while words and words[0].lower() in REFERENCE_CUE_WORDS:
        words.pop(0)

    return {"phrase": " ".join(words), "step": match.group(1)}


# Words after an unquoted value that name what it is, not the value
# ("Total text", "Welcome message"): VALUE_KIND_WORDS (LANGUAGE_WORDS
# "value_kinds").


def trim_value(value: str) -> str:
    """
    An unquoted value without a trailing place ("... in the page") or
    kind word ("... text"): "INDIA/INR text in the page" -> "INDIA/INR".
    """

    value = split_place(value)[0].strip()
    words = value.split()

    while len(words) > 1 and words[-1].lower().strip(".,") in VALUE_KIND_WORDS:
        words.pop()

    while len(words) > 1 and words[0].lower() in {"a", "an", "the"}:
        words.pop(0)

    return " ".join(words).strip(" .,")


def extract_target(description: str, action: str) -> str:
    """
    Convert the natural-language step into the important target.

    This is intentionally generic and conservative. With RULE_STEP_PHRASES
    off, the step as written.
    """

    text = description.strip()

    if not text or not RULE_STEP_PHRASES:
        return text

    patterns = [
        r'click\s+on\s+(.+?)(?:\.)?$',
        r'click\s+(.+?)(?:\.)?$',
        r'select\s+"([^"]+)"',
        r'select\s+\'([^\']+)\'',
        r'select\s+(.+?)(?:\s+from\s+the\s+.+)?(?:\.)?$',
        r'wait\s+for\s+(?:the\s+)?(.+?)(?:\s+to\s+appear)?(?:\.)?$',
        r'verify\s+that\s+(?:the\s+)?(.+?)(?:\.)?$',
    ]

    for pattern in patterns:
        match = re.search(
            pattern,
            text,
            flags=re.IGNORECASE,
        )

        if match:
            target = match.group(1).strip()

            # Remove common surrounding wording.
            target = re.sub(
                r"^the\s+",
                "",
                target,
                flags=re.IGNORECASE,
            )

            return target.strip()

    return text


def is_clickable(element: Dict[str, Any]) -> bool:
    return (
        get_dom_tag(element).lower() in CLICKABLE_TAGS
        or get_dom_role(element).lower() in CLICKABLE_ROLES
    )


# What the scanner records as an element a user acts on besides a link or a control by tag or role (scan_page
# profile.js INTERACTIVE): a click handler, a place in the tab order, an editable area - a custom control.
CUSTOM_CONTROL_ATTRIBUTES = {"onclick": None, "tabindex": "0", "contenteditable": None}


def custom_control(element: Dict[str, Any]) -> bool:
    """Whether the scan marks an element (a scan's or a cleaned one) clickable as a custom control: no link and no
    control by its tag or role (is_clickable), but a click handler, a place in the tab order or an editable area
    (CUSTOM_CONTROL_ATTRIBUTES) - never plain text the text pass added (NEW-137)."""

    if not isinstance(element, dict) or element.get("textPass") or element.get("text_pass"):
        return False
    attributes = element.get("attributes") or {}
    if element.get("href") or attributes.get("href") or is_clickable(element):
        return False
    return any(name in attributes and (value is None or str(attributes[name]).strip() == value)
               for name, value in CUSTOM_CONTROL_ATTRIBUTES.items())


def takes_click(element: Dict[str, Any]) -> bool:
    """A Click step's element: a link or a control by its tag or role, or a custom control the scan marks
    clickable - the one rule the route, Find elements' check and the gate use (NEW-174)."""

    return is_clickable(element) or custom_control(element)


def evaluate_step_evidence(
    step: Dict[str, Any],
    element: Dict[str, Any],
) -> Tuple[bool, str]:
    """
    Generic check that an element really represents the step,
    whichever source proposed it (locator plan, ranking, or Qwen).

    Returns (accepted, reason).
    """

    action = str(step.get("action", "")).strip().upper()
    description = str(step.get("description", "")).strip()
    expected_value = str(step.get("expected_value") or "").strip()

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    if action in {"CLICK", "SAVE"} and not takes_click(element):
        return False, "element is not clickable"

    # SELECT / VERIFY: the requested value itself must be visible
    # on the element, its words in their order and its numbers whole
    # ("$100.00" is not shown by "$1,100.00"). Recorder keys are not
    # evidence of a value.
    if action in {"SELECT", "VERIFY"} and expected_value:

        if not value_words(expected_value) or shows_value(expected_value, element):
            return True, f"element shows requested value '{expected_value}'"

        # A Select's option with numbers in it (an order's last digits, its total) is data that changes:
        # the list control showing the same words with other numbers is the one; the option itself is chosen
        # at run time. Another option with other numbers is another option. A Verify's value stays exact.
        if action == "SELECT" and is_list_control(element) and shows_value(expected_value, element, numbers=False):
            return True, f"list control showing the words of '{expected_value}' with other numbers"

        return (
            False,
            f"requested value '{expected_value}' "
            "is not present on the element",
        )

    element_text = normalize_text(
        get_dom_name(element) + " " + get_dom_text(element)
    )

    quoted = extract_quoted_phrases(description)

    if quoted and all(
        normalize_text(phrase) in element_text
        for phrase in quoted
    ):
        return True, "element contains the quoted step text"

    target_tokens = meaningful_tokens(
        extract_target(description, action)
    )

    if not target_tokens:
        return False, "step has no identifiable target"

    coverage = len(
        target_tokens & element_evidence_tokens(element)
    ) / len(target_tokens)

    if coverage >= TARGET_COVERAGE:
        return True, f"target token coverage {coverage:.0%}"

    located, reason = evaluate_located_target(description, action, element)

    if located:
        return True, reason

    named = identifier_attribute(extract_target(description, action), element)

    if named:
        return True, f"named by its {named} attribute"

    return False, f"target token coverage only {coverage:.0%}"


# A step may name an element by an identifier of its own, written as
# one word joined by - or _ ("Click on submit-shipping": the shipping
# form's Save & Continue, value="submit-shipping") - the way to tell
# apart buttons whose text is the same on several pages. Only the whole
# identifier counts, never a plain word ("Submit" is no name="submit").
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z][\w]*(?:[-_][\w]+)+$")
IDENTIFIER_ATTRIBUTES = ("id", "name", "value")


def identifier_attribute(target: str, element: Dict[str, Any]) -> str:
    """
    The attribute (id, name, value, data-*, class) of the element equal
    to the step's target when the target is an identifier; "" else.
    """

    target = str(target or "").strip().strip("\"'").lower()

    if not IDENTIFIER_PATTERN.match(target):
        return ""

    attributes = element.get("attributes")
    attributes = attributes if isinstance(attributes, dict) else {}

    for name, value in attributes.items():
        if name not in IDENTIFIER_ATTRIBUTES and not name.startswith("data-"):
            continue

        if str(value or "").strip().lower() == target:
            return name

    if target in str(attributes.get("class") or "").lower().split():
        return "class"

    return ""


# A trailing place phrase names where the element is, not the element:
#   location: "in / inside / within / on / under / from the <container>"
#             ("Click the x (close) button in the popup overlay")
#   relation: "next to / near / beside / above / below / left of /
#             right of <neighbour>" ("Click the "close" button next to
#             "JOIN OUR FAMILY"")
# The words after it are matched against the element's surroundings
# (section, parent box, nearby text), not the element.
PLACE_PATTERN = re.compile(
    r"\s+(?:"
    r"(?:in|inside|within|on|under|from)\s+(?:the|a|an|this|that)"
    r"|next\s+to|near(?:\s+to)?|beside|adjacent\s+to|above|below|beneath"
    r"|underneath|(?:to\s+the\s+)?(?:left|right)\s+of"
    r")\s+",
    flags=re.IGNORECASE,
)


def place_matches(description: str) -> list:
    """The place phrases (PLACE_PATTERN matches) of a step; none with RULE_PLACE_PHRASES off."""

    if not RULE_PLACE_PHRASES:
        return []
    return list(PLACE_PATTERN.finditer(description or ""))


def split_place(description: str) -> Tuple[str, str]:
    """
    (element part, place part) of a step at its last place phrase, or
    (description, "") without one.
    """

    matches = place_matches(description)

    if not matches:
        return description or "", ""

    split = matches[-1]

    return description[:split.start()], description[split.end():]

# Words joining an action to its element ("hover over", "scroll to"):
# ACTION_FILLER_WORDS (LANGUAGE_WORDS "action_fillers").

# Page-wide containers: their classes describe the page, not the
# element's surroundings.
PAGE_CONTAINER_TAGS = {"body", "html"}


def element_context_tokens(element: Dict[str, Any]) -> set:
    """
    Tokens of where the element sits: its section (label / heading),
    parent and grandparent (id, classes; not <body> / <html>), and the
    text near it.
    """

    parts = []
    section = element.get("section") or {}

    if isinstance(section, dict):
        parts += [str(section.get("label") or ""), str(section.get("heading") or "")]

    for container in ("parent", "grandparent"):
        info = element.get(container) or {}

        if not isinstance(info, dict) or str(info.get("tag") or "").lower() in PAGE_CONTAINER_TAGS:
            continue

        parts.append(split_identifier(info.get("id") or ""))
        parts += [split_identifier(name) for name in info.get("classes") or []]

    parts.append(str(element.get("nearby_text") or ""))

    return set(tokenize_text(" ".join(parts))) | frame_tokens(element)


def frame_tokens(element: Dict[str, Any]) -> set:
    """
    Words of the frame an element is in (GAP-06): its frame path's names ("iframe#card" -> card), its address's path
    and the words naming a frame (LANGUAGE_WORDS frame_places): "the Pay button in the card frame" is told from the
    page's own Pay by them. Empty on the page itself.
    """

    frame = str(element.get("frame") or "")
    if not frame:
        return set()
    from urllib.parse import urlparse
    path = urlparse(str(element.get("frame_url") or "")).path
    words = set(tokenize_text(f"{split_identifier(frame)} {split_identifier(path)}"))
    return (words - {"html", "htm"}) | FRAME_PLACE_WORDS


def evaluate_located_target(
    description: str,
    action: str,
    element: Dict[str, Any],
) -> Tuple[bool, str]:
    """
    Fallback when the step's words do not match the element itself:
    the step may name the element plus its place (split_place). The
    element words must match the element (60%) - a quoted label in
    them must be on it - and the place words its surroundings (half of
    them). Single letters ("x" for a close icon) name no element and
    are left out.
    """

    element_part, place_part = split_place(description)

    if not place_part:
        return False, ""

    element_text = normalize_text(get_dom_name(element) + " " + get_dom_text(element))

    for phrase in extract_quoted_phrases(element_part):
        if normalize_text(phrase) not in element_text:
            return False, ""

    # The step's own action words ("Hover over", "Scroll to") are not
    # the element's name.
    action_words = set(tokenize_text(action)) | ACTION_FILLER_WORDS

    element_words = {
        token for token in meaningful_tokens(extract_target(element_part, action))
        if len(token) > 1 and token not in action_words
    }
    place_words = {token for token in meaningful_tokens(place_part) if len(token) > 1}

    if not element_words or not place_words:
        return False, ""

    element_coverage = len(element_words & element_evidence_tokens(element)) / len(element_words)
    place_coverage = len(
        place_words & (element_context_tokens(element) | element_evidence_tokens(element))
    ) / len(place_words)

    if element_coverage >= TARGET_COVERAGE and place_coverage >= 0.5:
        return True, (
            f"target coverage {element_coverage:.0%}, "
            f"its place ({', '.join(sorted(place_words))}) {place_coverage:.0%}"
        )

    return False, ""


def build_step_capability_map(
    capability_plan: Any,
) -> Dict[int, Dict[str, Any]]:
    """
    source_step -> {"capability": name, "arguments": {...}}
    """

    result: Dict[int, Dict[str, Any]] = {}

    if not isinstance(capability_plan, dict):
        return result

    for mapping in capability_plan.get("test_mapping", []) or []:

        if not isinstance(mapping, dict):
            continue

        try:
            step_number = int(mapping.get("source_step"))
        except (TypeError, ValueError):
            continue

        arguments = mapping.get("arguments")

        result[step_number] = {
            "capability": str(mapping.get("capability") or "").strip(),
            "arguments": arguments if isinstance(arguments, dict) else {},
        }

    return result


# ============================================================
# Overrides from the QE platform
# ============================================================

# Names a JSON file {"<script file name>": {"CONSTANT": value}} written by
# the QE platform (agent/intelligence, Administration > Agent
# configuration). Without the variable nothing changes.
OVERRIDES_ENV = "QE_AGENT_OVERRIDES"


def settings_extension(file_name: str) -> Dict[str, Any]:
    """The platform settings' entry for a data file ({"action_catalog.json": {...}}): what a project adds to its
    word lists, in any language. {} without settings or without an entry."""

    path = os.environ.get(OVERRIDES_ENV)
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"overrides: {path} not read ({exc}); built-in words used")
        return {}
    wanted = data.get(file_name) if isinstance(data, dict) else None
    return wanted if isinstance(wanted, dict) else {}


def extended(base: Any, extra: Any) -> Any:
    """base (a data file's JSON) with extra's words added: a list in extra at the place of a list in base adds its
    new entries after base's; a place base does not have, or a value of another type, is ignored. The defaults
    are never removed or changed."""

    if isinstance(base, dict) and isinstance(extra, dict):
        return {key: extended(value, extra[key]) if key in extra else value for key, value in base.items()}
    if isinstance(base, list) and isinstance(extra, list):
        return base + [item for item in extra if isinstance(item, (str, dict)) and item not in base]
    return base


def overrides_for(file_names, current):
    """The settings of one script: {name: value} for every name in `current` (its built-in value), each replaced by
    the platform's value (QE_AGENT_OVERRIDES) when there is one.

    file_names is the script's file name (or several: a later one wins). Only the names in `current` can be set,
    and only by a value of the same type (an int may replace a float); unknown names and wrong types are ignored
    with a line on stdout. Nothing is written into the script's globals: the script assigns what it reads from the
    result. Calling it again later is harmless."""
    result = dict(current)
    path = os.environ.get(OVERRIDES_ENV)
    if not path:
        return result
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"overrides: {path} not read ({exc}); built-in values used")
        return result
    for file_name in ((file_names,) if isinstance(file_names, str) else tuple(file_names)):
        wanted = data.get(file_name) if isinstance(data, dict) else None
        if not isinstance(wanted, dict):
            continue
        changed = {}
        for name, value in wanted.items():
            if name not in current:
                continue
            was = result[name]
            if isinstance(was, float) and type(value) is int:
                value = float(value)
            if type(value) is not type(was):
                print(f"overrides: {file_name} {name} ignored "
                      f"(expected {type(was).__name__}, got {type(value).__name__})")
                continue
            if value != was:
                result[name] = value
                changed[name] = value
        if changed:
            print(f"overrides: {file_name} " + ", ".join(f"{k}={v!r}" for k, v in changed.items()))
    return result


def apply_overrides(namespace, file_name):
    """Replace a namespace's names with the platform's values (overrides_for); returns {name: value} of what
    changed. Kept for a caller that holds a plain dict; the pipeline's scripts use overrides_for."""
    values = overrides_for(file_name, namespace)
    changed = {name: value for name, value in values.items() if value != namespace[name]}
    namespace.update(changed)
    return changed


# ============================================================
# Language words, with what the project adds (LANGUAGE_WORDS)
# ============================================================

def with_project_words(defaults, extension=None):
    """The language words with a project's own added after the defaults (extension: the settings' "action_catalog.json"
    entry's "step_words"; read from the settings when not given). A default is never removed or changed."""

    if extension is None:
        extension = settings_extension("action_catalog.json").get("step_words")
    return extended(defaults, extension if isinstance(extension, dict) else {})


LANGUAGE_WORDS = with_project_words(LANGUAGE_WORDS)


def language_list(name: str) -> tuple:
    """One list of LANGUAGE_WORDS, in its order, each entry in lower case with single spaces."""

    return tuple(dict.fromkeys(" ".join(str(word).lower().split()) for word in LANGUAGE_WORDS[name]))


def language_words(name: str) -> set:
    """One list of LANGUAGE_WORDS as a set."""

    return set(language_list(name))


STOPWORDS = language_words("stopwords")
FRAME_PLACE_WORDS = language_words("frame_places")
STATEMENT_WORDS = language_words("statement_words")
REFERENCE_CUE_WORDS = language_words("reference_cues")
VALUE_KIND_WORDS = language_words("value_kinds")
ACTION_FILLER_WORDS = language_words("action_fillers")


# The rule switches above, as the settings set them (only these: the rest of this file is not a setting).
_RULE_SWITCHES = overrides_for("qe_common.py", {"RULE_PLACE_PHRASES": RULE_PLACE_PHRASES,
                                                "RULE_STEP_PHRASES": RULE_STEP_PHRASES})
RULE_PLACE_PHRASES = _RULE_SWITCHES["RULE_PLACE_PHRASES"]
RULE_STEP_PHRASES = _RULE_SWITCHES["RULE_STEP_PHRASES"]
