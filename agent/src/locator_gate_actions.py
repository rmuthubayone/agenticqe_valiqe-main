"""The evidence gate, part 3: tables, sections and evaluate_action_evidence."""

from qe_common import (QUOTED_PATTERN, TARGET_COVERAGE, element_evidence_tokens, evaluate_located_target,
                       evaluate_step_evidence, extract_quoted_phrases, get_dom_selector, takes_click,
                       is_list_control, normalize_text, split_identifier, split_place, tokenize_text,
                       element_shown_text)
from qe_common import language_words
from locator_settings import MAX_SECTION_TEXT, MAX_SECTION_TEXT
from locator_actions import (ELEMENT_KIND_WORDS, ENTERED_VALUE_ACTIONS, GATE_DELEGATED_ACTIONS, READ_ACTIONS,
                             RULE_NAMED_PLACE, TARGET_NOISE_WORDS, TEXT_CHECK_ACTIONS, UNKNOWN_ACTION)
from locator_states import NEGATED_VALUE, STATE_KINDS
from locator_steps import field_labels
from locator_evidence import compact_text, is_close_step, is_state_check
from locator_gate import (ELEMENT_KIND_CHECKS, element_label, evaluate_data_evidence, evaluate_layout_place,
                          evaluate_list_control_evidence, evaluate_operability, evaluate_visibility_evidence,
                          names_list_option, NEARBY_LABEL_ACTIONS, target_tokens)
from locator_read import (evaluate_close_evidence, evaluate_named_field, evaluate_read_evidence, evaluate_value_cell,
                          is_label_tag, names_whole_text, quoted_label_not_shown, stems, without_reference)


# A place a step names that is a table ("in the orders table", "in the results grid"), and what shows an element
# sits in one: its own or its parents' table tags, a grid's roles (HTML and ARIA), or class words.
TABLE_PLACE_WORDS = language_words("table_places")
LIST_PLACE_WORDS = language_words("list_places")
TABLE_TAGS = {"table", "tbody", "thead", "tfoot", "tr", "td", "th"}
TABLE_ROLES = {"table", "grid", "treegrid", "rowgroup", "row", "cell", "gridcell", "rowheader", "columnheader"}
TABLE_CLASS_WORDS = language_words("table_classes")      # not "row": a key-value list has rows too


def in_table(element):
    """True when the element sits in a table or grid; None when its surroundings were not recorded."""

    around = [element] + [element.get(name) for name in ("parent", "grandparent")
                          if isinstance(element.get(name), dict)]
    if len(around) == 1:
        return None
    for info in around:
        if str(info.get("tag") or "").lower() in TABLE_TAGS or str(info.get("role") or "").lower() in TABLE_ROLES:
            return True
        classes = info.get("classes") or str((info.get("attributes") or {}).get("class") or "").split()
        if set(tokenize_text(" ".join(split_identifier(c) for c in classes))) & TABLE_CLASS_WORDS:
            return True
    return bool(element.get("table")) or bool(element.get("column"))


def outside_named_table(step, element):
    """True when the step names a table as its place ("in the orders table") and the element is in none:
    the order number printed on the order's own page, not its link in the orders list. False with RULE_NAMED_PLACE
    off."""

    if not RULE_NAMED_PLACE:
        return False
    _, place = split_place(step.get("description") or "")
    return bool(set(tokenize_text(place)) & TABLE_PLACE_WORDS) and in_table(element) is False


# A place a step names by a container ("in the orders table", "in the Recent orders section"); places of the
# page's own structure (its header, navigation, a dialog, a tab) are judged elsewhere, or not at all.
CONTAINER_PLACE_WORDS = language_words("container_places")
STRUCTURAL_PLACE_WORDS = language_words("structural_places")
COPULA_WORDS = language_words("copulas")
QUOTED_TEXT = QUOTED_PATTERN


