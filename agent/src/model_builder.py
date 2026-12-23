"""
Model builder: a generated test as its test model (test_model.py) - in no framework's language - from the
pipeline's plans. Every framework's files are written from the model (the language's plug-in and its action map,
framework_maps/<framework>.json): the publish engine's page methods, flows and tests (publish_engine.py), and a
Robot build's own suite (robot_generator.py). Nothing here writes, or needs, a framework.

Reads:
    test_case.json        steps, objective (application URL)
    capability_plan.json  one keyword per capability, its arguments
    step_plan.json        per step: located element, page state,
                          pre-actions, status (locator_agent.py)
    merged_elements.json  elements of pre-actions (scan_merger.py)

Writes (next to --output, the test's suite path):
    <suite>.parts.json    the test model: the locators with their element kinds and the pages using them, each
                          page keyword's params, notes and ops (one keyword per task - steps that fill one form,
                          keyword_groups.py - and one per capability the test calls itself), each step's notes,
                          pre-actions and call, and the test data
    <suite>.json          the test data
A suite at --output written from an earlier model is removed: its framework's writer writes it again from this one.

Steps that could not be located become keywords that fail with the
locator agent's reason, so the test never passes silently.

    build_model(test_case, capability_plan, step_plan, elements, group_names)  -> (data, notes, model)
    keyword_ops(action_type, steps, arguments, locators, pre_ops)              -> (ops, notes)
    pre_action_ops(step, elements_by_key, locators)                            -> ops
    pre_action_notes(step, elements_by_key)                                    -> the build notes of those not run
    task_ops(task, bodies)                                                     -> (params, ops)

Usage:
    python agent\\src\\model_builder.py [--test-case ...] [--capability-plan ...]
        [--step-plan ...] [--elements ...] [--output generated\\<test>\\generated_test.robot]
        [--group-names generated\\<test>\\group_names.json]
"""

import argparse
import json
import re
from pathlib import Path

from workspace import interim_file

import clash_words
import test_model as m
import verify_checks
from verify_checks import CHECK_OPS_KINDS, STATE_OPS, check_ops  # noqa: F401 (re-exported: robot_generator)
from element_kind import element_kind
from data_column_names import (CHECKED_TEXT_ACTIONS, column_words, data_columns,  # noqa: F401 (re-exported)
                               data_variable)
from xpath_values import (PAGE_SCOPE, page_scope_selector, label_scope_selector, FIRST_SHOWING, LOWER, XPATH, literal_value,  # noqa: F401
                          xpath_literal)
from keyword_groups import (
    NAMES_FILE as GROUP_NAMES_FILE,
    clean_keyword_name,
    find_groups,
    group_name_by_code,
    group_signature,
    quoted_values,
)
from dated_values import undated_entry, valueless_steps, varying_data
from element_words import element_key_words
from qe_common import (
    framed,
    get_dom_name,
    get_dom_role,
    get_dom_selector as chosen_selector,
    scoped_in,
    get_dom_text,
    load_json,
    SELECTOR_KIND_PRIORITY,
    normalize_text,
    selector_kind_rank,
    split_identifier,
    tokenize_text,
)


# ============================================================
# Configuration
# ============================================================

URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", flags=re.IGNORECASE)

LOCATED = "MATCH"
NO_ELEMENT = "NOT_REQUIRED"
PAGE_TEXT = "PAGE_TEXT"     # value checked as visible text anywhere on the page
PAGE_STATE = "PAGE_STATE"   # the page itself: loaded (and its title), title or URL

# Page of a keyword the capability plan does not place (local_Agent.py).
UNPLACED_PAGE = "Application"

# A data item's locator (a product of a listing): the first match that shows.
ITEM_FIRST = FIRST_SHOWING
# The open dialogs: a popup step's data template searches them only - the page behind shows the same name
# (the table's "Confirm" under the dialog's "Confirm").
DIALOG_SCOPE = 'css=[role="dialog"], [role="alertdialog"], dialog[open]'


def in_popup(steps):
    """Whether every step names a popup ("in the confirmation dialog") and its element is in a dialog."""

    from locator_agent import in_dialog, names_popup

    return bool(steps) and all(names_popup(step) and in_dialog(step.get("element") or {}) for step in steps)


# A Read keyword returns what the element shows; the test stores it
# in READ_<what is read> (read_variable).
READ_ACTIONS = {"READ"}
CHECKABLE_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
READ_PREFIX = "READ"

# Variables every suite has (a Read variable must not replace them).
SUITE_VARIABLES = {"APP_URL", "HEADLESS", "BROWSER_CHANNEL", "TIMEOUT", "SESSION"}


# Pre-action methods (locator agent) backed by recorded evidence; these
# run. Others (a model guess) are written as comments to confirm.
EVIDENCED_PRE_ACTIONS = {"aria-expanded", "crawl", "list-control"}


def variable_name(text):
    """
    "changeYourShippingCountryLink" -> "CHANGE_YOUR_SHIPPING_COUNTRY_LINK".
    """

    words = tokenize_text(split_identifier(text))

    return "_".join(words).upper() or "ELEMENT"


# ============================================================
# Inputs
# ============================================================

def application_url(test_case, step_plan, elements_data):
    """
    The URL the test opens: the one its first Open step names, else the
    test case objective's, else the URL the recorder scanned first
    without its query - a scanned page's query holds that crawl's data
    (?reference=APP-...), not the test's.
    """

    for step in (step_plan or {}).get("steps", []):
        if step.get("action_type") == "OPEN":
            match = URL_PATTERN.search(str(step.get("description") or ""))
            if match:
                return match.group(0).rstrip(".,);]|"), f"Open step {step.get('label', step['step'])}"
            break

    match = URL_PATTERN.search(str(test_case.get("objective") or ""))

    if match:
        return match.group(0).rstrip(".,);]|"), "test case objective"

    for source in (elements_data or {}).get("metadata", {}).get("sources", []):
        if source.get("url"):
            return re.split(r"[?#]", source["url"], maxsplit=1)[0], f"recorder scan {source.get('scan')}"

    return "", ""


def capability_pages(capability_plan):
    """
    {lower capability name: page} from the capability plan (placed on
    the recorded pages by the pages stage).
    """

    pages = {}

    for page in capability_plan.get("pages", []):
        for component in page.get("components", []):
            for capability in component.get("capabilities", []):
                pages[str(capability.get("name", "")).lower()] = page.get("name") or ""

    return pages


def capability_arguments(capability_plan):
    """
    {lower capability name: [argument names]} from the capability plan.
    """

    arguments = {}

    for page in capability_plan.get("pages", []):
        for component in page.get("components", []):
            for capability in component.get("capabilities", []):
                arguments[str(capability.get("name", "")).lower()] = list(
                    capability.get("arguments") or []
                )

    return arguments


def step_arguments(step, capability_plan):
    """
    {argument: value} of one step: the capability plan's arguments,
    else the step's own value (expected / entered) as "value". A key
    press is part of the operation, not test data.
    """

    for mapping in capability_plan.get("test_mapping", []):
        if mapping.get("source_step") == step["step"] and mapping.get("arguments"):
            return dict(mapping["arguments"])

    if step.get("arguments"):
        return dict(step["arguments"])

    if step.get("action_type") == "PRESS":
        return {}

    value = step.get("expected_value") or step.get("entered_value")

    return {"value": value} if value else {}


def ensure_action_types(steps):
    """
    Step plans from older locator agent versions have no action_type:
    classify the test-case action word (agent/src/action_catalog.json).
    """

    from locator_agent import classify_action

    for step in steps:
        if not step.get("action_type"):
            step["action_type"] = classify_action(
                step.get("action", ""), step.get("description", ""),
            )


# ============================================================
# Locators
# ============================================================

