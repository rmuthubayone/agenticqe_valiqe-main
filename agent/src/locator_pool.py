"""Ranking and prefiltering the pool of elements for a step; near misses."""

from qe_common import (element_context_tokens, element_evidence_tokens, element_text_tokens, extract_target,
                       get_dom_name, get_dom_text, is_button, is_number_word, meaningful_tokens, shows_value, split_place,
                       tokenize_text, value_words)
from qe_common import language_words
from locator_settings import MAX_SECTION_TEXT, MAX_SECTION_TEXT, NEAR_MISS_COUNT, NEAR_MISS_COUNT
from locator_actions import ELEMENT_KIND_WORDS, step_target_words, TARGET_NOISE_WORDS
from locator_states import VISIBILITY_WORDS
from locator_evidence import compact_text, is_close_step
from locator_gate import element_label, target_tokens
from locator_gate_actions import evaluate_action_evidence, is_page_text_check, LINKING_WORDS
from locator_read import closed_thing_tokens, identity_names, LABEL_TAGS, stems
from locator_scans import check_timeline


# Words naming a popup a close step closes; its close control sits in a
# dialog (role dialog / alertdialog, aria-modal, data-dismiss="modal").
POPUP_WORDS = language_words("popups")
DIALOG_ROLES = {"dialog", "alertdialog"}


def in_dialog(element):
    attributes = element.get("attributes") or {}

    return (
        str((element.get("section") or {}).get("role") or "").lower() in DIALOG_ROLES
        or str(element.get("role") or "").lower() in DIALOG_ROLES
        or str(attributes.get("aria-modal") or "").lower() == "true"
        or str(attributes.get("data-dismiss") or "").lower() == "modal"
    )


def rank_pool(step, pool):
    """
    The candidates in order of how closely what they show matches the
    step (application index design 5.4): the most of the step's words
    (target, value, data) shown, then the fewest other words; otherwise
    as they were. Only the order changes - the gate made the pool - so
    the model sees the likely element first.
    """

    if is_close_step(step):
        # The close control sitting with what the step closes first: a
        # popup's is the one in a dialog ("Close the popup overlay": the
        # dialog's Close, not an image overlay's).
        wanted = closed_thing_tokens(step)
        popup = bool(wanted & POPUP_WORDS)

        return [element for _, element in sorted(
            enumerate(pool),
            key=lambda entry: (-(popup and in_dialog(entry[1])),
                               -len(wanted & (element_context_tokens(entry[1]) | element_evidence_tokens(entry[1]))),
                               entry[0]))]

    wanted = step_words(step)

    if not wanted:
        return pool

    # The step's place first ("in the dialog": the dialog's Sign In, not
    # the footer's), then the closest wording.
    return [element for _, element in sorted(enumerate(pool), key=lambda entry: (-place_score(step, entry[1]),
                                                                                   *closeness(wanted, entry[1]),
                                                                                   not names_element_exactly(step, entry[1]),
                                                                                   entry[0]))]


def place_score(step, element):
    """How many words of the step's place ("in the dialog") the element's surroundings have; 0 without one."""

    _, place = split_place(step["description"])
    words = {t for t in meaningful_tokens(place) if len(t) > 1} - TARGET_NOISE_WORDS

    if not words:
        return 0

    around = element_context_tokens(element) | (POPUP_WORDS if in_dialog(element) else set())

    return len(words & around)


def step_words(step):
    """The words a step's element should show: its target, its value, its data."""

    return (target_tokens(step) | set(tokenize_text(step.get("data_value")))
            | set(tokenize_text(step.get("expected_value"))))


def names_element_exactly(step, element):
    """
    True when the step's target, as written (little words kept: "Open Plan" is not "Open a Plan"), is the element's
    whole name: the same words in the same order, kind words ("button", "link") left out.
    """

    def words(text):
        return [w for w in tokenize_text(text) if w not in TARGET_NOISE_WORDS | {"button"}]

    target = words(extract_target(step["description"], step.get("action", "")))

    return bool(target) and target in (words(get_dom_name(element)), words(get_dom_text(element)))


def closeness(wanted, element):
    """(- step words shown, other words shown): lower is closer."""

    shown = element_text_tokens(element)
    return -len(wanted & shown), len(shown - wanted)


