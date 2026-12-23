"""The actions a step can mean: the action catalog, synonyms and the word lists that classify them."""

import json
from pathlib import Path
import state_home
from qe_common import overrides_for
from qe_common import meaningful_tokens, extended, settings_extension, tokenize_text
from qe_common import LANGUAGE_WORDS, language_words


# ------------------------------------------------------------
# Action catalog: agent/src/action_catalog.json (also the reference for
# writing test cases). Test-case action words map to one action type
# aligned with Browser library keywords.
# ------------------------------------------------------------


_FILES = {}


def catalog_file_data(path=None):
    """The catalog file's JSON (the file the installation uses, or path), the only place the file is opened: kept
    per path and modification time, read again when the file or its path changes. Read-only: callers copy what
    they change (extended() does)."""

    path = Path(path or state_home.action_catalog_file())
    stamp = (str(path), path.stat().st_mtime_ns)
    data = _FILES.get(stamp)
    if data is None:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        _FILES.clear()
        _FILES[stamp] = data
    return data


def load_action_catalog(path=None, extension=None):
    """
    The catalog's vocabulary, with what the project's settings add to
    its word lists (qe_common.settings_extension; extension: those words
    given here instead).
    """

    path = path or state_home.action_catalog_file()
    catalog = extended(catalog_file_data(path), settings_extension(Path(path).name) if extension is None else extension)

    actions = catalog["actions"]

    synonyms = {
        " ".join(word.lower().split()): action_type
        for action_type, spec in actions.items()
        for word in spec["words"]
    }

    def types_where(predicate):
        return {t for t, spec in actions.items() if predicate(spec)}

    close = catalog.get("close_controls") or {}
    typed = catalog.get("typed_values") or {}

    def phrases(key):
        return tuple(" ".join(str(w).lower().split()) for w in typed.get(key) or ())

    step_words = catalog.get("step_words") or {}
    states = catalog.get("verify_states") or {}

    def lowered(words):
        return tuple(dict.fromkeys(" ".join(str(w).lower().split()) for w in words or ()))

    def state_words(kind, spec):
        # The visible state's words are also every word saying "shown" (step_words shown_words): one list.
        words = list(spec.get("words") or ())
        if kind == "visible":
            words += step_words.get("shown_words") or []
        return lowered(words)

    def section_words(words):
        # A name instead of a list: that catalog section's "words" (a dotted name: a section inside it).
        if isinstance(words, str):
            section = catalog
            for part in words.split("."):
                section = (section or {}).get(part) if isinstance(section, dict) else None
            words = (section or {}).get("words") or () if isinstance(section, dict) else ()
        return lowered(words)

    def ways(refines):
        return [refines] if isinstance(refines, dict) else [r for r in refines or () if isinstance(r, dict)]

    refinements = [
        {
            "action": action_type,
            "of": set(way.get("actions") or ()),
            "action_words": lowered(way.get("action_words")),
            "words": section_words(way.get("words")),
            "also_words": section_words(way.get("also_words")),
            "duration": bool(way.get("duration")),
        }
        for action_type, spec in actions.items() for way in ways(spec.get("refines"))
    ]

    return {
        "synonyms": synonyms,
        "refinements": refinements,
        # What an action on something the browser shows after the step before it (an alert, a download) makes
        # ready before that step: {action: {"op", "with"}} (model_builder.armed_ops).
        "arms": {action_type: dict(spec["arms"]) for action_type, spec in actions.items()
                 if isinstance(spec.get("arms"), dict) and spec["arms"].get("op")},
        "wait_units": {" ".join(str(word).lower().split()): float(unit["seconds"])
                       for unit in (catalog.get("wait_times") or {}).get("units") or ()
                       if isinstance(unit, dict) and isinstance(unit.get("seconds"), (int, float))
                       for word in unit.get("words") or ()},
        "wait_lead_words": set(lowered((catalog.get("wait_times") or {}).get("lead_words"))),
        "wait_clause_words": set(lowered((catalog.get("wait_times") or {}).get("clause_words"))),
        "close": {
            "words": {" ".join(str(w).lower().split()) for w in close.get("words") or ()},
            "controls": {str(w).lower() for w in close.get("controls") or ()},
            "glyphs": {str(g) for g in close.get("glyphs") or ()},
        },
        "typed": {
            "field_words": phrases("field_words"),
            "label_before_words": phrases("label_before_words"),
            "description_words": set(phrases("description_words")),
        },
        "verify_phrases": tuple(catalog["verify_phrases"]["phrases"]),
        "step_words": {
            name: tuple(dict.fromkeys(" ".join(str(w).lower().split()) for w in words))
            for name, words in step_words.items() if isinstance(words, list)
        },
        "verify_states": {
            "links": tuple(" ".join(str(w).lower().split()) for w in states.get("links") or ()),
            "negations": tuple(" ".join(str(w).lower().split()) for w in states.get("negations") or ()),
            "subject_negations": lowered(states.get("subject_negations")),
            "clause_negations": lowered(states.get("clause_negations")),
            "clause_breaks": lowered(states.get("clause_breaks")),
            "lead_words": lowered(states.get("lead_words")),
            "generated": lowered(states.get("generated")),
            "states": {
                kind: {
                    "words": state_words(kind, spec),
                    "verbs": tuple(" ".join(str(w).lower().split()) for w in spec.get("verbs") or ()),
                    "opposite": spec.get("opposite") or kind,
                }
                for kind, spec in (states.get("states") or {}).items() if isinstance(spec, dict)
            },
        },
        # Actions on an element the step must name (catalog "element": "required"); a check, a wait or a read may
        # name the page instead (step_reading's reading of a step).
        "element_required": types_where(lambda spec: spec["element"] == "required") - {"VERIFY", "WAIT"} - READ_ACTIONS,
        "abstract_steps": catalog.get("abstract_steps") or {},
        "not_automatable": (catalog.get("not_automatable") or {}).get("phrases") or [],
        "no_element": types_where(lambda spec: spec["element"] == "none"),
        "no_value": types_where(lambda spec: spec.get("value") == "none"),
        "shown_value": types_where(lambda spec: str(spec.get("value")).startswith("shown")),
        "drop_words": section_words("drag_targets"),
        "optional_element": types_where(lambda spec: spec["element"] == "optional"),
        "unsupported": types_where(lambda spec: not spec["supported"]),
        "observing": types_where(lambda spec: not spec["changes_page"]),
        "entered_value": types_where(
            lambda spec: str(spec["value"]).startswith("entered")
        ),
    }