class Locators:
    """
    One locator name per distinct selector. The name comes from the
    element's id when the selector is the id, else from the recorder
    key without the step's test value ("currencyInrButton" for INR ->
    CURRENCY_BUTTON). reserved: names keyword arguments and test data
    use - a locator named alike would be taken for them where names
    are compared without case and underscores (name_key: BAG_TOTAL is
    bag_total), so it gets _ELEMENT (BAG_TOTAL_ELEMENT).
    """

    def __init__(self, reserved=()):
        self.by_selector = {}
        self.names = set()
        self.reserved = {name_key(name) for name in reserved}
        # Page of the keyword being built; every locator records the
        # pages that use it (the publish engine puts it in their files).
        self.page = ""
        self.pages = {}
        # selector -> the element's other selectors (fallback_selectors),
        # for the locator files' "fallbacks".
        self.fallbacks = {}
        # selector -> the element's kind (element_kind.py): what the framework maps write an action on it by.
        self.kinds = {}
        self.elements = {}      # selector -> its element, to tell a name clash apart by what differs
        self.numbered = []      # (kind, name): a clash no word told apart, so a number did

    def variable(self, element, selector, value="", base="", fallbacks=()):

        if fallbacks:
            self.fallbacks.setdefault(selector, list(fallbacks))
        self.kinds.setdefault(selector, element_kind(element))

        if selector in self.by_selector:
            name = self.by_selector[selector]
            self.pages.setdefault(name, []).append(self.page)
            return name

        element_id = (element.get("attributes") or {}).get("id") or ""

        if base:
            pass
        elif element_id and selector in (f"#{element_id}", f"id={element_id}"):
            # The element's own id, by the same rule as its key (NEW-291): a number in it is no word of the name
            # ("size-attribute-1-k", "home-l3"), and a numbered id gives way to the element's own words.
            base = "_".join(element_key_words(element, self.page, variable_name(element_id).split("_")))
        else:
            # NEW-140: a number in the element's key is the pool's, never a word of its name (a clash below is told
            # apart by a word of what differs; a number only when none does, and the build notes say so). The
            # element's own tag is a word, its digit included (a heading's H1, NEW-178): no value, no pool number.
            key_words = element_key_words(element, self.page, variable_name(element.get("key", "")).split("_"))
            value_words = {word.upper() for word in tokenize_text(value)}
            words = [word for word in key_words if word not in value_words]

            # The value may be the element's whole identity
            # ("unitedStatesEnglishButton"): keep the key then.
            base = "_".join(words if len(words) > 1 else key_words)

        if name_key(base) in self.reserved:
            base = f"{base}_ELEMENT"

        # A name another selector has: a word of what differs (its name, text, selector, page); a number only when
        # no word does (clash_words.py), which the build reports.
        holder = next((s for s, n in self.by_selector.items() if n == base), None)
        hints = clash_words.element_hints(
            element, self.elements.get(holder), [selector], [holder] if holder else [],
            extra=[self.page] if holder and self.page not in self.pages.get(base, []) else [])
        name, numbered = clash_words.distinct(
            base, lambda n: n in self.names or name_key(n) in self.reserved, hints, style="upper")
        if numbered:
            self.numbered.append(("locator", name))

        self.names.add(name)
        self.elements[selector] = element
        self.by_selector[selector] = name
        self.pages.setdefault(name, []).append(self.page)

        return name

    def rows(self):
        return [
            (name, selector)
            for selector, name in self.by_selector.items()
        ]

    def pages_of(self, name):
        return list(dict.fromkeys(self.pages.get(name, [])))


def get_dom_selector(element):
    """The element's chosen selector - through its frame path when it is in a frame (qe_common.framed, GAP-06)."""

    return framed(element, chosen_selector(element))


def usable_selectors(element):
    """
    {selector: rank} of the element's stable, unique selectors (through its frame path, as get_dom_selector).
    """

    result = {}

    for entry in element.get("selectors") or []:
        if isinstance(entry, dict):
            entry = undated_entry(entry)        # a dated test id or data value: its stable part (dated_values)
            rank = selector_kind_rank(entry)

            if rank is not None:
                result[framed(element, entry["selector"].strip())] = rank

    return result


# A selector built from the page's structure (classes, a css path, an
# href, a path from an anchor) is unique among the controls the crawl
# recorded, but the live page can hold hidden copies the crawl did not
# record (another modal's close button): the visible one is the one the
# step acts on. A role selector skips hidden elements already; an id or
# a data attribute is the element's own.
STRUCTURE_KINDS = ("anchored", "class", "class-text", "href", "css-path", "xpath")
VISIBLE_ONLY = " >> visible=true"


def only_visible(selector, elements):
    """The selector, with VISIBLE_ONLY when it is one of the elements' structure-built selectors."""

    ranks = {SELECTOR_KIND_PRIORITY[kind] for kind in STRUCTURE_KINDS}

    if "visible=" in selector or not any(usable_selectors(e).get(selector) in ranks for e in elements):
        return selector

    return selector + VISIBLE_ONLY


# A Verify compares the text it reads with its value, so its locator never holds that value (NEW-270): a locator
# built from the value finds nothing when the value is wrong, and no report can then show what was found.
NO_VALUE_KINDS = {"enabled", "disabled", "checked", "unchecked", "hidden", "count", "number", "attribute"}


def valueless_selector(selector, elements, value):
    """
    A selector for a Verify's element that does not hold the value it expects (case aside): the best-ranked
    selector all its elements have without the value (an id, a test id, a role), else the whole page, where the
    value is looked for in the text. Returns (selector, note); the selector as it is, with no note, when it holds
    no value. The one place every framework's Verify locator is made.
    """

    value = str(value or "").strip().lower()
    if not value or value not in selector.lower():
        return selector, ""

    common = {s: rank for s, rank in common_selectors(elements).items() if value not in s.lower()}
    if common:
        return min(common, key=common.get), "the check's locator holds no expected value: another selector of the element"
    return PAGE_SCOPE, (
        "every selector of the element holds the expected value, so the check reads the page's text for it")


# Fallbacks: the element's other unique selectors, most stable first,
# up to a role selector. Class, href and positional ones (css-path,
# xpath) are left out: unique on the crawled page, they often match
# another element on the next page of its kind. The runtimes use the
# primary or a fallback, so a fallback matching another element fails
# the step instead of acting on it.
MAX_FALLBACKS = 3
WEAKEST_FALLBACK_KIND = "role"


def fallback_selectors(elements, primary):
    """
    The locator file's fallbacks of a selector used with `elements`: the
    stable unique selectors every one of them has, besides the primary.
    """

    common = None

    for element in elements:
        selectors = usable_selectors(element)
        common = selectors if common is None else {
            selector: max(rank, selectors[selector])
            for selector, rank in common.items()
            if selector in selectors
        }

    weakest = SELECTOR_KIND_PRIORITY[WEAKEST_FALLBACK_KIND]
    exact = {named for named in (exact_role_name(s) for s in list(common or {}) + [primary]) if named}
    ranked = sorted(
        (rank, whole_name_twin(selector) if contains_role_name(selector) in exact else selector)
        for selector, rank in (common or {}).items()
        if selector != primary and rank <= weakest
    )

    return list(dict.fromkeys(selector for _, selector in ranked))[:MAX_FALLBACKS]


# A role selector naming its element exactly (role=link[name="Applications"s]), and its "name contains" twin
# (role=link[name=/Applications/i]): the twin matches every link whose name holds the words ("Applications needing
# review" too) and all fallbacks are tried at once, so beside the exact one it matches the whole name in any case
# (role=link[name=/^Applications$/i]). Alone it stays as it is: the scan may have left a count out of the name.
EXACT_ROLE_NAME = re.compile(r'^role=([\w-]+)\[name="((?:[^"\\]|\\.)*)"s\]$')
CONTAINS_ROLE_NAME = re.compile(r"^role=([\w-]+)\[name=/(.*)/i\]$", re.DOTALL)


def exact_role_name(selector):
    """(role, lower-case name) of an exact role selector, else None."""

    match = EXACT_ROLE_NAME.match(str(selector or "").strip())
    return (match.group(1), re.sub(r"\\(.)", r"\1", match.group(2)).lower()) if match else None


def contains_role_name(selector):
    """(role, lower-case name) of a "name contains" role selector (not one already matching the whole name), else None."""

    match = CONTAINS_ROLE_NAME.match(str(selector or "").strip())
    if not match or (match.group(2).startswith("^") and match.group(2).endswith("$")):
        return None
    return match.group(1), re.sub(r"\\(.)", r"\1", match.group(2)).lower()


def whole_name_twin(selector):
    """A "name contains" role selector matching the whole name instead, in any case."""

    match = CONTAINS_ROLE_NAME.match(str(selector).strip())
    return f"role={match.group(1)}[name=/^{match.group(2)}$/i]"


def common_selectors(elements):
    """{selector: its worst rank} of the usable selectors every element has."""

    common = None

    for element in elements:
        selectors = usable_selectors(element)
        common = selectors if common is None else {
            selector: max(rank, selectors[selector])
            for selector, rank in common.items()
            if selector in selectors
        }

    return common or {}


# Selectors that only say where an element sits (a path through the page): two controls in the same place on
# different pages (each step's heading of a wizard) share one, yet they are not the same control.
POSITION_KINDS = ("css-path", "xpath")


def selector_shared(elements):
    """
    Whether the elements are one control a keyword can serve with one selector (shared_selector without its
    fallback): the same chosen selector, else one in common that is not only a position.
    """

    if len({get_dom_selector(element) for element in elements}) == 1:
        return True
    common = None
    for element in elements:
        own = {entry["selector"].strip() for entry in map(undated_entry, element.get("selectors") or [])
               if isinstance(entry, dict) and entry.get("kind") not in POSITION_KINDS
               and selector_kind_rank(entry) is not None}
        common = own if common is None else common & own
    return bool(common)