def closest_by_code(step, pool, previous_scan):
    """
    The candidate of a ranked pool that shows only the step's words and
    is closer than every other one (the currency button showing "EUR"
    for "Currency is EUR", not the region selector "Europe/EUR"), when
    it is in the page-state timeline: chosen by code. None otherwise -
    one candidate, or several as close: the model decides. Used by
    run_repair.py on a live run's captured page only: the build's Find
    elements leaves the choice to the model (RUL-08).
    """

    wanted = step_words(step)

    if len(pool) < 2 or not wanted or is_close_step(step):
        return None

    if is_page_text_check(step):
        # A value check: an element that names a value (a description term, a header cell, a form label) is not
        # the value - the term "Completed" heading a completion date, beside the status "Completed".
        values = [element for element in pool if str(element.get("tag") or "").lower() not in LABEL_TAGS]
        if values and len(values) < len(pool):
            pool = values
            if len(pool) == 1:
                in_time, _ = check_timeline(pool[0], previous_scan)
                return pool[0] if in_time else None
        # NEW-121: an element that does not show the checked value is not its element when another candidate shows
        # it - the "Yes" cell labelled "Gift wrap", not the red "Gift wrap" badge that shows more of the step's
        # words. When none shows it (the application shows another value), nothing is left out.
        showing = [element for element in pool if shows_value(step.get("expected_value"), element)]
        if showing and len(showing) < len(pool):
            pool = showing
            if len(pool) == 1:
                in_time, _ = check_timeline(pool[0], previous_scan)
                return pool[0] if in_time else None

    exact = [element for element in pool if names_element_exactly(step, element)]

    if len(exact) == 1 and step.get("action_type") == "CLICK":
        # The one control whose whole name is the step's target ("Open Plan", not the link "Open a Plan").
        in_time, _ = check_timeline(exact[0], previous_scan)

        if in_time:
            return exact[0]

    first, second = closeness(wanted, pool[0]), closeness(wanted, pool[1])

    if first[0] and not first[1] and first == second and is_page_text_check(step):
        # Several elements show the checked value alike ("$500.00" as a subtotal, a total and a month's
        # total): their own names tell which one the step means.
        return named_value(step, [element for element in pool if closeness(wanted, element) == first],
                           previous_scan)

    if first[0] == 0 or first[1] or first >= second:
        return None

    in_time, _ = check_timeline(pool[0], previous_scan)

    return pool[0] if in_time else None


def naming_tokens(element):
    """
    The words an element is named by besides what it shows: its identity names (test id, id, name), its table
    column's header and its section - "orders-monthly-total-<month>" in the "Monthly totals" section.
    """

    column = element.get("column") if isinstance(element.get("column"), dict) else {}
    section = element.get("section") if isinstance(element.get("section"), dict) else {}
    parts = identity_names(element) + [str(column.get("header") or ""), str(section.get("label") or ""),
                                       str(section.get("heading") or "")]

    return stems(set(tokenize_text(" ".join(parts))))


def named_value(step, shown_alike, previous_scan):
    """
    Of the elements showing a value check's value alike, the one whose own names carry the most of the words the
    step names it by ("the total in the monthly totals"), when no other carries as many and it is in
    the page-state timeline; None otherwise (the model decides).
    """

    named = stems(target_tokens(step) - set(tokenize_text(step.get("expected_value"))) - TARGET_NOISE_WORDS
                  - ELEMENT_KIND_WORDS - LINKING_WORDS)

    if not named or len(shown_alike) < 2:
        return None

    scores = [len(named & naming_tokens(element)) for element in shown_alike]
    best = max(scores)

    if not best or scores.count(best) > 1:
        return None

    element = shown_alike[scores.index(best)]
    in_time, _ = check_timeline(element, previous_scan)

    return element if in_time else None


def prefilter_pool(step, elements):
    pool = [
        element for element in elements
        if evaluate_action_evidence(step, element)[0]
    ]

    value = step.get("expected_value")

    if step.get("action_type") == "SELECT" and any(is_number_word(w) for w in value_words(value)):
        # An option with the value's own numbers is the one; a list control showing its words with other
        # numbers stands for it only when no candidate shows the value itself (BUG-04).
        exact = [element for element in pool if shows_value(value, element)]

        if exact:
            pool = exact

    if step.get("action_type") == "READ":
        # A button holds nothing to read: a "Copy" button named "Copy application reference" stands beside the
        # reference, it is not the reference. Buttons are left out when anything else carries the words.
        values = [element for element in pool if not is_button(element)]

        if values:
            pool = values

    if names_popup(step):
        # "the "Save changes" button in the confirmation dialog": the dialog's, not the form's behind it.
        in_popup = [element for element in pool if in_dialog(element)]

        if in_popup:
            return in_popup

    return pool


def names_popup(step):
    """Whether the step's place names a popup ("... in the confirmation dialog", "in the popup")."""

    _, place = split_place(str(step.get("description") or ""))

    return bool(set(tokenize_text(place)) & POPUP_WORDS)


def step_tokens(step):
    values = " ".join(
        str(value) for value in (step.get("arguments") or {}).values()
    )

    return step_target_words(f"{step['description']} {values} {step.get('expected_value') or ''}",
                             without=(VISIBILITY_WORDS,))


def near_misses(step, elements, exclude_keys):
    """
    Elements sharing the most words with the step that the gate
    rejected (or that were not chosen), with the gate's reason.
    """

    tokens = step_tokens(step)

    if not tokens:
        return []

    scored = []

    for element in elements:
        if element["key"] in exclude_keys:
            continue

        overlap = len(tokens & element_evidence_tokens(element))

        if overlap:
            scored.append((overlap, element))

    scored.sort(key=lambda item: -item[0])

    misses = []

    for overlap, element in scored[:NEAR_MISS_COUNT]:
        accepted, reason = evaluate_action_evidence(step, element)
        misses.append({
            "key": element["key"],
            "text": compact_text(element_label(element), MAX_SECTION_TEXT),
            "shared_words": overlap,
            "gate": "passed" if accepted else reason,
        })

    return misses
