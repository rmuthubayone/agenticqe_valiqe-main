"""The evidence gate, part 2: steps that read a value, a named field or a close control."""

import json
import re
from qe_common import (STATEMENT_WORDS, TARGET_COVERAGE, element_context_tokens, element_evidence_tokens,
                       extract_quoted_phrases, extract_target, get_dom_name, get_dom_selector, get_dom_text,
                       is_acting_control, is_clickable, is_list_control, meaningful_tokens, normalize_text, shows_value,
                       split_identifier, split_place, tokenize_text, value_words, element_shown_text)
from qe_common import language_list, language_words
from locator_settings import READ_PLACE_COVERAGE, READ_PLACE_COVERAGE
from locator_actions import (CLOSE_CONTROLS, ELEMENT_KIND_WORDS, ENTERED_VALUE_ACTIONS, GATE_DELEGATED_ACTIONS,
                             PAGE_CONTEXT_WORDS, PAGE_KIND_WORDS, READ_ACTIONS, READ_WORDS, RULE_VALUE_CELL,
                             RULE_WORD_STEM, TARGET_NOISE_WORDS, UNKNOWN_ACTION)
from locator_states import VISIBILITY_WORDS
from locator_evidence import compact_text
from locator_gate import is_checkable, PLACE_ELEMENTS, target_tokens


# ------------------------------------------------------------
# Read steps: the element is named by what it shows, not by its text
# ("Read the "price" of the product": the price tile shows "$36.00",
# its class says "tile-pricing").
# ------------------------------------------------------------

# Words of a Read step saying where it looks or how the value shows
# ("the selected country", "the entered email"), not what it reads.
READ_NOISE_WORDS = PAGE_KIND_WORDS | PAGE_CONTEXT_WORDS | language_words("read_noise")

# Word endings left out when comparing a Read step's words with the
# element's: "price" / "prices" / "pricing" are one word.
WORD_ENDINGS = language_list("word_endings")
MIN_STEM_LENGTH = 3


def word_stem(word):
    """
    The word without one plural / -ing / -ed ending ("pricing",
    "prices", "price" -> "pric"). The word as it is with RULE_WORD_STEM off.
    """

    if not RULE_WORD_STEM:
        return word

    for ending in WORD_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= MIN_STEM_LENGTH:
            return word[: -len(ending)]

    return word


def stems(tokens):
    return {word_stem(token) for token in tokens}


def read_target(step):
    """
    (what, where) of a Read step: the words naming the value read (its
    quoted name, else the words before a place phrase) and the words
    naming its place (the rest: "of the product", "in the summary"),
    without action, page and generic words.
    """

    description = step["description"]
    item = step.get("data_value")

    if item:
        # The item read for ("of the product ||Blue Chair||") is where,
        # never what: its name out, its kind word to the place words.
        for form in (f'"{item}"', f"'{item}'", item):
            description = description.replace(form, " ")

    element_part, place_part = split_place(description)
    kind_words = item_kind_words(step.get("data_kind"), "step_words") if item else set()
    noise = (
        TARGET_NOISE_WORDS | VISIBILITY_WORDS | STATEMENT_WORDS | READ_NOISE_WORDS
        | READ_WORDS | set(tokenize_text(step["action"]))
    )

    def words(text):
        return {word for word in meaningful_tokens(text) - noise if len(word) > 1}

    quoted = extract_quoted_phrases(element_part)
    unquoted = element_part

    for phrase in quoted:
        unquoted = unquoted.replace(phrase, " ")

    if quoted:
        what = set().union(*(set(tokenize_text(phrase)) for phrase in quoted))
        where = words(unquoted) - what
    else:
        what = words(element_part)
        where = set()

    where |= what & kind_words
    what -= kind_words

    return what, (where | words(place_part)) - what


def on_same_page(first, second):
    """True when the two recorded elements are on a scan in common (or either has no scan recorded)."""

    scans, others = set(first.get("scans") or []), set(second.get("scans") or [])

    return not scans or not others or bool(scans & others)