def templated(step):
    """Whether a step's keyword finds its element from its argument (keyword_ops' templates): several
    elements of one keyword are then expected, one per value."""

    action_type = step.get("action_type")
    tag = str((step.get("element") or {}).get("tag") or "").lower()

    return bool(
        (step.get("data_value") and action_type in m.ELEMENT_OPS)
        or (action_type == "SELECT" and tag != "select")
        or (step.get("item_anchor") and action_type in READ_ACTIONS)
    )


def checked_text(step):
    """The text a check looks for (a Verify's expected value), normalised; "" for any other step."""

    if step.get("action_type") != "VERIFY":
        return ""
    return " ".join(str(step.get("expected_value") or "").lower().split())


def split_unshared(steps, declared, page_of, numbered=None, page_of_step=None):
    """
    A page method is one element on one page: the one rule of which steps may share a keyword, used where the pages
    are assigned (local_Agent.one_method_one_page, with page_of_step) and when the model is built. Steps of one
    capability on elements with no selector in common (a search suggestion and the result's heading) each go to a
    keyword of their own, the name with a word of what differs ("<name> Heading"; "<name> Not Located"), with the
    capability's arguments and page. Templated steps keep theirs. A step not located gets its own keyword, which fails
    saying why: it never acts on another step's element. A step a live run proved ("proven") keeps its keyword
    (NEW-111): a step on another element gets its own even when a selector is shared. So do checks of different texts
    on different elements (NEW-123), named from what they check, and - with page_of_step (step -> its page, "") -
    steps on two pages, the new keyword on its step's page: a fix for one step never changes another's method.
    numbered: a list the names only a number told apart are added to.
    """

    def apart(cluster, step):
        members = cluster + [step]
        other_element = len({s["element"].get("key") for s in members}) > 1
        if other_element and (any(s.get("proven") for s in members) or len({checked_text(s) for s in members}) > 1):
            return True
        return page_of_step is not None and len({page_of_step(s) for s in members} - {""}) > 1

    def own_words(step, first_step, name):
        """What a step says that the first step does not: the text it checks, its words, the page it is on; then
        (NEW-140: two steps worded alike) its own words the name has not, one at a time."""
        hints = [clash_words.words(checked_text(step))] if checked_text(step) != checked_text(first_step) else []
        said = set(clash_words.readable(first_step.get("description")))
        hints.append([w for w in clash_words.readable(step.get("description")) if w not in said])
        if page_of_step is not None and page_of_step(step) != page_of_step(first_step):
            hints.append(clash_words.words(page_of_step(step)))
        named = set(clash_words.words(name))
        return [h for h in hints if h], [[w] for w in dict.fromkeys(clash_words.readable(step.get("description")))
                                         if w not in named and w not in clash_words.FILLER]

    groups = {}
    unlocated = {}          # capability -> its steps not located, by status
    templates = set()       # capabilities that find their element from the value

    for step in steps:
        name = step.get("capability") or f"Step {step['step']}"
        if step["status"] == LOCATED and step.get("element"):
            if templated(step):
                templates.add(name)
            else:
                groups.setdefault(name, []).append(step)
        elif step["status"] != LOCATED:
            unlocated.setdefault(name, {}).setdefault(step["status"], []).append(step)

    taken = {str(step.get("capability") or f"Step {step['step']}").lower() for step in steps}

    for name, located in groups.items():
        clusters = []

        for step in located:
            home = next((cluster for cluster in clusters
                         if selector_shared([s["element"] for s in cluster] + [step["element"]])
                         and not apart(cluster, step)), None)
            if home is None:
                clusters.append([step])
            else:
                home.append(step)
        clusters.sort(key=lambda cluster: not any(s.get("proven") for s in cluster))

        if name not in templates:
            clusters.extend((unlocated.get(name) or {}).values())

        first = clusters[0][0].get("element")
        for cluster in clusters[1:]:
            element = cluster[0].get("element") if cluster[0]["status"] == LOCATED else None
            if element is not None:
                differs, worded = own_words(cluster[0], clusters[0][0], name)
                hints = differs + clash_words.element_hints(element, first, shown_only=True) + worded
            else:
                hints = [["not", "located"], clash_words.words(cluster[0]["status"].replace("_", " "))]
            new, by_number = clash_words.distinct(name, lambda n: n.lower() in taken, hints)
            if by_number and numbered is not None:
                numbered.append(("keyword", new))
            taken.add(new.lower())
            declared[new.lower()] = list(declared.get(name.lower()) or [])
            if page_of_step is not None and page_of_step(cluster[0]):
                page_of[new.lower()] = page_of_step(cluster[0])
            elif name.lower() in page_of:
                page_of[new.lower()] = page_of[name.lower()]
            for step in cluster:
                step["capability"] = new
                step["split_from"] = name           # keyword_names: the words that tell it apart stay (NEW-141)


def shared_selector(elements):
    """
    One selector for every element a keyword is used with: the chosen
    stable selector when they agree, else the best-ranked selector all
    of them have. Returns (selector, note).
    """

    chosen = [get_dom_selector(element) for element in elements]

    if len(set(chosen)) == 1:
        return chosen[0], ""

    common = common_selectors(elements)

    if common:
        selector = min(common, key=common.get)
        return selector, "selector shared by all steps of this keyword"

    return chosen[0], (
        "steps of this keyword were located on elements without a "
        f"common selector; using the first ({', '.join(chosen)})"
    )


# A Read step whose element shows "<label>: <value>" ("Order number:
# DS100001 - Confirmed") and that names the label ("Read the Order
# number") reads the value alone: the text after the first ":", up to a
# separator (a middle dot, | or a bullet). Without it the whole line is
# the value, and a later step looking for it on another page (a list of
# orders) never finds it.
LABELLED_VALUE = re.compile(r"\s*([^:]{1,40}?)\s*:\s*\S")


def value_label(element, description):
    """The label of the element's "label: value" text when the step names it (all its words), else None."""

    match = LABELLED_VALUE.match(get_dom_text(element) or "")
    if not match:
        return None
    words = set(re.findall(r"[a-z0-9]+", match.group(1).lower()))
    named = set(re.findall(r"[a-z0-9]+", str(description or "").lower()))
    return match.group(1) if words and words <= named else None


def read_variable(capability, step_number, taken, step=None, numbered=None):
    """
    The test variable a Read step stores its value in: READ_ and what
    the keyword reads ("Read Product Price" -> READ_PRODUCT_PRICE); when
    that name is taken - by the suite's variables, test data, locators
    or an earlier Read (names compared without case and underscores,
    name_key) - told apart by a word of the step (NEW-140), a number only
    when none does (added to numbered, a list, when given). taken: names
    in use, updated.
    """

    what = variable_name(" ".join(capability.split()[1:])) if len(capability.split()) > 1 else "VALUE"
    base = f"{READ_PREFIX}_{what}"
    words = clash_words.readable((step or {}).get("description"))
    name, by_number = clash_words.distinct(base, lambda n: name_key(n) in taken, [[w] for w in dict.fromkeys(words)],
                                           style="upper")
    if by_number and numbered is not None:
        numbered.append(("read variable", name))

    taken.add(name_key(name))

    return name


def name_key(name):
    """A name as the frameworks compare variable names (Robot does): no case, no underscores, no spaces."""

    return re.sub(r"[_\s]", "", str(name)).lower()


# A data value inside a longer name (a product card's link: its image's alt,
# the brand, the name): matched as a part of the name, by a regular
# expression of the value with its special characters escaped first.
PATTERN_SUFFIX = "_pattern"


def is_choice_box(element):
    """A radio button or checkbox (input type, else role): chosen by checking it, not by its text."""

    kind = str(element.get("type") or (element.get("attributes") or {}).get("type") or element.get("role") or "")
    return kind.lower() in ("radio", "checkbox")


def value_template(steps, argument):
    """
    The steps' selector with their recorded value replaced by the
    argument (role=button[name="${country}"s]), when every step's
    selector holds its own value and they give the same template;
    else None.
    """

    if not argument:
        return None

    templates = set()

    for step in steps:
        value = step.get("expected_value") or step.get("entered_value") or ""
        selector = get_dom_selector(step["element"])

        if not value or value not in selector:
            return None

        templates.add(selector.replace(value, argument))

    return templates.pop() if len(templates) == 1 else None


def row_template(steps, argument):
    """
    The selector of a table row the test's data names (the element's "row_of" with "data": table_rows.py) with the
    argument in place of the value the step was written with - the row is the one the data names when the test
    runs. None when a step's row is not named by data, or the steps give no single template.
    """

    import table_rows

    templates = set()
    for step in steps:
        element = step.get("element") or {}
        row = element.get("row_of") or {}
        selector = get_dom_selector(element)
        recorded = table_rows.literal(row.get("value", ""))
        if not row.get("data") or recorded not in selector:
            return None
        templates.add(selector.replace(recorded, table_rows.literal(argument), 1))
    return templates.pop() if len(templates) == 1 else None


