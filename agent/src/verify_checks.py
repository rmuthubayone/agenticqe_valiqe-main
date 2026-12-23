"""
The checks of a Verify step beyond shown / text / state (GAP-02): how many elements are shown ("the table shows 3
rows", "at least 2 results are listed"), an element's number compared ("the total is greater than 100", "between 10
and 20"), and an attribute's value ("the Email field has placeholder \"you@example.com\"", "the href of the Help
link contains \"/help\"").

The words are catalog data (action_catalog.json verify_checks; a project's settings add words to any list). The
locator finds the element by the words left when the check's own words are taken out (phrase_spans); model_builder
builds the check as framework-neutral ops (count_should_be, number_should_be, attribute_should_be,
attribute_should_contain) that every framework map writes.

    read_check(description, data)      -> {"kind", "bounds" | "name"/"value"/"how", "spans"} or None
    count_selector(element, selector)  -> (selector of the elements counted, how)
"""

import re
from pathlib import Path

import locator_actions
import state_home
import test_model as m

from qe_common import QUOTED_PATTERN, STOPWORDS, extended, framed, quoted_phrase, settings_extension

CHECK_KINDS = ("count", "number", "attribute")


def _lowered(words):
    return tuple(dict.fromkeys(" ".join(str(w).lower().split()) for w in words or () if str(w).strip()))


def _pattern(words):
    """A regular expression part matching any of the words (a phrase: any spaces between its words)."""

    return "|".join(r"\s+".join(map(re.escape, word.split())) for word in sorted(words, key=len, reverse=True)) \
        or "(?!)"


def load(extension=None):
    """The catalog's verify_checks words, with what the project's settings add (extension: those given here)."""

    path = state_home.action_catalog_file()
    catalog = extended(locator_actions.catalog_file_data(path), settings_extension(path.name) if extension is None else extension)
    spec = catalog.get("verify_checks") or {}
    comparisons = {how: _lowered(words) for how, words in (spec.get("comparisons") or {}).items()}
    return {
        "comparisons": comparisons,
        "comparison_of": {word: how for how, words in comparisons.items() for word in words},
        "between_words": _lowered(spec.get("between_words")),
        "range_joins": _lowered(spec.get("range_joins")),
        "counted_words": _lowered(spec.get("counted_words")),
        "not_count_after": _lowered(spec.get("not_count_after")),
        "container_items": {str(k).lower(): str(v) for k, v in (spec.get("container_items") or {}).items()},
        "attribute_words": _lowered(spec.get("attribute_words")),
        "attribute_names": _lowered(spec.get("attribute_names")),
        "contains_words": _lowered(spec.get("contains_words")),
    }


WORDS = load()

# A number as a step writes it: maybe quoted, maybe after a currency sign ("$1,250.50").
NUMBER = r"[\"“”']?(?:[^\w\s\"“”'.,;:!?()]{1,2}\s?)?(-?\d[\d,]*(?:\.\d+)?)%?[\"“”']?"


def _compiled(words):
    comparison = _pattern(words["comparison_of"])
    return {
        "between": re.compile(rf"\b(?:{_pattern(words['between_words'])})\s+{NUMBER}\s+"
                              rf"(?:{_pattern(words['range_joins'])})\s+{NUMBER}", re.IGNORECASE),
        "compared": re.compile(rf"\b(?P<how>{comparison})\s+{NUMBER}", re.IGNORECASE),
        "counted": re.compile(rf"^\s*(?:[^\W\d_][\w-]*\s+){{0,2}}?(?:{_pattern(words['counted_words'])})\b",
                              re.IGNORECASE),
        "count": re.compile(rf"(?<![\w.,$€£¥])(\d+)\s+(?=(?:[^\W\d_][\w-]*\s+){{0,2}}?"
                            rf"(?:{_pattern(words['counted_words'])})\b)", re.IGNORECASE),
        "attribute_named": re.compile(
            rf"\b(?:{_pattern(words['attribute_words'])})\s+(?P<a>[\"“']?)(?P<name>[A-Za-z][\w:.-]*)[\"”']?"
            rf"|(?<![\w-])(?P<b>[\"“']?)(?P<name2>[A-Za-z][\w:.-]*)[\"”']?"
            rf"\s+(?:{_pattern(words['attribute_words'])})\b",
            re.IGNORECASE),
        "attribute_known": re.compile(rf"(?<![\w-])(?P<name>{_pattern(words['attribute_names'])})(?![\w-])",
                                      re.IGNORECASE),
        "contains": re.compile(rf"\b(?:{_pattern(words['contains_words'])})\b", re.IGNORECASE),
    }