# ------------------------------------------------------------
# One cached reader of the vocabulary (NEW-293)
# ------------------------------------------------------------
# action_catalog() reads the catalog file the installation uses (state_home.action_catalog_file) when it is called,
# and again when that file or its path changes (a home set after this module was imported counts). Nothing here keeps
# a copy of the vocabulary taken at import: every name below that derives from it is a Lazy view, which asks the
# reader at each use, and every module that imports such a name gets the same view.

_CATALOGS = {}


def action_catalog():
    """The action vocabulary of the catalog file in use (load_action_catalog), kept per file path and modification
    time. The one reader: locator_*, concrete_steps and step_reading all take their words from it."""

    path = Path(state_home.action_catalog_file())
    stamp = (str(path), path.stat().st_mtime_ns)
    catalog = _CATALOGS.get(stamp)
    if catalog is None:
        catalog = load_action_catalog(path)
        _CATALOGS.clear()
        _CATALOGS[stamp] = catalog
    return catalog


def _same(other):
    return other.value() if isinstance(other, Lazy) else other


class Lazy:
    """What is derived from the current catalog (a set, a mapping, a tuple, a compiled pattern), worked out again
    when the catalog changes and used like the value itself: `in`, iteration, indexing, set operators, attributes
    (search, match, get, items ...). compute(catalog) gives the value; value() is the real object (for code that
    needs an exact type, such as str.startswith(tuple))."""

    def __init__(self, compute):
        self._compute = compute
        self._held = (None, None)

    def value(self):
        catalog = action_catalog()
        held_for, held = self._held
        if held_for is not catalog:
            held = self._compute(catalog)
            self._held = (catalog, held)
        return held

    def __getattr__(self, name):
        if name.startswith("__") or name in ("_compute", "_held"):
            raise AttributeError(name)
        return getattr(self.value(), name)

    def __contains__(self, item):
        return item in self.value()

    def __iter__(self):
        return iter(self.value())

    def __len__(self):
        return len(self.value())

    def __getitem__(self, key):
        return self.value()[key]

    def __bool__(self):
        return bool(self.value())

    def __repr__(self):
        return repr(self.value())

    def __eq__(self, other):
        return self.value() == _same(other)

    __hash__ = None

    def __and__(self, other):
        return self.value() & _same(other)

    def __rand__(self, other):
        return _same(other) & self.value()

    def __or__(self, other):
        return self.value() | _same(other)

    def __ror__(self, other):
        return _same(other) | self.value()

    def __sub__(self, other):
        return self.value() - _same(other)

    def __rsub__(self, other):
        return _same(other) - self.value()

    def __xor__(self, other):
        return self.value() ^ _same(other)

    def __rxor__(self, other):
        return _same(other) ^ self.value()

    def __le__(self, other):
        return self.value() <= _same(other)

    def __lt__(self, other):
        return self.value() < _same(other)

    def __ge__(self, other):
        return self.value() >= _same(other)

    def __gt__(self, other):
        return self.value() > _same(other)