def row_parts(template, cell):
    """
    The row template as the parts of a raw selector: its text and the argument's value as an XPath literal made
    when the test runs (literal_value) - a value with an apostrophe or a quote breaks no selector. None when the
    template does not hold the value written as a literal.
    """

    import table_rows

    written = table_rows.literal(cell)
    if written not in template:
        return None
    argument = cell[2:-1]
    parts = []
    for index, text in enumerate(template.split(written)):
        if index:
            parts.append(literal_value(argument))
        if text:
            parts.append(m.text(text))
    return parts


def item_ops(target, row_raw, name=None):
    """The ops filling a templated locator into a local value: resolve, or - a row the data names - the row's raw
    selector with the value as an XPath literal."""

    name = name or ITEM
    return [m.op("set", m.raw(*row_raw), assign=name)] if row_raw else [m.op("resolve", target, assign=name)]


def data_template(steps, argument):
    """
    A selector for a data value's element (a product, a size), built from
    the recorded element - the value's own or another item of its kind
    (data_example) - with the argument in place of its name: by role and
    exact name (role=link[name="${product}"s]) when the name is the
    value; by role and a name holding the value among other words
    (role=link[name=/${product_pattern}/i]: a product card's link named
    by its image, brand and name - pattern_ops escapes the value) when
    the name has the value and more; by role and exact name when the name
    is the example (another item of the kind); else the recorded selector
    when it holds the name in quotes, else by its text (text=${address})
    when its text is the value. None when the steps give no single template.
    """

    templates = set()
    pattern = argument[:-1] + PATTERN_SUFFIX + "}" if argument.endswith("}") else argument

    for step in steps:
        element = step["element"]
        name = (get_dom_name(element) or get_dom_text(element)).strip()
        role = get_dom_role(element)
        value = normalize_text(step.get("data_value"))
        stands_for = {value, normalize_text(step.get("data_example"))}

        if role and name and value and normalize_text(name) == value:
            templates.add(framed(element, f'role={role}[name="{argument}"s]'))
            continue

        if role and name and value and f" {value} " in f" {normalize_text(name)} ":
            templates.add(framed(element, f"role={role}[name=/{pattern}/i]"))
            continue

        if role and name and normalize_text(name) in stands_for:
            templates.add(framed(element, f'role={role}[name="{argument}"s]'))
            continue

        selector = get_dom_selector(element)
        quoted = f'"{name}"'

        if name and quoted in selector:
            templates.add(selector.replace(quoted, f'"{argument}"'))
            continue

        # No role, no name in its selector (a suggestion list's row, a
        # plain div): its whole text is the value - by that text,
        # unquoted (text="..." is the exact text of one text node: a
        # value split by markup, <b>47W</b> County Road, is not found).
        if name and normalize_text(name) in stands_for:
            templates.add(framed(element, f"text={argument}"))
            continue

        return None

    return templates.pop() if len(templates) == 1 else None


# ============================================================
# Suite
# ============================================================

def built_with_evidence(step):
    """
    A step located with evidence: an element, no element needed, the
    page itself or page text seen in the scans - without warnings of
    a check generated without evidence.
    """

    status = step.get("status")

    if status == PAGE_TEXT:
        return bool(step.get("seen_on"))

    if status == PAGE_STATE:
        return not step.get("warnings")

    return status in (LOCATED, NO_ELEMENT)


def step_title(step):
    """
    "5", or "7.1 (expected result 5)" for an added check.
    """

    title = str(step.get("label") or step["step"])
    source = step.get("derived_from") or {}

    if "expected_result" in source:
        title += f" (expected result {source['expected_result']})"
    elif "step_expected" in source:
        title += f" (expected result of step {source['step_expected']})"

    return title


def keyword_names(steps, capability_plan, page_of):
    """
    {capability: its keyword's name}: the capability without the test
    data written into it (clean_keyword_name) - unless that name is
    another capability's on its page. A check split from another's
    keyword (split_unshared: its own text on its own element, NEW-123)
    keeps the words that tell the two apart - of the text it checks, the
    test case's own words, or its element - less any entered or data
    value (NEW-141): "Verify Shown Waiting Approval", never a second
    "Verify Shown". The publish engine names it so in every framework.
    """

    by_capability = {}
    entered = {w for step in steps for key in ("entered_value", "data_value")
               for w in clash_words.words(step.get(key)) if step.get(key)}

    for step in steps:
        name = step.get("capability") or f"Step {step['step']}"
        values = quoted_values(step.get("description")) + [
            str(value) for value in step_arguments(step, capability_plan).values()
        ] + [str(step.get("expected_value") or "")]
        entry = by_capability.setdefault(name, {"values": [], "action_type": step.get("action_type", ""),
                                                "base": split_base(step, name)})
        entry["values"] += values

    names = {}
    taken = {}

    for name in by_capability:
        taken.setdefault(page_of.get(name.lower()) or UNPLACED_PAGE, set()).add(name.lower())

    for name, entry in by_capability.items():
        page = page_of.get(name.lower()) or UNPLACED_PAGE
        clean = clean_keyword_name(name, entry["values"], entry["action_type"])
        base = entry["base"]
        apart = [w for w in name[len(base):].split() if w.lower() not in entered] if base else []
        if apart:
            clean = f"{clean_keyword_name(base, entry['values'], entry['action_type'])} {' '.join(apart)}"

        if clean != name and clean.lower() in taken[page]:
            clean = name

        taken[page].add(clean.lower())
        names[name] = clean

    return names


def split_base(step, name):
    """The keyword a check was split from (split_unshared's "split_from"), "" for any other step."""

    base = step.get("split_from") or ""
    return base if step.get("action_type") in CHECKED_TEXT_ACTIONS and name.startswith(base + " ") else ""


ITEM = "item"                # the local value a templated locator is filled into (resolve)
OPTION = "option"
PAGE_OPS = {"GO_BACK": "go_back", "RELOAD": "reload"}
# Steps on what the browser itself shows (catalog actions of no element): the op of each. A dialog step's box is
# made ready before the step that opens it (armed_ops); the step itself checks it came.
BROWSER_OPS = {"NEW_TAB": "switch_to_new_tab", "PREVIOUS_TAB": "switch_to_previous_tab",
               "ACCEPT_ALERT": "dialog_handled", "DISMISS_ALERT": "dialog_handled"}
# Checks of what the browser shows, by the value the step gives (none: any alert / file).
BROWSER_CHECK_OPS = {"ALERT_TEXT": "dialog_text_should_contain", "DOWNLOADED": "download_should_exist"}
# The steps that check (a test step's "check": a failure there is the application's, not the test's way through).
CHECK_TYPES = {"VERIFY"} | set(BROWSER_CHECK_OPS)


# ============================================================
# Pieces
# ============================================================

def page_state_ops(check, argument):
    """The ops of a page check: the page loaded (and its title, or its address), or its title / address containing
    the step's value. argument: the keyword's argument name, "" for none."""

    if check["kind"] in ("title", "url") and check.get("read"):
        return [m.op(check["kind"], assign="value"), m.op("return", m.var("value"))]
    if check["kind"] in ("title", "url"):
        return [m.op(f"{check['kind']}_should_contain", m.var(argument) if argument else m.text(check["value"]))]
    ops = [m.op("wait_for_load", m.text("load"))]
    if check.get("title"):
        ops.append(m.op("title_should_contain", m.text(check["title"])))
    elif check.get("url"):
        ops.append(m.op("url_should_contain", m.text(check["url"])))
    return ops


def read_ops(element, target, description=""):
    """The ops of a Read keyword: what the element shows - the chosen options of a list, the state of a checkbox,
    the value of a field, a "label: value" text's value - returned to the test."""

    tag = str(element.get("tag") or "").lower()
    kind = str(element.get("type") or "").lower()

    if tag == "select":
        ops = [m.op("selected_labels", target, assign="value")]     # the chosen options, joined by ", "
    elif kind in ("checkbox", "radio") or get_dom_role(element).lower() in CHECKABLE_ROLES:
        ops = [m.op("checkbox_state", target, assign="value")]
    elif value_label(element, description):
        ops = [m.op("get_text", target, assign="text"), m.op("value_only", m.var("text"), assign="value")]
    else:
        ops = [m.op("get_text", target, assign="value")]
    return ops + [m.op("return", m.var("value"))]