def named_place_words(step):
    """
    The words of the section a step names its element by: "the monthly totals" in 'Verify that the total in the
    monthly totals is "$500.00"', "orders" in 'Click on the order "1001" in the orders table'. Only for a value
    check, or a click whose place is a container; empty for a place of the page's structure.
    """

    # A quoted value or label is not a place, though it may hold "on this" ("... not allowed on this account.").
    _, place = split_place(QUOTED_TEXT.sub(" ", step.get("description") or ""))
    words = set(tokenize_text(place))
    # A click is judged in a named table or list only: a button sits in a form or dialog titled otherwise than
    # the card the step names ("Update" in the Delivery options section).
    listed = bool(words & (TABLE_PLACE_WORDS | LIST_PLACE_WORDS))
    if not (is_page_text_check(step) or (step.get("action_type") == "CLICK" and listed)):
        return set()
    if words & STRUCTURAL_PLACE_WORDS:
        return set()
    for value in (step.get("expected_value"), step.get("data_value")):
        words -= set(tokenize_text(value))
    return stems(words - CONTAINER_PLACE_WORDS - COPULA_WORDS - LINKING_WORDS - TARGET_NOISE_WORDS
                 - ELEMENT_KIND_WORDS)


def outside_named_section(step, element):
    """True when the step names the section its element is in and the element's section (its label or heading)
    has not all of those words: the total of the orders list for "the total in the monthly totals", the payments
    table's order number for "the order in the orders table". False with RULE_NAMED_PLACE off."""

    if not RULE_NAMED_PLACE:
        return False
    named = named_place_words(step)
    section = element.get("section") if isinstance(element.get("section"), dict) else {}
    title = f"{section.get('label') or ''} {section.get('heading') or ''}".strip()
    return bool(named) and bool(title) and not named <= stems(tokenize_text(title))