def label_text(element):
    """
    The label whose value the element is: its nearby text when another recorded element is exactly that
    text (a field's name - 'Status', 'Customer number' - beside or above the cell showing it), else "".
    """

    nearby = normalize_text(element.get("nearby_text"))

    if not nearby or is_acting_control(element):
        # A control that acts ("Save & Continue" after 'Currency INR') is not the value of the label before it.
        return ""

    for other in PLACE_ELEMENTS:
        if other is not element and normalize_text(get_dom_text(other)) == nearby and on_same_page(element, other):
            return str(element.get("nearby_text") or "")

    return ""


# Two letters next to each other, of any script: a word ("Total", "Größe", "Итого"), not a number or code
# ("275680", "$36.00", "••••0005").
WORD_LETTERS = re.compile(r"[^\W\d_]{2}")


def value_cell_of(element):
    """
    A recorded element showing the value of the label this element is (the label's text is its nearby
    text), else None: the label names a value, it is not the value.
    """

    own = normalize_text(get_dom_text(element))

    if not own or not WORD_LETTERS.search(own):
        # No word in it ('275680', '$36.00', '12/29'): a value, never a label - the text after it
        # ('Valid until ...') has it as its nearby text only because it comes first.
        return None

    for other in PLACE_ELEMENTS:
        # A control that acts (a "Copy" button after a reference) has the reference as its nearby text only
        # because it comes after it: it is not the value the reference names (is_acting_control).
        if other is not element and normalize_text(other.get("nearby_text")) == own \
                and normalize_text(get_dom_text(other)) not in ("", own) and on_same_page(element, other) \
                and not is_acting_control(other):
            return other

    return None


def read_tokens(element):
    """
    What the element is, in words: its text and name, key, id, title,
    placeholder and classes; for an element showing only a number or
    amount ("$36.00"), also the label next to it ("Subtotal") and its own
    test id or id (identity_names: "••••0005" is 'status-item-0-number') -
    a worded element's neighbour names something else.
    """

    classes = (element.get("attributes") or {}).get("class") or ""
    shown = tokenize_text(get_dom_text(element) + " " + get_dom_name(element))
    worded = any(WORD_LETTERS.search(token) for token in shown)
    label = str(element.get("nearby_text") or "") if not worded else label_text(element)
    # An element showing only a value ("••••0005") is named by its own test id or id; a worded one by its words,
    # and one showing no value ("—", an empty cell) by neither.
    names = " ".join(identity_names(element)) if shows_only_a_value(shown) else ""

    return element_evidence_tokens(element) | set(tokenize_text(split_identifier(classes) + " " + label + " " + names))


def identity_names(element):
    """
    The element's own names in its identity attributes (IDENTITY_ATTRIBUTES: its test id, id, name), as words:
    'status-order-0-number' -> 'status order number' (a number in a name is the item's position in a list,
    not a word of the name). What the element is, where the text shows only its value ("••••0005").
    """

    attributes = element.get("attributes") or {}
    if isinstance(attributes, str):
        try:
            attributes = json.loads(attributes)
        except ValueError:
            attributes = {}
    return [" ".join(word for word in split_identifier(str(attributes.get(name))).split() if not word.isdigit())
            for name in IDENTITY_ATTRIBUTES if attributes.get(name)]


def read_words(element):
    """read_tokens' sources, each a text of its own: a quoted name's words are looked for together in one."""

    classes = (element.get("attributes") or {}).get("class") or ""
    shown = tokenize_text(get_dom_text(element) + " " + get_dom_name(element))
    worded = any(WORD_LETTERS.search(token) for token in shown)
    label = str(element.get("nearby_text") or "") if not worded else label_text(element)
    attributes = element.get("attributes") or {}

    return (
        [get_dom_text(element), get_dom_name(element), label, str(element.get("title") or ""),
         str(element.get("placeholder") or ""), split_identifier(str(element.get("key") or "")),
         split_identifier(str(attributes.get("id") or ""))]
        + [split_identifier(name) for name in classes.split()]
        + (identity_names(element) if shows_only_a_value(shown) else [])
    )