def armed_ops(steps):
    """
    ({step: [ops]}, {step: [notes]}): what a step on something the browser shows after the step before it (an alert
    it opens, a file it downloads: catalog "arms") makes ready before that step runs - the browser's alert is accepted
    or dismissed as the alert step says (a check of its text alone: accepted), a download is waited for. The step
    before is the last one that acts (not a check, not another such step); a test starting with one makes it ready
    before itself.
    """

    from locator_agent import ACTION_CATALOG, BROWSER_CHECK_ACTIONS, OBSERVING_ACTIONS

    arms = ACTION_CATALOG["arms"]
    chosen, decided, notes = {}, set(), {}
    trigger = None
    for step in steps:
        kind = step.get("action_type")
        arm = arms.get(kind)
        if not arm:
            if kind not in OBSERVING_ACTIONS:
                trigger = step["step"]
            continue
        at = trigger if trigger is not None else step["step"]
        if trigger is None:
            notes.setdefault(step["step"], []).append(
                "no step before it opens what it acts on: it is made ready at this step")
        values = chosen.setdefault(at, {})
        # an accept / dismiss step decides; a check of the text alone keeps what one decided
        if arm["op"] not in values or (kind not in BROWSER_CHECK_ACTIONS and (at, arm["op"]) not in decided):
            values[arm["op"]] = arm.get("with")
            if kind not in BROWSER_CHECK_ACTIONS:
                decided.add((at, arm["op"]))
    ops = {at: [m.op(name, m.text(value)) if value else m.op(name) for name, value in values.items()]
           for at, values in chosen.items()}
    return ops, notes


def drop_selector(text):
    """Where a dragged element is dropped, by its text: the smallest visible element showing it (an XPath)."""

    literal = xpath_literal(text)
    shows = f"contains(normalize-space(.),{literal})"
    return m.raw(m.text(f"xpath=//*[{shows} and not(*[{shows}])]" + FIRST_SHOWING))


def pre_action_ops(step, elements_by_key, locators):
    """
    The ops of the step's pre-actions (controls that reveal its element): only those backed by recorded evidence
    run; a model's guess is not written into the test - it is a build note (pre_action_notes), in the build's
    report. With the step's element known, a pre-action runs only while the element is not shown (reveal_for).
    """

    ops, shows = [], None

    if step.get("element") and step.get("pre_actions"):
        selector = get_dom_selector(step["element"])
        shows = locators.variable(step["element"], selector,
                                  fallbacks=fallback_selectors([step["element"]], selector))

    for pre_action in step.get("pre_actions", []):
        element = elements_by_key.get(pre_action.get("key"))

        method = pre_action.get("method") or "unknown"
        if element is None or method not in EVIDENCED_PRE_ACTIONS:
            continue                    # not run: a build note (pre_action_notes)

        selector = get_dom_selector(element)
        name = locators.variable(element, selector, fallbacks=fallback_selectors([element], selector))

        if pre_action.get("action") == "Hover":
            # The crawl showed a hover reveals the element (a sub-menu): hovering again closes nothing.
            ops.append(m.op("hover", m.loc(name)))
        elif shows:
            ops.append(m.op("reveal_for", m.loc(name), m.loc(shows)))
        else:
            ops.append(m.op("click_as_user", m.loc(name)))

    return ops


def pre_action_notes(step, elements_by_key):
    """
    The build notes of the step's pre-actions that are not run (pre_action_ops): one whose element is not in the
    pool, and a model's guess with no recorded evidence - for the build's report, never the test's lines.
    """

    notes = []
    for pre_action in step.get("pre_actions", []):
        key = pre_action.get("key")
        method = pre_action.get("method") or "unknown"
        if elements_by_key.get(key) is None:
            notes.append(f"pre-action element {key} not found in the element pool: not run")
        elif method not in EVIDENCED_PRE_ACTIONS:
            notes.append(f"unverified pre-action ({method}): a click on {key} may reveal the element; not run - add "
                         f"it to the step's page method if it does")
    return notes


def filled_first(pre_ops, assignment):
    """The keyword's ops with the templated locator filled (resolve) before its pre-actions, which check that
    locator - the one clicked - not the recorded item's own."""

    return list(assignment) + [
        {**o, "args": [o["args"][0], m.var(ITEM)]} if o["op"] == "reveal_for" else o for o in pre_ops]


def pattern_ops(template, arguments):
    """The op escaping the argument for a template that matches it inside a name (data_template), else none."""

    if not arguments or f"{arguments[0]}{PATTERN_SUFFIX}}}" not in template:
        return []
    return [m.op("regex_escape", m.var(arguments[0]), assign=f"{arguments[0]}{PATTERN_SUFFIX}")]


# ============================================================
# A keyword
# ============================================================

