"""The evidence gate, part 1: element kind, lists, layout place, operability, data and visibility."""

import re
from qe_common import (TARGET_COVERAGE, element_evidence_tokens, extract_quoted_phrases, extract_target,
                       get_dom_name, get_dom_selector, get_dom_text, is_clickable, is_list_control, takes_click,
                       meaningful_tokens, normalize_text, place_matches, split_identifier, tokenize_text,
                       element_shown_text, first_field)
from qe_common import language_words
from locator_settings import MAX_EVIDENCE_TEXT, MAX_EVIDENCE_TEXT
from locator_actions import (CHECKABLE_ROLES, EDITABLE_ROLES, ENTERED_VALUE_ACTIONS, NON_TEXT_INPUT_TYPES,
                             step_target_words, TARGET_NOISE_WORDS, UNKNOWN_ACTION)
from locator_states import STATE_KINDS, VISIBILITY_WORDS, without_state_phrase
from locator_steps import drag_parts, field_labels, quoted_parts
from locator_evidence import compact_text


# ============================================================
# Evidence gate per action type
# ============================================================

def is_editable(element):
    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    input_type = str(element.get("type") or "").lower()
    attributes = element.get("attributes") or {}

    if tag == "textarea" or role in EDITABLE_ROLES:
        return True

    if tag == "input" and input_type not in NON_TEXT_INPUT_TYPES:
        return True

    return str(attributes.get("contenteditable", "")).lower() in {"", "true"} and (
        "contenteditable" in attributes
    )


def is_checkable(element):
    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    input_type = str(element.get("type") or "").lower()

    return role in CHECKABLE_ROLES or (
        tag == "input" and input_type in {"checkbox", "radio"}
    )


def is_file_input(element):
    return (
        str(element.get("tag") or "").lower() == "input"
        and str(element.get("type") or "").lower() == "file"
    )


# Form controls whose label usually sits next to them; only for these
# is the element's nearby text used as target evidence (for menus or
# links it would match neighbouring items, e.g. "Men" next to "Women").
NEARBY_LABEL_ACTIONS = {"INPUT", "CLEAR", "CHECK", "UNCHECK", "UPLOAD"}

# A control that opens a list (a select, or a page-built one: role
# combobox / listbox, aria-haspopup) is a form control too: its label
# sits next to it, and its text is its options. Words naming its kind
# ("the Country dropdown") are not on it. (is_list_control: qe_common.)
LIST_KIND_WORDS = language_words("list_kinds")
# ... and words naming one of its entries ("the Large option").
OPTION_KIND_WORDS = language_words("option_kinds")


def list_control_names(element):
    """The words naming a list control, not its options: name, label, id, key, classes."""

    attributes = element.get("attributes") or {}

    return set(tokenize_text(
        " ".join([
            get_dom_name(element),
            str(element.get("nearby_text") or ""),
            split_identifier(str(attributes.get("id") or "")),
            split_identifier(str(element.get("key") or "")),
            split_identifier(attributes.get("class") or ""),
        ])
    ))


def gate_target_tokens(step):
    """The target words the shared gate (qe_common) checks a click by: the noise words are kept."""

    return step_target_words(extract_target(step["description"], step.get("action", "")), noise=False)


def names_list_option(step, element):
    """
    True when the step names one entry of a list control's options
    ("Click on $20 (400 points)" and the Rewards dropdown showing
    "$10 (200 points) $20 (400 points) ..."): the target is that
    option, not the control.
    """

    if not is_list_control(element):
        return False

    tokens = gate_target_tokens(step) - LIST_KIND_WORDS - OPTION_KIND_WORDS
    words = list(tokenize_text(get_dom_text(element)))
    phrase = [
        word for word in tokenize_text(extract_target(step["description"], step.get("action", "")))
        if word not in LIST_KIND_WORDS | OPTION_KIND_WORDS
    ]
    in_order = any(words[i:i + len(phrase)] == phrase for i in range(len(words) - len(phrase) + 1))

    return (
        bool(tokens) and tokens <= set(words) and bool(set(words) - tokens)
        and not tokens <= list_control_names(element)
        and bool(phrase) and in_order
    )