def names_its_own_place(element, where):
    """
    True when the element's own text carries every word of the place a Read step names ("Placed orders" in
    'in the Placed orders section') and its surroundings carry too few of them: it is the place's name, not
    a value in the place. A value whose own words repeat the place inside it ("Order shipped" in the Order
    section) keeps it: its surroundings name the place too.
    """

    named = stems(set(where or ()) - ELEMENT_KIND_WORDS)
    if not named or not named <= stems(tokenize_text(get_dom_text(element))):
        return False
    return len(named & stems(element_context_tokens(element))) / len(named) < READ_PLACE_COVERAGE


def shows_only_a_value(shown):
    """True for an element's words that are a value and no word: a number or code ("••••0005", "528613"), not
    words ("Valid until ...") and not an empty mark ("—")."""

    return bool(shown) and not any(WORD_LETTERS.search(token) for token in shown)


def place_tokens(element):
    """
    Where the element is, in words: its surroundings (section, parent,
    grandparent, nearby text) and the containers its selectors are
    anchored on ("[data-product-name=...] a.tile-pricing").
    """

    selectors = " ".join(
        split_identifier(entry.get("selector") or "")
        for entry in element.get("selectors") or []
        if isinstance(entry, dict)
    )

    return element_context_tokens(element) | read_tokens(element) | set(tokenize_text(selectors))


def shows_a_value(element):
    tag = str(element.get("tag") or "").lower()

    return bool(
        get_dom_text(element) or get_dom_name(element)
        or tag in {"input", "select", "textarea"} or is_checkable(element)
    )


# A selector anchored on its container: [attribute="value"] first.
ANCHOR_PATTERN = re.compile(r'^\[([\w:.-]+)="([^"]*)"\]')
ANCHORED_KINDS = {"anchored", "anchored-low", "anchored-role"}

_kind_words = {}


def item_kind_words(kind, which):
    """
    The words of a data kind (agent/src/test_data.json): "step_words"
    name it in a step, "element_words" in an element's classes / ids.
    """

    if not kind:
        return set()

    if kind not in _kind_words:
        from test_data import canonical_kind, load_config   # test_data imports this module

        spec = load_config()["kinds"].get(canonical_kind(kind)) or {}
        _kind_words[kind] = {name: set(spec.get(name) or []) for name in ("step_words", "element_words")}

    return _kind_words[kind][which] | ({kind} if which == "step_words" else set())


def item_anchor(element, step):
    """
    {"selector", "attribute", "value", "exact"} of the element's selector
    anchored on the step's item: an attribute holding the item's name
    (exact), else one whose name says it holds an item of its kind
    ([data-product-name="..."]: another product, the crawl's example);
    None without one.
    """

    item = normalize_text(step.get("data_value"))
    words = item_kind_words(step.get("data_kind"), "element_words") or {"item"}
    example = None

    for entry in element.get("selectors") or []:
        if not isinstance(entry, dict) or entry.get("kind") not in ANCHORED_KINDS:
            continue

        match = ANCHOR_PATTERN.match(str(entry.get("selector") or ""))

        if not match:
            continue

        anchor = {"selector": entry["selector"], "attribute": match.group(1), "value": match.group(2)}

        if normalize_text(match.group(2)) == item:
            return {**anchor, "exact": True}

        if example is None and set(tokenize_text(split_identifier(match.group(1)))) & words:
            example = {**anchor, "exact": False}

    return example


def evaluate_value_cell(step, element):
    """
    (True, why) for a Verify of a value that no recorded element shows yet (a status that changes - Pending,
    then Requires Review): the cell beside or below the label the step names. The check waits for the value
    at run time. None when this does not apply: another element shows the value, or the element is not the
    value cell of a label the step names, or RULE_VALUE_CELL is off.
    """

    if not RULE_VALUE_CELL:
        return None

    label = label_text(element)

    if not label or value_cell_of(element) is not None or not get_dom_selector(element):
        return None

    if not value_words(step["expected_value"]) or any(
            shows_value(step["expected_value"], other) for other in PLACE_ELEMENTS
            if on_same_page(element, other) and not is_label_tag(other)):
        return None            # the value is on the page: the exact check applies

    label_tokens = {word_stem(t) for t in tokenize_text(label) if len(t) > 1}
    named = {word_stem(t) for t in named_words(step)}

    if not label_tokens or not label_tokens <= named:
        return None

    return True, f"the value cell of '{label}' (the step names it): the value '{step['expected_value']}' is waited for"