PATTERNS = _compiled(WORDS)


def _blanked(text):
    """The text with its quoted phrases blanked at their places: only the step's own words say a check."""

    return QUOTED_PATTERN.sub(lambda quoted: " " * len(quoted.group()), text)


def _unquoted(blanked, start, end):
    """Whether text[start:end] is outside every quoted phrase (blanked keeps it)."""

    return bool(blanked[start:end].strip())


def plain_number(written):
    """The number as written, without currency signs and thousands separators ("$1,250.50" -> "1250.50")."""

    return str(written).replace(",", "")


def _counted(text, end, words=None):
    """Whether what follows a number counts elements ("3 rows", "2 open orders")."""

    return bool(PATTERNS["counted"].match(text[end:]))


def _number_check(text, blanked):
    """A compared number or a count with its comparison: (kind, bounds, span) or None."""

    match = PATTERNS["between"].search(text)
    if match and _unquoted(blanked, match.start(), match.start() + 1):
        kind = "count" if _counted(text, match.end()) else "number"
        return kind, [(">=", plain_number(match.group(1))), ("<=", plain_number(match.group(2)))], match.span()

    for match in PATTERNS["compared"].finditer(text):
        if not _unquoted(blanked, match.start(), match.end("how")):
            continue
        how = WORDS["comparison_of"][" ".join(match.group("how").lower().split())]
        kind = "count" if _counted(text, match.end()) else "number"
        return kind, [(how, plain_number(match.group(2)))], match.span()

    for match in PATTERNS["count"].finditer(blanked):
        before = re.search(r"([^\W\d_]+)\s*$", blanked[:match.start()])
        if before and before.group(1).lower() in WORDS["not_count_after"]:
            continue
        return "count", [("==", match.group(1))], match.span(1)

    return None


def _attribute_check(text, blanked, data):
    """An attribute's value check: (name, value, how, spans) or None."""

    named, position = None, 0
    while True:
        found = PATTERNS["attribute_named"].search(blanked, position)
        if not found:
            break
        name = found.group("name") or found.group("name2")
        if name.lower() not in WORDS["attribute_words"] and name.lower() not in STOPWORDS:
            named, span = found, found.span()
            break
        position = found.start() + 1        # "the attribute data-state": "the" names none; read on from inside
    if not named:
        # A quoted name beside "attribute" ("the \"data-state\" attribute"): quoted text is blanked, so read it here.
        quoted = re.search(rf"[\"“']([A-Za-z][\w:.-]*)[\"”']\s+(?:{_pattern(WORDS['attribute_words'])})\b"
                           rf"|\b(?:{_pattern(WORDS['attribute_words'])})\s+[\"“']([A-Za-z][\w:.-]*)[\"”']",
                           text, re.IGNORECASE)
        known = PATTERNS["attribute_known"].search(blanked)
        if quoted and _unquoted(blanked, *quoted.span()):
            name, span = quoted.group(1) or quoted.group(2), quoted.span()
        elif known:
            name, span = known.group("name"), known.span()
        else:
            return None

    value, value_span = None, None
    for found in QUOTED_PATTERN.finditer(text):
        if found.start() >= span[1] and quoted_phrase(found) != name:
            value, value_span = quoted_phrase(found), found.span()
            break
    if value is None and data not in (None, ""):
        value = str(data)
    if value is None:
        return None

    between = blanked[span[1]:value_span[0]] if value_span else blanked[span[1]:]
    how = "contains" if PATTERNS["contains"].search(between) else "equals"
    spans = [span] + ([value_span] if value_span else [])
    return name, value, how, spans