def evaluate_list_control_evidence(step, element):
    """
    A click on a list control named by its label and kind ("Click on
    the Rewards dropdown"): (accepted, reason), or None when the step
    names no word of its own beyond the kind.
    """

    tokens = gate_target_tokens(step) - LIST_KIND_WORDS

    if not tokens or not is_clickable(element):
        return None

    coverage = len(tokens & (element_evidence_tokens(element) | list_control_names(element))) / len(tokens)

    if coverage >= TARGET_COVERAGE:
        return True, f"a list control named by its label (target token coverage {coverage:.0%})"

    return None


# ============================================================
# Place by layout ("the Apply button below the Pin field")
# ============================================================
#
# A step may place its element by a neighbour the element's own
# surroundings do not name (its box says "Add new gift card"): the
# neighbour is the element of the place's words in the same page
# state, and the relation is read from the recorded positions - just
# below / above it in its column, beside it on its row.

PLACE_ELEMENTS = []     # the elements being located (locate_steps): the neighbours a place names
MAX_PLACE_GAP = 120     # px between an element and the neighbour it is placed by
PLACE_SLACK = 4         # px of overlap still counted as below / beside

RELATIONS = {
    "below": "below", "beneath": "below", "underneath": "below",
    "above": "above",
    "left of": "left", "to the left of": "left",
    "right of": "right", "to the right of": "right",
    "next to": "near", "near": "near", "near to": "near", "beside": "near", "adjacent to": "near",
}


def place_relation(description):
    """(element part, relation, place part) of a step placed by a neighbour, else None."""

    match = (place_matches(description) or [None])[-1]

    if match is None:
        return None

    relation = RELATIONS.get(re.sub(r"\s+", " ", match.group(0).strip().lower()))

    return (description[:match.start()], relation, description[match.end():]) if relation else None


def is_placed(rect, anchor, relation):
    """True when `rect` is `relation` (below, above, left, right, near) of `anchor` (recorded positions)."""

    def overlap(start_a, size_a, start_b, size_b):
        return min(start_a + size_a, start_b + size_b) - max(start_a, start_b) > 0

    x, y, w, h = (rect.get(k) or 0 for k in ("x", "y", "width", "height"))
    ax, ay, aw, ah = (anchor.get(k) or 0 for k in ("x", "y", "width", "height"))
    column, row = overlap(x, w, ax, aw), overlap(y, h, ay, ah)
    gaps = {
        "below": column and -PLACE_SLACK <= y - (ay + ah) <= MAX_PLACE_GAP,
        "above": column and -PLACE_SLACK <= ay - (y + h) <= MAX_PLACE_GAP,
        "right": row and -PLACE_SLACK <= x - (ax + aw) <= MAX_PLACE_GAP,
        "left": row and -PLACE_SLACK <= ax - (x + w) <= MAX_PLACE_GAP,
    }

    return any(gaps.values()) if relation == "near" else gaps.get(relation, False)


def evaluate_layout_place(step, element):
    """
    (True, reason) when the step's element words are on the element and
    its place names a neighbour it sits by in a page state both are in
    (recorded positions); None otherwise.
    """

    placed = place_relation(step["description"])

    if placed is None or not element.get("rect"):
        return None

    element_part, relation, place_part = placed
    action_words = set(tokenize_text(step.get("action"))) | TARGET_NOISE_WORDS
    words = {t for t in meaningful_tokens(extract_target(element_part, step.get("action", ""))) if t not in action_words}
    place_words = {t for t in meaningful_tokens(place_part) if t not in TARGET_NOISE_WORDS}

    if not words or not place_words \
            or len(words & element_evidence_tokens(element)) / len(words) < TARGET_COVERAGE:
        return None

    scans = set(element.get("scans") or [])

    for anchor in PLACE_ELEMENTS:
        if (
            anchor is not element and anchor.get("rect") and scans & set(anchor.get("scans") or [])
            and place_words <= element_evidence_tokens(anchor)
            and is_placed(element["rect"], anchor["rect"], relation)
        ):
            return True, f"{relation} '{element_label(anchor)}' ({anchor['key']}) on the page (recorded positions)"

    return None