def evaluate_action_evidence(step, element):
    """
    Click / Select / Verify / Wait (and unknown actions) use the
    existing gate unchanged. Read: evaluate_read_evidence. Other
    actions: the element must be the right kind, and the target words
    must match it (labels of form controls often live in placeholder /
    nearby text). A close step: evaluate_close_evidence.
    """

    action_type = step.get("action_type", UNKNOWN_ACTION)

    if is_close_step(step):
        return evaluate_close_evidence(step, element)

    if outside_named_table(step, element):
        return False, "the step names a table as its place; the element is in no table"

    if outside_named_section(step, element):
        return False, "the step names the section its element is in; the element is in another section"

    if element.get("text_pass") and action_type not in READ_ACTIONS | TEXT_CHECK_ACTIONS:
        if action_type == "CLICK" and names_whole_text(step, element):
            # A list the page built of plain text with a click handler (an
            # address suggestion): the step names the whole entry.
            return True, "plain text the step names whole (quoted): an entry the page made clickable"
        # Plain text the crawler read (a price, a count): only checked.
        return False, "plain text on the page, not a control (text pass)"

    if action_type == "VERIFY" and (step.get("verify_kind") == "visible" or is_state_check(step)):
        return evaluate_visibility_evidence(step, element)

    if action_type == "VERIFY" and step.get("verify_kind") == "reference":
        # The value is known only at run time: the element the step names.
        return evaluate_visibility_evidence(without_reference(step), element)

    if action_type == "VERIFY" and step.get("verify_kind") == NEGATED_VALUE:
        # A value said not to be shown: the element is the one the step names, not one that shows the value (GAP-48).
        value = str(step.get("expected_value") or "")
        return evaluate_visibility_evidence({**step, "description": step["description"].replace(value, " ")}, element)

    if action_type in READ_ACTIONS:
        return evaluate_read_evidence(step, element)

    if action_type == "VERIFY" and step.get("expected_value") and is_list_control(element):
        # The scans record a list's options as its text: a value among them is an option, not what it shows.
        return False, "a list control's text is its options, not the value it shows"

    if is_page_text_check(step) and is_label_tag(element):
        # "Completed" over a completion date is not the status: matching the value there would pass the
        # check whatever the status shows.
        return False, "a label naming a value, not a value: a value check reads what the field shows"

    if action_type == "VERIFY" and step.get("expected_value"):
        shown = evaluate_value_cell(step, element) or evaluate_named_field(step, element)

        if shown:
            return shown

    operable, reason = evaluate_operability(step, element)

    if not operable:
        return False, reason

    # Quoted or not ("Click on \"$20 (400 points)\" option"), an
    # option of a closed list is not the list.
    if action_type == "CLICK" and names_list_option(step, element):
        return False, (
            f"the step names one option of the list control "
            f"'{compact_text(element_label(element), MAX_SECTION_TEXT)}', not the control: "
            "the option is in no scan"
        )

    if step.get("data_value"):
        return evaluate_data_evidence(step, element)

    if action_type in GATE_DELEGATED_ACTIONS or action_type == UNKNOWN_ACTION:
        gate_action = (
            action_type if action_type != UNKNOWN_ACTION else step["action"]
        )

        accepted, reason = evaluate_step_evidence({**step, "action": gate_action}, element)

        # A quoted label the click names must be on the element, not only
        # in its id or key ("Checkout" in an id "adyen-checkout-card").
        missing = quoted_label_not_shown(step, element) if accepted and action_type == "CLICK" \
            and reason.startswith("target token coverage") else None

        if missing:
            return False, f"quoted label '{missing}' is not on the element (only in its id or key)"

        if not accepted and action_type == "CLICK" and is_list_control(element) and get_dom_selector(element):
            accepted, reason = evaluate_list_control_evidence(step, element) or (accepted, reason)

        if not accepted and get_dom_selector(element) and (action_type != "CLICK" or takes_click(element)):
            accepted, reason = evaluate_layout_place(step, element) or (accepted, reason)

        return accepted, reason

    if not get_dom_selector(element):
        return False, "element has no usable selector"

    kind_check = ELEMENT_KIND_CHECKS.get(action_type)

    if kind_check and not kind_check[0](element):
        return False, kind_check[1]

    # A typing step's quoted field label ("the \"Gift Card Number\" field")
    # is on its field - its name, placeholder or the text beside it - not
    # merely sharing words with another field ("Card number").
    if action_type in ENTERED_VALUE_ACTIONS:
        shown = element_shown_text(element, ("title", "placeholder", "nearby_text"), dom=True)

        for label in field_labels(step["description"]):
            if normalize_text(label) not in shown:
                return False, f"quoted field label '{label}' is not on the field"

    # A quoted label names the target exactly ("Scroll to the \"Join
    # our newsletter\" heading"); a partial match ("our newsletter") is
    # a different element. For entered-value actions a quote is the data,
    # or the field's label (quoted_parts), checked by the target words below.
    if action_type not in ENTERED_VALUE_ACTIONS:
        element_text = element_shown_text(element, ("text", "accessible_name", "title", "placeholder"))

        for phrase in extract_quoted_phrases(step["description"]):
            if normalize_text(phrase) not in element_text:
                # The quote may name a neighbour or container ("next
                # to \"JOIN OUR FAMILY\""): see evaluate_located_target.
                located, reason = evaluate_located_target(
                    step["description"], step.get("action", ""), element,
                )

                if located:
                    return True, reason

                return False, f"quoted label '{phrase}' is not on the element"

    tokens = target_tokens(step)

    if not tokens:
        return True, "element kind matches; step names no further target"

    element_tokens = element_evidence_tokens(element)

    if action_type in NEARBY_LABEL_ACTIONS:
        element_tokens |= set(tokenize_text(element.get("nearby_text")))

    coverage = len(tokens & element_tokens) / len(tokens)

    if coverage >= TARGET_COVERAGE:
        return True, f"target token coverage {coverage:.0%}"

    located, reason = evaluate_located_target(
        step["description"], step.get("action", ""), element,
    )

    if located:
        return True, reason

    return False, f"target token coverage only {coverage:.0%}"


def is_page_text_check(step):
    """
    A Verify step comparing a value (not a visibility check).
    """

    return (
        step.get("action_type") == "VERIFY"
        and bool(step.get("expected_value"))
        and step.get("verify_kind") != "visible"
        and step.get("verify_kind") not in STATE_KINDS
    )


# Words that link a checked value to its label ("the order total equals $12.00"): not words of the label.
LINKING_WORDS = language_words("linking")