IDENTITY_ATTRIBUTES = language_list("identity_attributes")


def is_label_tag(element):
    """An element whose tag names a value rather than shows one (LABEL_TAGS: a term, a header cell, a label)."""

    return str(element.get("tag") or "").lower() in LABEL_TAGS


def evaluate_named_field(step, element):
    """
    (True, why) for a Verify of a value whose field the element is by its own identity: its test id, id or
    name carries every word naming the field ("the application status": data-testid 'application-status').
    The value is compared at run time, whatever the field showed when it was recorded (Pending, then
    Completed), so a different value fails the step with what the field shows instead of the check matching
    the value somewhere else on the page. None when this does not apply, or RULE_VALUE_CELL is off.
    """

    if not RULE_VALUE_CELL:
        return None

    named = {word_stem(word) for word in named_words(step)}

    # A checkbox or radio's text is its form value ("on"), never what the page says of it ("Yes"): the value
    # is read from the element showing it.
    if not named or is_label_tag(element) or is_list_control(element) or is_checkable(element) \
            or not get_dom_selector(element):
        return None

    attributes = element.get("attributes") or {}

    if isinstance(attributes, str):
        try:
            attributes = json.loads(attributes)
        except ValueError:
            attributes = {}

    for name in IDENTITY_ATTRIBUTES:
        identity = str(attributes.get(name) or "")
        words = {word_stem(token) for token in tokenize_text(split_identifier(identity)) if len(token) > 1}

        if words and named <= words:
            return True, (f"the field the step names ({name} '{identity}'): the value "
                          f"'{step['expected_value']}' is compared at run time")

    return None


def evaluate_read_evidence(step, element):
    """
    Read step: the element shows something (text, a field's value, a
    choice), the words naming the value are on it - all of a quoted
    name, else 60% - in any form ("price" in the class "tile-pricing"),
    and half of the place words are around it.
    """

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    if not shows_a_value(element):
        return False, "element shows no value to read"

    if str(element.get("text") or "").strip().endswith(":"):
        # "Order Number:" names the value next to it ("2500022735").
        return False, "a label (text ending in ':'), not the value it names"

    what, where = read_target(step)

    if names_its_own_place(element, where):
        # 'Read the "Total" in the Placed orders section': the "Placed orders" heading, or a status
        # "Your items are ready" elsewhere, says the place's words itself; the value is inside the place.
        return False, "it names the place the step reads in itself, nothing around it does: not a value in it"

    cell = value_cell_of(element)

    if cell is not None:
        # 'Customer number' above or beside 'CUS10000008': the label names the value, it is not the value.
        return False, f"a label, not the value it names: the value is '{compact_text(get_dom_text(cell), 40)}' beside or below it"

    if not what:
        return False, "step names nothing to read"

    if step.get("data_value") and item_anchor(element, step) is None:
        kind = step.get("data_kind") or "item"
        return False, f"not tied to one {kind}: no selector of it is anchored on a {kind}"

    found = stems(what) & stems(read_tokens(element))
    coverage = len(found) / len(stems(what))
    quoted = extract_quoted_phrases(split_place(step["description"])[0])

    if coverage < (1.0 if quoted else TARGET_COVERAGE):
        return False, f"what is read ({', '.join(sorted(what))}) is not on the element ({coverage:.0%})"

    # A quoted name is one name: its words together ("order-number", the
    # label "Order Number:"), not apart in a long text ("... my order ...
    # phone number").
    in_order = lambda text: " " + " ".join(word_stem(token) for token in tokenize_text(text)) + " "
    sources = [in_order(part) for part in read_words(element)]

    for phrase in quoted:
        if len(tokenize_text(phrase)) < 2 or not set(tokenize_text(phrase)) <= what:
            continue   # one word, or not what is read (the product it is read for)
        if not any(in_order(phrase) in source for source in sources):
            return False, f"'{phrase}' is not one name on the element (its words are apart)"

    if where:
        around = len(stems(where) & stems(place_tokens(element))) / len(stems(where))

        if around < READ_PLACE_COVERAGE:
            return False, f"its place ({', '.join(sorted(where))}) is not around the element ({around:.0%})"

        return True, f"reads {', '.join(sorted(what))} ({coverage:.0%}), its place {around:.0%}"

    return True, f"reads {', '.join(sorted(what))} ({coverage:.0%})"