def target_coverage(step, element):
    """
    Share of the step's target words the element shows (its label too
    for a list control); words naming a list or entry kind are left out
    (the same for every element compared).
    """

    tokens = gate_target_tokens(step) - LIST_KIND_WORDS - OPTION_KIND_WORDS

    if not tokens:
        return 0.0

    words = element_evidence_tokens(element)

    if is_list_control(element):
        words = words | list_control_names(element)

    return len(tokens & words) / len(tokens)

ELEMENT_KIND_CHECKS = {
    "INPUT": (is_editable, "element is not an editable text field"),
    "CLEAR": (is_editable, "element is not an editable text field"),
    "CHECK": (is_checkable, "element is not a checkbox, radio or switch"),
    "UNCHECK": (is_checkable, "element is not a checkbox, radio or switch"),
    "UPLOAD": (is_file_input, "element is not a file input"),
}


# Readonly / disabled elements stay in the pool (they can still be
# verified or waited for). They are rejected only as the target of an
# action that operates them, and only when EVERY recorded page state
# shows them blocked: a disabled button may be enabled in a later state.
# A key press is blocked by disabled (no focus); in a text field it
# submits typed text, so readonly blocks it there too.
TYPING_ACTIONS = {"INPUT", "CLEAR", "UPLOAD"}
KEY_ACTIONS = {"PRESS"}
OPERATING_ACTIONS = {"CLICK", "CHECK", "UNCHECK", "SELECT"} | TYPING_ACTIONS | KEY_ACTIONS


def element_states(element):
    """
    [(scan, state)] per recorded occurrence (scan_merger), or the
    element's own attributes when it has no occurrences.
    """

    occurrences = element.get("occurrences") or []

    if occurrences:
        return [(o.get("scan"), o.get("state") or {}) for o in occurrences]

    return [(None, element.get("attributes") or {})]


def blocked_in_state(state, typing):
    """
    "disabled" / "readonly" when the state blocks the action.
    """

    if "disabled" in state or str(state.get("aria-disabled")).lower() == "true":
        return "disabled"

    if typing and (
        "readonly" in state or str(state.get("aria-readonly")).lower() == "true"
    ):
        return "readonly"

    return ""


# The forms the steps so far typed into (locate_steps): a submit button
# disabled in every recorded state of one (Sign In, until the password
# is typed; the gift card's Apply, until the PIN is) is enabled by then.
FILLED_FORMS = set()


def form_keys(element):
    """What a form field or button belongs to: its dialog, the box around its own box."""

    section = element.get("section") or {}
    keys = set()

    if str(section.get("role") or "").lower() in {"dialog", "alertdialog"}:
        keys.add(("dialog", section.get("label") or section.get("heading") or ""))

    classes = tuple((element.get("grandparent") or {}).get("classes") or ())

    if classes:
        keys.add(("box", classes))

    return keys


def enabled_by_filling(element, blocks):
    """A submit button only disabled, in a form an earlier step typed into."""

    return (
        set(blocks) == {"disabled"}
        and str(element.get("type") or "").lower() == "submit"
        and bool(form_keys(element) & FILLED_FORMS)
    )


def evaluate_operability(step, element):
    """
    (False, reason) when the step operates the element (click, type,
    check, select, press a key ...) and the element is disabled - or,
    for typing and key presses in a text field, readonly - in every
    recorded page state; else (True, "").
    """

    action_type = step.get("action_type", UNKNOWN_ACTION)

    if action_type not in OPERATING_ACTIONS:
        return True, ""

    typing = action_type in TYPING_ACTIONS or (
        action_type in KEY_ACTIONS and is_editable(element)
    )
    states = element_states(element)
    blocks = [blocked_in_state(state, typing) for _, state in states]

    if all(blocks) and not (not typing and enabled_by_filling(element, blocks)):
        scans = [scan for scan, _ in states if scan is not None]
        where = f" (scans {scans})" if scans else ""

        if action_type in KEY_ACTIONS:
            effect = "take the key press"
        else:
            effect = "be typed into" if typing else "be operated"

        return False, (
            f"element is {'/'.join(sorted(set(blocks)))} in every recorded "
            f"page state{where}; it cannot {effect}"
        )

    return True, ""