ACTION_CATALOG = Lazy(lambda catalog: catalog)

ACTION_SYNONYMS = Lazy(lambda catalog: catalog["synonyms"])

# Close the popup / Dismiss the banner: a Click on the close control of
# what the step names (catalog "close_controls").
CLOSE_CONTROLS = Lazy(lambda catalog: catalog["close"])

# Which part of a typing step is its value and which its field's label
# (catalog "typed_values"): Type 7219 in the "Pin" field.
TYPED_VALUES = Lazy(lambda catalog: catalog["typed"])

# "Check that / whether / if ..." is a verification, not a checkbox.
VERIFY_PHRASES = Lazy(lambda catalog: catalog["verify_phrases"])

UNKNOWN_ACTION = "UNKNOWN"

# Steps that act on the application, not on an element.
NO_ELEMENT_ACTIONS = Lazy(lambda catalog: catalog["no_element"])
# Actions on no element that take no value either (Open, Go back, a wait of a time): no test data in them.
NO_VALUE_ACTIONS = Lazy(lambda catalog: catalog["no_element"] & catalog["no_value"])

# Steps whose element is optional (a key press can go to the page).
OPTIONAL_ELEMENT_ACTIONS = Lazy(lambda catalog: catalog["optional_element"])

# Steps this agent cannot resolve yet.
UNSUPPORTED_ACTIONS = Lazy(lambda catalog: catalog["unsupported"])

# Steps that only observe. Every other action, including unknown
# ones, may move the application to the next page state.
OBSERVING_ACTIONS = Lazy(lambda catalog: catalog["observing"])

# Steps whose value is data entered by the step (typed text, key,
# file), not something the element already shows.
ENTERED_VALUE_ACTIONS = Lazy(lambda catalog: catalog["entered_value"])

# Steps reading a value from the screen into a test variable ("Read
# the "price" of the product"): the value is what the run finds, so
# the step has none of its own; its quote names what is read.
READ_ACTIONS = {"READ"}

# Steps that may take a value an earlier Read step stored ("Verify that
# the bag total is the price read in step 4", "Enter the order number
# read in step 9 in the search field").
REFERENCE_ACTIONS = {"VERIFY", "INPUT"}
# Steps that may use plain text the crawler's text pass added (besides Read).
TEXT_CHECK_ACTIONS = {"VERIFY", "WAIT"}

# Words a Read step may start with ("Get the price"): not the target.
READ_WORDS = Lazy(lambda catalog: {
    token
    for word, action_type in catalog["synonyms"].items() if action_type in READ_ACTIONS
    for token in word.split()
})

# Steps checked by the existing evidence gate (unchanged behaviour).
GATE_DELEGATED_ACTIONS = {"CLICK", "SELECT", "VERIFY", "WAIT"}

NON_TEXT_INPUT_TYPES = {
    "button", "checkbox", "color", "file", "hidden", "image",
    "radio", "range", "reset", "submit",
}

EDITABLE_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}