# The checks of a Verify beyond shown and text (GAP-02): the kinds locator_agent reads (catalog verify_states,
# verify_checks), each built as ops every framework map writes.
def keyword_ops(action_type, steps, arguments, locators, pre_ops, elements_by_key=None):
    """The ops of one capability keyword, from its located steps. Returns (ops, notes). elements_by_key: the scan's
    elements by key, where an element's parent is named by a key (verify_checks.sibling_selector)."""

    located = [step for step in steps if step["status"] == LOCATED]
    first = (located or steps)[0]
    argument = arguments[0] if arguments else ""
    cell = f"${{{argument}}}" if argument else ""
    notes = []
    ops = list(pre_ops)

    if action_type == "OPEN":
        return ops + [m.op("open")], notes

    if action_type in PAGE_OPS:
        return ops + [m.op(PAGE_OPS[action_type])], notes

    if action_type in BROWSER_OPS:
        return ops + [m.op(BROWSER_OPS[action_type])], notes

    if action_type in BROWSER_CHECK_OPS:
        value = m.var(argument) if argument else m.text(first.get("expected_value") or "")
        return ops + [m.op(BROWSER_CHECK_OPS[action_type], value)], notes

    if action_type == "WAIT_TIME":
        from locator_agent import wait_seconds

        seconds = wait_seconds(first.get("description"))
        if seconds is None:
            return ops + [m.op("fail", m.text("The step names no time to wait"))], notes
        return ops + [m.op("wait_time", m.text(seconds))], notes

    key = first.get("entered_value") or "Enter"

    if action_type == "PRESS":
        if not located and all(step["status"] == NO_ELEMENT for step in steps):
            return ops + [m.op("press_key", m.text(key))], notes

    if not located and steps and all(step["status"] == PAGE_STATE for step in steps):
        return ops + page_state_ops(first["page_check"], argument), notes

    if not located and action_type == "VERIFY" and argument and all(
            step["status"] == PAGE_TEXT and step.get("absent") for step in steps):
        # A value said not to be shown, on no recorded page (locator_agent): shown nowhere on the page (GAP-02).
        notes.append("page-wide text check: the value is checked as not shown anywhere on the page")
        return ops + [m.op("text_should_not_contain", page_scope_selector(), m.var(argument))], notes

    if not located and action_type == "VERIFY" and argument and all(
            step["status"] == PAGE_TEXT for step in steps):
        labels = {tuple(step.get("page_label") or ()) for step in steps}
        if len(labels) == 1 and next(iter(labels)):
            notes.append(f"text check: no element was located for this value; it is checked in one place with "
                         f"'{' '.join(next(iter(labels)))}'")
            return ops + [m.op("text_should_contain", label_scope_selector(next(iter(labels))),
                               m.var(argument))], notes
        notes.append("page-wide text check: no element was located for this value")
        return ops + [m.op("text_should_contain", page_scope_selector(), m.var(argument))], notes

    if not located:
        reasons = "; ".join(
            f"step {step['step']}: {step['status']} - {step.get('reason', '')}"
            + (f" (fix in {step['diagnosis']['fix_in']}: {step['diagnosis']['cause']})" if step.get("diagnosis")
               else "")
            for step in steps
        )
        return ops + [m.op("fail", m.text("No element located. " + reasons))], notes

    tag = str(first["element"].get("tag") or "").lower()
    template = None
    data_item = bool(first.get("data_value")) and action_type in m.ELEMENT_OPS
    row_raw = None

    if action_type == "SELECT" and tag != "select":
        template = value_template(located, cell)

    if cell and (action_type in m.ELEMENT_OPS or action_type == "VERIFY"):
        # A table row the test's data names (table_rows: "the row where Name is ||Ann||"): found by the data's value
        # when the test runs, not by the value the step was written with.
        template = row_template(located, cell)
        if template:
            template += ITEM_FIRST
            data_item = action_type in m.ELEMENT_OPS
            row_raw = row_parts(template, cell)

    if data_item and not template:
        template = data_template(located, cell) if cell else None
        if template:
            if in_popup(located):
                template = scoped_in(DIALOG_SCOPE, template)
            template += ITEM_FIRST
        if not template:
            return ops + [m.op("fail", m.text(
                f"No locator for the data value: the recorded {first.get('data_kind') or 'item'} "
                f"'{get_dom_name(first['element']) or get_dom_text(first['element'])}' gives no selector "
                "with its name in it, so another value's element cannot be found from it"))], notes

    anchor = first.get("item_anchor") if action_type in READ_ACTIONS else None

    if anchor and cell:
        recorded = f'[{anchor["attribute"]}="{anchor["value"]}"]'
        template = anchor["selector"].replace(recorded, f'[{anchor["attribute"]}="{cell}"]', 1)

    if row_raw:
        name = None
    elif template:
        name = locators.variable(
            first["element"], template,
            base=f"{variable_name(arguments[0])}_"
                 f"{'ITEM' if data_item or anchor or action_type == 'VERIFY' else 'OPTION'}")
    else:
        selector, note = shared_selector([step["element"] for step in located])
        if note:
            notes.append(note)
        elements = [step["element"] for step in located]
        if action_type == "VERIFY" and first.get("verify_kind") == "count":
            # A count counts the container's items, or the elements like the one found (verify_checks, GAP-02).
            selector, how = verify_checks.count_selector(first["element"], selector, elements_by_key)
            if not selector:
                notes.append(f"count check not automated: {how}")
                return ops + [m.op("fail", m.text(f"Count not automated: {how}"))], notes
            notes.append(f"count check: counts {how}")
            name = locators.variable(first["element"], selector)
        else:
            if action_type == "VERIFY" and first.get("verify_kind") not in NO_VALUE_KINDS:
                selector, note = valueless_selector(selector, elements, first.get("expected_value"))
                if note:
                    notes.append(note)
            name = locators.variable(first["element"], only_visible(selector, elements),
                                     first.get("expected_value") or "",
                                     fallbacks=fallback_selectors(elements, selector))
    target = m.loc(name) if name else None
    arg = m.var(argument) if argument else None

    if action_type in m.ELEMENT_OPS and template:
        ops = filled_first(ops, pattern_ops(template, arguments) + item_ops(target, row_raw))
        ops.append(m.op(m.ELEMENT_OPS[action_type], m.var(ITEM)))

    elif action_type in m.ELEMENT_OPS:
        ops.append(m.op(m.ELEMENT_OPS[action_type], target))

    elif action_type == "PRESS":
        ops.append(m.op("press", target, m.text(key)))

    elif action_type == "WAIT":
        # "Wait until the spinner disappears": until it is gone (wait_until, locator_agent); else until it shows.
        ops.append(m.op("wait_hidden" if first.get("wait_until") == "hidden" else "wait_visible", target))

    elif action_type == "READ" and template:
        ops = filled_first(ops, [m.op("resolve", target, assign=ITEM)])
        ops += read_ops(first["element"], m.var(ITEM), first.get("description"))

    elif action_type == "READ":
        ops += read_ops(first["element"], target, first.get("description"))

    elif action_type == "VERIFY" and template:
        # The row the data names is shown and its value check recorded (verify_checks.row_check_ops, NEW-275).
        ops += item_ops(target, row_raw) + verify_checks.row_check_ops(m.var(ITEM), first["element"], arg)

    elif action_type == "VERIFY" and first.get("verify_kind") in CHECK_OPS_KINDS:
        ops += check_ops(first, target, arg)

    elif action_type == "VERIFY":
        # Every Verify records a check (NEW-270): the value it names (a data column's, else the one the step was
        # written with) is read and compared; a Verify naming none is a shown check. Never a wait that records nothing.
        written = str(first.get("expected_value") or "").strip()
        if arg and first.get("verify_kind") != "visible":
            ops.append(m.op("text_should_contain", target, arg))
        elif written:
            ops.append(m.op("text_should_contain", target, m.text(written)))
        else:
            ops.append(m.op("shown_should_be", target))

    elif action_type == "SELECT":
        if tag == "select":
            ops.append(m.op("select_option", target, arg, by="label") if arg
                       else m.op("select_option", target, by="label", incomplete=True))
        elif template:
            ops.append(m.op("resolve", target, assign=OPTION))
            ops.append(m.op("check_as_user" if is_choice_box(first["element"]) else "click", m.var(OPTION)))
        elif is_choice_box(first["element"]):
            ops.append(m.op("check_as_user", target))
        else:
            if argument:
                ops.append(m.op("text_should_contain", target, arg))
            ops.append(m.op("click", target))

    elif action_type == "INPUT":
        ops.append(m.op("fill", target, arg) if arg else m.op("fill", target, incomplete=True))

    elif action_type == "UPLOAD":
        # The file is the test's data (its argument), never a path written in the code.
        ops.append(m.op("upload", target, arg) if arg else m.op("upload", target, incomplete=True))

    elif action_type == "DRAG":
        from locator_agent import drag_parts

        dropped_on = drag_parts(first.get("description"))[1]
        ops.append(m.op("drag_to", target, drop_selector(dropped_on)) if dropped_on else
                   m.op("fail", m.text("The step does not say where the element is dropped")))

    else:
        ops.append(m.op("fail", m.text(f"Action type {action_type} is not supported")))

    return ops, notes


# ============================================================
# A task: several steps' ops in one keyword
# ============================================================

def task_ops(task, bodies, numbered=None):
    """
    (params, ops) of a task keyword holding its steps' ops: its parameters are the steps' keywords' own; one two
    steps share is the second's with a word of what differs (its step's name, its element: "name_last"), set to
    its own name before its ops - a number only when no word differs (added to numbered, a list, when given).
    """

    params, ops, taken = [], [], set()
    first_of = {}               # parameter -> the step keyword that took it first: (its name, its body)

    for step in task["steps"]:
        capability = step.get("capability") or f"Step {step['step']}"
        entry = bodies[capability]

        for own in entry["arguments"]:
            holder, held = first_of.get(own.lower(), ("", {}))
            held_words = set(clash_words.words(holder))
            hints = [[w for w in clash_words.words(capability) if w not in held_words]]
            hints += clash_words.hint_phrases(entry["ops"], [], held.get("ops") or [], [])
            name, by_number = clash_words.distinct(own, lambda n: n.lower() in taken, [h for h in hints if h],
                                                   style="upper" if own.isupper() else "snake")
            if by_number and numbered is not None:
                numbered.append(("parameter", name))
            first_of.setdefault(own.lower(), (capability, entry))
            taken.add(name.lower())
            params.append(name)
            if name != own:
                ops.append(m.op("set", m.var(name), assign=own))

        ops += entry["ops"]             # its notes are the build's report's (the keyword's own "notes")

    return params, ops


def task_call_ops(task, display, step_data):
    """The ops of a task keyword that calls its steps' keywords (a step whose call does not fit its keyword's
    arguments): a call op each - a target writes it once it knows the page's methods."""

    return [n.lower() for n in task["arguments"]], [
        m.op("call", m.text(display.get(step.get("capability") or f"Step {step['step']}",
                                         step.get("capability") or f"Step {step['step']}")),
             *[m.var(n.lower()) for n in step_data[step["step"]]])
        for step in task["steps"]
    ]


# ============================================================
# The model
# ============================================================