def read_check(description, data=None):
    """
    The check a Verify step makes beyond shown / text / state, else None:
    {"kind": "count" | "number", "bounds": [(comparison, number)...], "spans"} - "the table shows 3 rows",
    "at least 2 results", "the total is greater than 100", "between 10 and 20" (two bounds) - or
    {"kind": "attribute", "name", "value", "how": "equals" | "contains", "spans"}. spans: where the description
    says the check (its comparison and number; the attribute and its value), left out when the element is named.
    """

    text = str(description or "").replace("’", "'")
    blanked = _blanked(text)

    attribute = _attribute_check(text, blanked, data)
    if attribute:
        name, value, how, spans = attribute
        return {"kind": "attribute", "name": name, "value": value, "how": how, "spans": spans}

    number = _number_check(text, blanked)
    if number:
        kind, bounds, span = number
        return {"kind": kind, "bounds": [list(bound) for bound in bounds], "spans": [span]}

    return None


def phrase_spans(description):
    """Where the description says a check of read_check ([] for none): the words naming no element."""

    check = read_check(description)
    return [tuple(span) for span in check["spans"]] if check else []


# ============================================================
# What a count counts
# ============================================================

# Selector kinds naming one element only: a count of items takes another selector of the element.
ONE_ELEMENT_KINDS = {"id", "testid", "data", "aria-label", "name", "role-exact", "placeholder", "label", "title"}


def without_position(selector):
    """The selector without the position of its last element (":nth-child(3)", "[3]", ">> nth=2")."""

    selector = re.sub(r"\s*>>\s*nth=-?\d+\s*$", "", selector)
    selector = re.sub(r":nth-(?:child|of-type)\(\d+\)(?=[^:]*$)", "", selector)
    if selector.startswith(("xpath=", "//", "(")):
        selector = re.sub(r"\[\d+\](?=[^\[]*$)", "", selector)
        selector = re.sub(r"^\((.*)\)$", r"\1", selector)
    return selector


def count_selector(element, selector, elements_by_key=None):
    """
    (selector, how): the elements a count of the element counts. A container (a table, a list, a select: catalog
    container_items, by role or tag) counts its items; any other element is one of the items: its selector without
    its position, or - a selector naming it alone (an id) - another of its selectors that names its kind.
    """

    tag = str(element.get("tag") or "").lower()
    role = str((element.get("attributes") or {}).get("role") or element.get("role") or "").lower()
    items = WORDS["container_items"].get(f"role={role}") if role else None
    items = items or WORDS["container_items"].get(tag)
    if items:
        return f"{selector} >> {items}", f"the items of the {role or tag}"

    kinds = {str(s.get("selector")): str(s.get("kind") or "") for s in element.get("selectors") or []
             if isinstance(s, dict)}
    if kinds.get(selector) not in ONE_ELEMENT_KINDS and selector in kinds:
        return without_position(selector), "the elements like it"
    for candidate, kind in kinds.items():
        if kind not in ONE_ELEMENT_KINDS:
            return framed(element, without_position(candidate)), "the elements like it"
    siblings = sibling_selector(element, elements_by_key)
    if siblings:
        return siblings, "the elements like it under the same parent"
    return None, ("no selector names the items counted: the element is named only by its id and the scan shows "
                  "no parent to count its siblings under")