def names_whole_text(step, element):
    """True when a quoted phrase or the data value of the step is the element's whole text."""

    text = normalize_text(get_dom_text(element))

    return bool(text) and any(
        normalize_text(phrase) == text
        for phrase in extract_quoted_phrases(step["description"]) + [step.get("data_value") or ""]
    )


def without_reference(step):
    """The step without its read-in-step phrase ("Verify that the bag total is")."""

    reference = step.get("read_reference")

    if not reference:
        return step

    return {**step, "description": step["description"].replace(reference["phrase"], " ")}


def closed_thing_tokens(step):
    """The words naming what a close step closes ("popup overlay"), without the close words."""

    return target_tokens(step) - CLOSE_CONTROLS["words"] - CLOSE_CONTROLS["controls"]


def evaluate_close_evidence(step, element):
    """
    A close step's element: clickable, and a close control - one of the
    catalog's close words in its text, name, title, key or id, or a
    close glyph as its whole text. Where it sits is for ranking only
    (rank_pool): an x icon often has no words of its popup.
    """

    if not is_clickable(element):
        return False, "not clickable"

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    label = " ".join(
        str(element.get(field) or "").strip() for field in ("text", "accessible_name", "title")
    ).strip()
    words = element_evidence_tokens(element) | set(tokenize_text(label))
    named = words & CLOSE_CONTROLS["controls"]

    if named or any(part in CLOSE_CONTROLS["glyphs"] for part in label.split()):
        return True, f"a close control ({label or ', '.join(sorted(named))})"

    return False, "not a close control (no close word or close icon on it)"


def quoted_label_not_shown(step, element):
    """The first quoted phrase of the step's element part that the element's text, name, title and placeholder lack, else None."""

    shown = element_shown_text(element, ("title", "placeholder"), dom=True)

    for phrase in extract_quoted_phrases(split_place(step["description"])[0]):
        if normalize_text(phrase) not in shown:
            return phrase

    return None


# Elements that name a value rather than show one (HTML's term, header cell, label, legend and caption).
LABEL_TAGS = {"dt", "th", "label", "legend", "caption"}


def named_words(step):
    """
    The words naming the step's element, without its action, data,
    value, place phrase, kind words ("button") and statement words.
    """

    element_part, place_part = split_place(step["description"])
    action_type = step["action_type"]

    if action_type in GATE_DELEGATED_ACTIONS or action_type == UNKNOWN_ACTION:
        words = meaningful_tokens(extract_target(element_part, action_type))
    else:
        words = target_tokens({**step, "description": element_part})

    # 'Enter "x" in the "Username" field': the split leaves only 'Enter "x"', and the field is named by
    # what follows "in" - the step's element, not a place around it.
    if not words and place_part and action_type in ENTERED_VALUE_ACTIONS:
        words = target_tokens({**step, "description": f"{step['action']} {place_part}"})

    words -= (
        TARGET_NOISE_WORDS | VISIBILITY_WORDS | STATEMENT_WORDS
        | set(tokenize_text(step["action"]))
        | (READ_WORDS if action_type in READ_ACTIONS else set())
        | set(tokenize_text((step.get("read_reference") or {}).get("phrase")))
        | set(tokenize_text(step.get("expected_value")))
        | set(tokenize_text(step.get("entered_value")))
        | set(tokenize_text(step.get("data_value")))
    )

    return {word for word in words if len(word) > 1}