def build_model(test_case, capability_plan, step_plan, elements_data, group_names=None):
    """
    Returns (test data, notes, model). model: the test model
    (test_model.py) - the locators with their element kinds and the pages
    using them, each page keyword's params, notes and ops, each test step's
    notes and pre-actions (ops) and its call (keyword, args) - in no
    framework's language; each framework's writer writes it in its own.
    group_names: the tasks' names from keyword_groups.py
    ({signature: {"name"}}).
    """

    steps = step_plan.get("steps", [])
    ensure_action_types(steps)
    # The pool by key. NEW-245: no record value in a locator - one a step reads, types or was given, or one that
    # differs between two scans of a control: its test id by the stable part, its row by its label or as recorded.
    steps, elements_by_key, held = valueless_steps(steps, elements_data, READ_ACTIONS, templated)
    declared = capability_arguments(capability_plan)
    page_of = capability_pages(capability_plan)
    # Names a locator must not take: keyword arguments, test data.
    reserved = {argument for arguments in declared.values() for argument in arguments}
    reserved |= {argument for step in steps for argument in step_arguments(step, capability_plan)}
    reserved |= {variable_name(argument) for argument in reserved} | {"url", "APP_URL"}
    locators = Locators(reserved)
    notes = list(held)

    url, url_source = application_url(test_case, step_plan, elements_data)
    data = {}

    if url:
        data["APP_URL"] = url
    else:
        notes.append("no application URL in the test case or recorder scans")

    # Checks added from expected results (expected_results.py) are
    # built only when located with evidence; the others stay comments.
    unbuilt = {
        step["step"] for step in steps
        if step.get("derived_from") and not built_with_evidence(step)
    }
    runnable = [step for step in steps if step["step"] not in unbuilt]

    # One capability on unrelated elements: a keyword for each element.
    numbered = []           # (kind, name): a name only a number told apart from another (reported in the notes)
    split_unshared(runnable, declared, page_of, numbered)

    # ---- group steps by capability (first appearance order)
    groups = {}

    for step in runnable:
        name = step.get("capability") or f"Step {step['step']}"
        groups.setdefault(name, []).append(step)

    # Keyword names without test data in them (keyword_groups.py).
    display = keyword_names(runnable, capability_plan, page_of)

    # ---- data variables: ARG; an argument several steps use is told apart by a word of each later step (NEW-140:
    # the words of what it reads, then its other words), a number only when none does (in the build notes)
    step_data = {}
    usage = {}

    for step in runnable:
        for argument in step_arguments(step, capability_plan):
            usage[argument] = usage.get(argument, 0) + 1
    plain, used, first_words = {variable_name(argument) for argument in usage}, set(), {}

    # A value read in an earlier step: its Read variable, not test data.
    referenced = {}
    wanted_columns = {}     # data variable -> (its column's words, the step's other words): data_columns

    for step in runnable:
        values = step_arguments(step, capability_plan)
        names = []

        for argument, value in values.items():
            name = variable_name(argument)
            words = column_words(step, argument, value, len(values))

            if usage[argument] > 1:
                name = data_variable(name, words, used, plain, numbered, first_words)

            if step.get("read_reference"):
                referenced.setdefault(step["step"], {})[name] = value
            else:
                data[name] = value
                wanted_columns[name] = words
            names.append(name)

        step_data[step["step"]] = names

    columns = data_columns(wanted_columns, numbered)

    # ---- keywords
    keyword_parts = []
    inline_pre_ops = {}     # step -> its own pre-actions, as ops (test_model.py)
    inline_pre_notes = {}   # step -> the notes of its own pre-actions that are not run
    entries = []            # (capability, part): kept unless only its task uses it
    bodies = {}             # capability -> its keyword's arguments, notes, body

    for name, group in groups.items():

        locators.page = page_of.get(name.lower()) or UNPLACED_PAGE
        action_type = group[0].get("action_type", "UNKNOWN")
        arguments = declared.get(name.lower()) or list(
            step_arguments(group[0], capability_plan)
        )

        if action_type == "OPEN":
            arguments = ["url"]

        # Pre-actions go inside the keyword when every located step of
        # it needs the same ones; otherwise before each call.
        located = [step for step in group if step["status"] == LOCATED]
        signatures = {
            tuple(p.get("key") for p in step.get("pre_actions", []))
            for step in located
        }
        shared_pre = len(signatures) == 1 and located

        shared_ops = pre_action_ops(located[0], elements_by_key, locators) if shared_pre else []

        if not shared_pre:
            for step in located:
                # A step's own pre-actions, before its call (named while this keyword's page is the locators' page).
                inline_pre_ops[step["step"]] = pre_action_ops(step, elements_by_key, locators)
                inline_pre_notes[step["step"]] = pre_action_notes(step, elements_by_key)

        # The keyword as the model's ops (test_model.py): what it does on its page, in no tool's language.
        body_ops, keyword_notes = keyword_ops(action_type, group, arguments, locators, shared_ops, elements_by_key)
        if shared_pre:
            keyword_notes = pre_action_notes(located[0], elements_by_key) + list(keyword_notes)

        bodies[name] = {"arguments": arguments, "notes": keyword_notes, "ops": body_ops}
        entries.append((name, {
            "name": display[name],
            "page": locators.page,
            "params": list(arguments),
            "notes": list(keyword_notes),       # the keyword's build notes (before its arguments), then its ops
            "ops": body_ops,
        }))

    # ---- tasks: steps that fill one form, one keyword holding their
    # lines (keyword_groups.py); the test calls it once, at its last step.
    def step_page(step):
        return page_of.get(str(step.get("capability") or "").lower()) or UNPLACED_PAGE

    tasks = find_groups(runnable, step_page)
    task_of = {}            # step -> its task
    task_steps = {}         # (page, task name) -> its steps
    page_names = {}         # page -> keyword names taken

    for _, part in entries:
        page_names.setdefault(part["page"], set()).add(part["name"].lower())

    for index, task in enumerate(tasks):
        arguments = [argument for step in task for argument in step_data[step["step"]]]
        named = ((group_names or {}).get(group_signature(task)) or {}).get("name")
        base = named or group_name_by_code(task, arguments)
        taken = page_names.setdefault(step_page(task[0]), set())
        # A name its page has: a word of what differs - its form's elements, its steps, its data - never a number
        # unless none does (clash_words.py).
        other = task_steps.get((step_page(task[0]), base.lower())) or []
        hints = []
        for step in task:
            hints += clash_words.element_hints(step.get("element"), (other[0].get("element") if other else None),
                                               shown_only=True)
        hints += [clash_words.words(str(step.get("capability") or "")) for step in task]
        hints += [clash_words.words(argument.replace("_", " ")) for argument in arguments]
        task_name, by_number = clash_words.distinct(base, lambda n: n.lower() in taken, hints)
        if by_number:
            numbered.append(("keyword", task_name))

        taken.add(task_name.lower())
        task_steps[(step_page(task[0]), task_name.lower())] = task

        for step in task:
            task_of[step["step"]] = index

        tasks[index] = {"name": task_name, "steps": task, "page": step_page(task[0]), "arguments": arguments}

    # A task is a flow (publish level 2): it calls its steps' page keywords (the methods, level 1), all on its
    # one page; every step keyword is a method of its page, whether a flow calls it or a test does.
    for task in tasks:
        task["inline"] = False

    for name, part in entries:
        keyword_parts.append(part)

    # ---- test case body
    step_parts = []

    # Read steps store their value in a test variable of its own.
    taken = {name_key(name) for name in SUITE_VARIABLES | set(data) | {n for n, _ in locators.rows()}}
    read_vars = {}      # step label -> its Read variable
    # The test holds one comment line per step (its "Step N: <its words>"); everything else the build knows of a
    # step - why it is not automated, warnings, evidence, unverified pre-actions - is the step's "notes", which the
    # build's report shows (RUL-11).
    step_ops = []           # the current step's comment and pre-actions before its call, as ops (test_model.py)
    armed, arm_notes = armed_ops(runnable)
    step_notes = []

    def note(text):
        step_notes.append(" ".join(str(text).split()))

    for step in steps:

        status = step["status"]
        title = f"Step {step_title(step)}: {step['description']}"
        step_notes = []

        if step["step"] in unbuilt:
            # Not run: its one line says so (an added check that could not be built never fails the test).
            step_ops = [m.comment(f"{title} - not automated: {status}")]
            note(f"not checked (the expected result could not be built): {status} - {step.get('reason', '')}")
            step_parts.append({
                "step": step["step"],
                "ops": step_ops,
                "keyword": None,
                "page": None,
                "arguments": [],
                "not_automated": status,
                "notes": step_notes,
            })
            continue

        step_ops = [m.comment(title)]
        not_automated = None

        if status in (PAGE_TEXT, PAGE_STATE):
            note(f"{status}: {step.get('reason', '')}")

            for seen in step.get("seen_on", []):
                note(f"seen on: {seen.get('key')} \"{seen.get('text')}\" (scan {seen.get('scan')})")

        elif status not in (LOCATED, NO_ELEMENT):
            # Its keyword fails in one line ("No element located ..."): the reason is a note.
            not_automated = status
            note(f"not automated: {status} - {step.get('reason', '')}")

            for miss in step.get("near_misses", []):
                note(f"near miss: {miss.get('key')} \"{miss.get('text')}\" ({miss.get('gate')})")

            unverified = step.get("unverified_candidate")

            if unverified:
                note(f"unverified candidate: {unverified.get('key')} "
                     f"\"{unverified.get('text')}\" ({unverified.get('gate')})")

        diagnosis = step.get("diagnosis")

        if diagnosis:
            note(f"fix in {diagnosis['fix_in']}: {diagnosis['cause']}")
            note(f"evidence: {diagnosis['evidence']}")
            note(f"suggestion: {diagnosis['suggestion']}")

        if step.get("model_doubt"):
            note(f"model doubt: {step['model_doubt']}")

        for warning in step.get("warnings", []):
            note(f"warning: {warning}")

        step_ops.extend(inline_pre_ops.get(step["step"], []))
        # what a later step's alert or download needs ready before this step opens it
        step_ops.extend(armed.get(step["step"], []))
        for arm_note in arm_notes.get(step["step"], []):
            note(arm_note)
        for pre_note in inline_pre_notes.get(step["step"], []):
            note(pre_note)

        name = step.get("capability") or f"Step {step['step']}"
        page = page_of.get(name.lower()) or UNPLACED_PAGE
        name = display.get(name, name)
        call_arguments = list(step_data[step["step"]])     # the values it passes, by name

        if step.get("action_type") == "OPEN":
            call_arguments = ["APP_URL"]

        reference = step.get("read_reference")

        if step["step"] in referenced:
            stored = read_vars.get(reference["step"])

            if stored:
                call_arguments = [stored]
                note(f"value: ${{{stored}}}, read in step {reference['step']}")
            else:
                data.update(referenced[step["step"]])
                # the test does not do what its step says: a warning of the build's report
                note(f"warning: step {reference['step']} is not an earlier Read step; "
                     f"'{reference['phrase']}' is used as written")

        # An added check placed by order only (its step is a guess)
        # reports a failure as a warning, never failing the test.
        soft = (step.get("derived_from") or {}).get("placed") == "order"

        if soft:
            note("placed by order (no step names it): a failure is a warning")

        # A step a run found optional (run_repair.make_optional: what it
        # closes did not show) runs only when shown: a failure is a warning.
        if step.get("optional"):
            soft = True
            note(f"only when shown ({step['optional']}): a failure is a warning")

        assign = (
            read_variable(name, step["step"], taken, step, numbered)
            if step.get("action_type") in READ_ACTIONS else None
        )

        if assign:
            read_vars[step.get("label", str(step["step"]))] = assign

        if step["step"] in task_of:
            # A task's step: its call is the task's, after its last step.
            task = tasks[task_of[step["step"]]]
            last = step is task["steps"][-1]
            step_parts.append({
                "step": step["step"],
                "ops": step_ops,
                "keyword": task["name"] if last else None,
                "page": task["page"] if last else None,
                "args": list(task["arguments"]) if last else [],
                "task": task["name"],
                "action": step.get("action"),
                "check": step.get("action_type") in CHECK_TYPES,
                **({"not_automated": not_automated} if not_automated else {}),
                "notes": step_notes,
            })
            continue

        step_parts.append({
            "step": step["step"],
            "ops": step_ops,                # notes and pre-actions before its call (test_model.py)
            "keyword": name,
            "page": page,
            "args": call_arguments,             # the values it passes, by name (test_model.py)
            "soft": soft,
            "assign": assign,
            # What the step does (Read, Verify...): the publisher records a
            # Read's value in the data sheet unless a check of it follows.
            "action": step.get("action"),
            # A check: the publisher takes a screenshot once it passes (the evidence of what was checked).
            "check": step.get("action_type") in CHECK_TYPES,
            **({"not_automated": not_automated} if not_automated else {}),
            "notes": step_notes,                # the build's notes of the step: its report's, never the test's
        })

    # ---- the test (the model: test_model.py)
    # Empty when the test case has no name: each publisher then names the test by its own (the test case's name or
    # file), the same in every framework.
    test_name = str(test_case.get("name") or "").strip()
    objective = " ".join(str(test_case.get("objective") or "").split())
    session = test_case.get("session")   # signed in: the identity's saved session (orchestrator)

    for task in tasks:
        part = {"name": task["name"], "page": task["page"]}
        # A task holding its steps' ops, or (a step whose call does not fit its keyword) calling their keywords.
        part["params"], part["ops"] = (task_ops(task, bodies, numbered) if task["inline"]
                                       else task_call_ops(task, display, step_data))
        keyword_parts.append(part)

    if url_source:
        notes.append(f"APP_URL from the {url_source}")

    notes += [f"{kind} '{name}' is told apart from another by a clash word: no word of what differs (element, "
              f"field, step) does" for kind, name in locators.numbered + numbered]

    rows = locators.rows()
    parts = {
        "model_version": m.MODEL_VERSION,
        "test_name": test_name,
        # The user's test case file, not the expanded copy.
        "test_case": test_case.get("expanded_from")
        or step_plan.get("metadata", {}).get("test_case", ""),
        "documentation": objective,
        "locators": [
            # In the model's words: a value it takes as {{name}} (test_model.neutral_selector), not Robot's ${name}.
            {"name": name, "selector": m.neutral_selector(selector), "pages": locators.pages_of(name),
             "kind": locators.kinds.get(selector),
             **({"fallbacks": [m.neutral_selector(f) for f in locators.fallbacks[selector]]}
                if locators.fallbacks.get(selector) else {})}
            for name, selector in rows
        ],
        "keywords": keyword_parts,
        "steps": step_parts,
        "session": session,
    }
    # The data column each value is read from, in the test case's own words (NEW-126: publish_data.test_columns).
    if columns:
        parts["columns"] = columns
    # The test case's data sets (several: a data-driven test, a test per data set - publish_engine.model_data_sets).
    if isinstance(test_case.get("data_sets"), list) and test_case["data_sets"]:
        parts["data_sets"] = test_case["data_sets"]
    # Its tags and priority (the published test's tags) and preconditions (noted before it runs).
    tags = test_case.get("tags")
    tags = re.split(r"[,;]", tags) if isinstance(tags, str) else tags if isinstance(tags, list) else []
    tags = [str(t).strip() for t in tags if str(t).strip()]
    if str(test_case.get("priority") or "").strip():
        tags.append(f"priority {str(test_case['priority']).strip()}")
    if tags:
        parts["tags"] = tags
    preconditions = test_case.get("preconditions")
    preconditions = [preconditions] if isinstance(preconditions, str) else preconditions or []
    preconditions = [str(p).strip() for p in preconditions if str(p).strip()]
    if preconditions:
        parts["preconditions"] = preconditions
    varies = varying_data(data, elements_data)
    if varies:
        parts["varies"] = varies

    return data, notes, parts