def mask_numbers(text):
    """
    The text with each number as one # - its thousands separators and decimals with it: 'send $15,000.00' and
    'send $100.00' read the same ('send $#'), as 'add $20,000.00' and 'add $1,000.00' do.
    """

    return re.sub(r"\d+(?:[.,]\d+)*", "#", normalize_text(text))


def evaluate_data_evidence(step, element):
    """
    A step acting on data (a product, a size: test_data.py): the element
    shows the value, or - the value was not crawled - it is the crawl's
    example of the value's kind, which the generated keyword replaces
    with the value at run time. Quoted labels besides the value must be
    on it too.
    """

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    if step.get("action_type") == "CLICK" and not takes_click(element):
        return False, "element is not clickable"

    value = step["data_value"]
    shown = element_shown_text(element)
    name = normalize_text(element.get("accessible_name") or element.get("text"))

    for phrase in extract_quoted_phrases(step["description"]):
        if normalize_text(phrase) != normalize_text(value) and normalize_text(phrase) not in shown:
            return False, f"quoted label '{phrase}' is not on the element"

    # Whole: no letter or digit of any script right before or after it ("Rot" is not shown by "Rotwein").
    if re.search(r"(?<![^\W_])" + re.escape(normalize_text(value)) + r"(?![^\W_])", shown):
        return True, f"element shows the data value '{value}'"

    example = normalize_text(step.get("data_example"))

    if example and example in (name, shown):
        kind = step.get("data_kind") or "item"
        return True, (
            f"the crawl's example of the {kind} ('{element.get('accessible_name') or element.get('text')}'); "
            f"the data value '{value}' takes its place at run time"
        )

    # A value with numbers (a price, an order number) is data that changes: the element worded the same
    # with other numbers ("Add $20,000.00" for "Add $1,000.00") is the one, and the generated
    # keyword replaces the recorded wording with the value at run time (data_example).
    if name and any(ch.isdigit() for ch in value) and mask_numbers(value) == mask_numbers(name):
        step["data_example"] = element.get("accessible_name") or element.get("text")
        return True, (
            f"the element worded as the data value '{value}' with other numbers ('{element.get('accessible_name') or element.get('text')}'); "
            f"the value takes its place at run time"
        )

    return False, f"element neither shows the data value '{value}' nor is the crawl's example of its kind"


def target_tokens(step):
    """
    Words naming the step's target: the description without the
    entered data (typed text / key / file), action words and generic
    control words. Quoted text is the target itself for other
    actions ("Scroll to the \"Join\" heading").
    """

    description = step["description"]
    labels = field_labels(description) if step.get("action_type") in ENTERED_VALUE_ACTIONS else []

    if step.get("action_type") == "WAIT":
        # The words saying what the wait is for ("disappears", "to be gone") name no element.
        description = without_state_phrase(description)

    if step.get("action_type") == "DRAG":
        # The element dragged is named before where it is dropped.
        description = drag_parts(description)[0]

    if labels:
        # A typing step's quoted field label names its field exactly; the
        # rest is the value and where the field is ("in the dialog").
        return step_target_words(" ".join(labels))

    if step.get("action_type") in ENTERED_VALUE_ACTIONS:
        # The quoted value goes.
        for phrase, label, _ in quoted_parts(description):
            if not label:
                description = description.replace(phrase, " ")

    return step_target_words(description, values=(step.get("entered_value"), step.get("data_value")))


def evaluate_visibility_evidence(step, element):
    """
    Visibility check: the element must be the one the step names
    (no value to show).
    """

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    if step.get("verify_kind") in STATE_KINDS:
        # The words saying the state name no element ("is not", "disabled"), only where they say it.
        step = {**step, "description": without_state_phrase(step["description"])}

    tokens = target_tokens(step) - VISIBILITY_WORDS

    if not tokens:
        return False, "step names no element to check"

    coverage = len(tokens & element_evidence_tokens(element)) / len(tokens)

    if coverage >= TARGET_COVERAGE:
        return True, f"visibility target coverage {coverage:.0%}"

    return False, f"visibility target coverage only {coverage:.0%}"


def element_label(element):
    return compact_text(first_field(element, ("text", "accessible_name", "key")), MAX_EVIDENCE_TEXT)