CHECKABLE_ROLES = {
    "checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio",
}

# Words that name the action or a generic control kind, not the
# target ("Enter ... in the Email field" -> target "email",
# "Hover over the Products menu" -> target "products"). The word lists
# of this file are general language data: qe_common.LANGUAGE_WORDS,
# which a project extends in its settings.
TARGET_NOISE_WORDS = language_words("target_noise")


def step_target_words(text, without=(), values=(), adding=(), noise=True):
    """
    The words naming what a step acts on, from a text of it - one
    reading for the locate stage and the plan stage (local_Agent): its
    meaningful words less TARGET_NOISE_WORDS (noise=False keeps them),
    less each word set in without and the words of each of values, plus
    the words of each of adding (a key pressed).
    """

    words = meaningful_tokens(text)

    if noise:
        words -= TARGET_NOISE_WORDS

    for group in without:
        words -= set(group)

    for value in values:
        words -= set(tokenize_text(value))

    for value in adding:
        words |= set(tokenize_text(value))

    return words


NO_MATCH = "NO_MATCH"

# A Verify step with a value whose element was not located: the value
# is checked as visible text anywhere on the page.
PAGE_TEXT = "PAGE_TEXT"

# A Wait / Verify step about the page itself, not an element on it:
#   load  - "Wait for the Checkout page to load", "Verify the user is
#           navigated to the Login page", "Wait for the page to load"
#   title - "Verify the page title is \"...\""
#   url   - "Verify the URL contains \"/checkout\""
# Evidence: the recorded scans' page label, title and URL.
PAGE_STATE = "PAGE_STATE"
PAGE_CHECK_ACTIONS = {"WAIT", "VERIFY"}
PAGE_KIND_WORDS = language_words("page_kinds")
PAGE_PROPERTY_WORDS = {
    " ".join(str(word).lower().split()): prop
    for prop, words in LANGUAGE_WORDS["page_properties"].items()
    for word in words
}
PAGE_CONTEXT_WORDS = language_words("page_context")

# How a property is compared with the value ("the URL contains ...").
COMPARISON_WORDS = language_words("comparison")

# Words saying a page arrives, not which page.
LOAD_WORDS = language_words("load")

# An element kind after the page word means an element on the page
# ("the login page heading").
ELEMENT_KIND_WORDS = language_words("element_kinds")

# ------------------------------------------------------------
# Rules that decide in code, without the model (RUL-08)
# ------------------------------------------------------------
# One switch per rule block, on by default (the behaviour as it was). Off, the
# block decides nothing: the step goes on as if the rule did not apply, and the
# model or the next check decides. A replay of past builds with one switch off
# (replay_builds.py rules) measures what the rule is worth before it is removed.
# (closest_by_code is no longer a build rule: the RUL-08 replay found no step
# decided otherwise without it; run_repair.py still uses it on a live run's page.)
# outside_named_table / outside_named_section (named_place_words): an element
# outside the table or section the step names is rejected.
RULE_NAMED_PLACE = True
# evaluate_value_cell / evaluate_named_field: a value check is placed on the cell
# beside a label it names, or on a field whose identity names it.
RULE_VALUE_CELL = True
# link_landing: a click on a link back to a page recorded only before goes on
# from that page's first state.
RULE_LINK_LANDING = True
# word_stem: one English word ending (WORD_ENDINGS) is left out when words are
# compared ("prices" / "price").
RULE_WORD_STEM = True

# a project or a replay switches a block off (QE_AGENT_OVERRIDES, keyed by the entry point's file name)
_RULES = overrides_for("locator_agent.py", {"RULE_NAMED_PLACE": RULE_NAMED_PLACE, "RULE_VALUE_CELL": RULE_VALUE_CELL,
                                          "RULE_LINK_LANDING": RULE_LINK_LANDING, "RULE_WORD_STEM": RULE_WORD_STEM})
RULE_NAMED_PLACE = _RULES["RULE_NAMED_PLACE"]
RULE_VALUE_CELL = _RULES["RULE_VALUE_CELL"]
RULE_LINK_LANDING = _RULES["RULE_LINK_LANDING"]
RULE_WORD_STEM = _RULES["RULE_WORD_STEM"]