def build_files(test_case, capability_plan, step_plan, elements, output, group_names=None):
    """
    Writes the test model (<output>.parts.json, with its data) and its data (<output>.json); output: the test's
    suite path - a suite there written from an earlier model is removed. Returns (data, notes, model).
    """

    output = Path(output)
    data, notes, model = build_model(test_case, capability_plan, step_plan, elements, group_names)
    # Each step's state as built (NEW-122): the report's step table is what publish wrote, not a later step plan.
    states = {s.get("step"): s for s in step_plan.get("steps", [])}
    for part in model.get("steps") or []:
        state = states.get(part.get("step")) or {}
        part["built"] = {"status": state.get("status"), "element": state.get("selected_key"),
                         "capability": state.get("capability", ""), "reason": state.get("reason", "")}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)          # an earlier model's suite is not this model's
    # Each file whole or not at all: a publish of another test may read the model while this build writes it.
    from safe_files import write_text
    write_text(output.with_suffix(".json"), json.dumps(data, indent=4, ensure_ascii=False))
    write_text(output.with_suffix(".parts.json"), json.dumps({**model, "data": data}, indent=4, ensure_ascii=False))
    return data, notes, model


def read_inputs(args):
    """(test case, capability plan, step plan, elements, group names) the command line names."""

    step_plan = load_json(args.step_plan)
    elements_file = args.elements or step_plan.get("metadata", {}).get("source")
    names_file = args.group_names or Path(args.step_plan).parent / GROUP_NAMES_FILE
    return (load_json(args.test_case), load_json(args.capability_plan), step_plan,
            load_json(elements_file) if elements_file else {}, load_json(names_file) if names_file.exists() else {})


def arguments(description):
    """The command line of the model's inputs and its place (this module's, and robot_generator.py's)."""

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--test-case", type=Path)
    parser.add_argument("--capability-plan", type=Path)
    parser.add_argument("--step-plan", type=Path)
    parser.add_argument(
        "--elements", type=Path,
        help="merged elements (default: the step plan's source)",
    )
    parser.add_argument("--output", type=Path,
                        help="the test's suite path: the model and its data are written next to it")
    parser.add_argument(
        "--group-names", type=Path,
        help=f"the tasks' names (keyword_groups.py; default: {GROUP_NAMES_FILE} next to the step plan)",
    )
    return parser


def read_arguments(parser, argv):
    """The parsed command line, the plans and the suite path not given taken from the workspace's generated folder
    (found now, not when this module was imported)."""

    args = parser.parse_args(argv)
    for name, kind in (("test_case", "test_case"), ("capability_plan", "capability_plan"),
                       ("step_plan", "step_plan"), ("output", "suite")):
        setattr(args, name, getattr(args, name) or interim_file(kind, __file__))
    return args


def report(title, step_plan, notes, files):
    print(title)
    print("=" * 40)
    for step in step_plan.get("steps", []):
        print(f"  Step {step['step']}: {step['status']:12} {step.get('capability', '')}")
    for note in notes:
        print(f"NOTE: {note}")
    for label, path in files:
        print(f"{label:5}: {path}")


def main(argv=None):
    args = read_arguments(arguments("Model builder: the test model of a generated test"), argv)
    test_case, capability_plan, step_plan, elements, group_names = read_inputs(args)
    _, notes, _ = build_files(test_case, capability_plan, step_plan, elements, args.output, group_names)
    report("Model Builder", step_plan, notes,
           [("Model", args.output.with_suffix(".parts.json")), ("Data", args.output.with_suffix(".json"))])


if __name__ == "__main__":
    main()