def sibling_selector(element, elements_by_key=None):
    """
    The repeated siblings of an element named only by an id, from the scan: its tag (or role) under its parent,
    with no id of its own and no position ("ul#items > li"). None when the scan gives no parent that names itself
    (an id, else classes): counting 1 would be a wrong answer, so the step is left not automated. A parent given as
    a key (a string) is the element of that key in the scan (elements_by_key): its own tag, id and classes name it.
    """

    parent = element.get("parent")
    if isinstance(parent, str):
        parent = (elements_by_key or {}).get(parent)
        if isinstance(parent, dict):
            attributes = parent.get("attributes") or {}
            parent = {"tag": parent.get("tag"), "id": parent.get("id") or attributes.get("id"),
                      "classes": parent.get("classes") or str(attributes.get("class") or "").split()}
    tag = str(element.get("tag") or "").lower()
    if not isinstance(parent, dict) or not tag or not str(parent.get("tag") or "").strip():
        return None
    ptag = re.sub(r"[^a-z0-9-]", "", str(parent["tag"]).lower())
    pid = str(parent.get("id") or "").strip()
    classes = [c for c in (parent.get("classes") or []) if isinstance(c, str) and re.fullmatch(r"[\w-]+", c)]
    if pid and re.fullmatch(r"[\w-]+", pid):
        named = f"{ptag}#{pid}"
    elif classes:
        named = ptag + "".join(f".{c}" for c in classes)
    else:
        return None
    role = str((element.get("attributes") or {}).get("role") or element.get("role") or "").strip()
    kind = f'{tag}[role="{role}"]' if role and re.fullmatch(r"[\w-]+", role) else tag
    return framed(element, f"{named} > {kind}")


# The ops of a Verify check (moved from model_builder, which builds every keyword: its size limit).
STATE_OPS = {"enabled", "disabled", "checked", "unchecked"}
CHECK_OPS_KINDS = STATE_OPS | {"hidden", "negated", *CHECK_KINDS}


def check_ops(step, target, arg):
    """
    The ops of a Verify's check (its verify_kind): hidden -> hidden_should_be; enabled / disabled / checked / unchecked ->
    state_should_be; negated (a value not shown) -> text_should_not_contain; count -> count_should_be; number -> number_should_be (two for a range);
    attribute -> attribute_should_be / attribute_should_contain.
    """

    kind = step.get("verify_kind")
    check = step.get("verify_check") or {}

    if kind == "hidden":
        return [m.op("hidden_should_be", target)]
    if kind in STATE_OPS:
        return [m.op("state_should_be", target, m.text(kind))]
    if kind == "negated":
        return [m.op("text_should_not_contain", target, arg or m.text(str(step.get("expected_value") or "")))]
    if kind in ("count", "number"):
        return [m.op(f"{kind}_should_be", target, m.text(how), m.text(number))
                for how, number in check.get("bounds") or ()] or [
            m.op("fail", m.text(f"The step names no number for its {kind} check"))]
    if kind == "attribute":
        op = "attribute_should_contain" if check.get("how") == "contains" else "attribute_should_be"
        return [m.op(op, target, m.text(check.get("name") or ""), m.text(check.get("value") or ""))]
    return [m.op("fail", m.text(f"A check of '{kind}' is not built"))]


def row_check_ops(item, element, arg):
    """
    The ops of a Verify on a table row found by its data (NEW-275): the row is shown (shown_should_be), and the row's
    value check is recorded the way every Verify's value check is (text_should_contain: its expected and actual reach
    the report). Expected: what the step says the row shows (the row element's text, when it is not the row's own
    value), else the data value that names the row (arg; None: the row shown is the whole check).
    item: the row's local value; element: the row element (table_rows).
    """

    ops = [m.op("shown_should_be", item)]
    text = str(element.get("text") or "").strip()
    if text and text != str((element.get("row_of") or {}).get("value") or "").strip():
        ops.append(m.op("text_should_contain", item, m.text(text)))
    elif arg:
        ops.append(m.op("text_should_contain", item, arg))
    return ops
