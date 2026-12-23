"""Reading a step: its contexts, action, entered value, quoted parts and waits."""

import re
from qe_common import (QUOTED_PATTERN, build_step_capability_map, extract_expected_value, extract_quoted_phrases,
                       extract_test_steps, quoted_phrase, read_reference)
import verify_checks
from locator_actions import (ACTION_CATALOG, ACTION_SYNONYMS, ELEMENT_KIND_WORDS, ENTERED_VALUE_ACTIONS,
                             OPTIONAL_ELEMENT_ACTIONS, READ_ACTIONS, REFERENCE_ACTIONS, TYPED_VALUES, UNKNOWN_ACTION,
                             VERIFY_PHRASES)
from locator_states import (BROWSER_CHECK_ACTIONS, CHECK_KINDS, CLAUSE_NEGATION_PATTERN, NEGATED_VALUE,
                            NEGATION_PATTERN, SHOWN_VALUE_ACTIONS, STATE_KINDS, value_negation, verify_state,
                            VISIBILITY_PATTERN)


def build_step_contexts(test_case, capability_plan):
    """
    Test-case steps enriched with capability-plan semantics:
    capability name, argument values, and the expected value used
    by the evidence gate.
    """

    capability_map = build_step_capability_map(capability_plan)
    steps = []

    for step in extract_test_steps(test_case):

        try:
            number = int(step["step"])
        except (TypeError, ValueError):
            number = -1

        mapping = capability_map.get(number, {})
        arguments = mapping.get("arguments") or {}
        action_type = classify_action(step["action"], step["description"])

        step["action_type"] = action_type
        step["capability"] = mapping.get("capability", "")
        step["arguments"] = arguments

        state = verify_state(step["description"]) if action_type == "VERIFY" else None
        # "the table shows 3 rows", "the total is greater than 100", "the field has placeholder \"Name\"" (GAP-02).
        check = (verify_checks.read_check(step["description"], step.get("data"))
                 if action_type == "VERIFY" and state not in STATE_KINDS else None)

        if action_type == "WAIT" and verify_state(step["description"]) == "hidden":
            # "Wait until the spinner disappears", "... is gone": a wait for the element to go, not to show.
            step["wait_until"] = "hidden"

        if check:
            # The element is found by its name; what is compared is the check's own (its numbers, the attribute's
            # value - from the step, else its data).
            step["verify_kind"] = check["kind"]
            step["verify_check"] = {key: value for key, value in check.items() if key != "spans"}
            step["expected_value"] = ""
        elif state in STATE_KINDS:
            # "Verify the error is not shown", "the Save button is disabled": a check of that state, not of a
            # value "not shown" / "disabled". Its value is only one it quotes or the plan gives (the element
            # showing it); the check is what the state says (BUG-02).
            step["verify_kind"] = state
            step["expected_value"] = (
                extract_expected_value(step["description"], action_type, arguments)
                if arguments or extract_quoted_phrases(step["description"]) else ""
            )
        elif is_visibility_check(step["description"], action_type, arguments):
            step["verify_kind"] = "visible"
            step["expected_value"] = ""
        else:
            step["expected_value"] = extract_expected_value(
                step["description"],
                action_type,
                arguments,
            )
        step["entered_value"] = extract_entered_value(
            step["description"],
            action_type,
            arguments,
        )

        if action_type in BROWSER_CHECK_ACTIONS:
            # "Verify the alert says \"Saved\"", "the file \"report.csv\" is downloaded": the value quoted or given;
            # with none, any alert / file ("Verify a file is downloaded").
            quoted = extract_quoted_phrases(step["description"])
            step["expected_value"] = next(iter(arguments.values()), "") if arguments else (quoted[0] if quoted else "")

        # A value an earlier Read step stored ("... the price read in
        # step 4"): its variable at run time, never on the page now.
        reference = (
            read_reference(step["description"]) if action_type in REFERENCE_ACTIONS else None
        )

        if reference:
            step["read_reference"] = reference

            if action_type == "VERIFY":
                step["verify_kind"] = "reference"
                step["expected_value"] = ""
            else:
                step["entered_value"] = reference["phrase"]

        # A separate data field is the value, before anything read from
        # the step text: data to enter, an option to select, a value to
        # verify (which makes a Verify a value check).
        data = None if reference else step.get("data")

        if action_type in READ_ACTIONS:
            # What is read is found at run time; data names the item it
            # is read for ("the price of the product ||Blue Chair||").
            if data:
                step["data_value"] = data
        elif data and action_type in ENTERED_VALUE_ACTIONS:
            step["entered_value"] = data
        elif data and step.get("verify_kind") in CHECK_KINDS:
            pass                        # read with the check (an attribute's value given as data)
        elif data and action_type in SHOWN_VALUE_ACTIONS | BROWSER_CHECK_ACTIONS:
            # A state check keeps its state: the data is the element's value ("the ||Save|| button is disabled").
            if step.get("verify_kind") not in STATE_KINDS:
                step.pop("verify_kind", None)
            step["expected_value"] = data
        elif data:
            # Data a Click / Hover ... acts on (a product, a size): the
            # keyword's argument; the element shows it, or is the
            # crawl's example of its kind (data_example).
            step["data_value"] = data

        if (action_type == "VERIFY" and step.get("expected_value") and not step.get("verify_kind")
                and value_negation(step["description"], step["expected_value"])):
            # "the status is not \"Pending\"": a check of "Pending" would pass exactly when the application is
            # wrong. The value is kept; the check is that it is not shown (BUG-02).
            step["verify_kind"] = NEGATED_VALUE
            # An unquoted value read with its negation ("is not Pending" -> "not Pending") is the value after it.
            value = str(step["expected_value"])
            negation = NEGATION_PATTERN.match(value) or CLAUSE_NEGATION_PATTERN.match(value)
            if negation and value[negation.end():].strip():
                step["expected_value"] = value[negation.end():].strip()

        steps.append(step)

    return steps


def is_visibility_check(description, action_type, arguments):
    """
    A Verify step about an element being shown, with no value to
    compare ("Check that the Sign Up button is shown").
    """

    return (
        action_type == "VERIFY"
        and not arguments
        and not extract_quoted_phrases(description)
        and bool(VISIBILITY_PATTERN.search(description or ""))
    )


def classify_action(action, description=""):
    """
    Test-case action word -> action type (see the action catalog).
    """

    text = " ".join(str(action or "").lower().split())
    description_text = " ".join(str(description or "").lower().split())

    if text == "check" and description_text.startswith(tuple(VERIFY_PHRASES)):
        return refined_action("VERIFY", text, description_text)

    for phrase in sorted(ACTION_SYNONYMS, key=len, reverse=True):
        if text == phrase or text.startswith(phrase + " "):
            return refined_action(ACTION_SYNONYMS[phrase], text, description_text)

    # No action word the catalog has: a refinement may still name it ("Switch to the new tab"), by the step's
    # action word, else its first words.
    return refined_action(UNKNOWN_ACTION, text or description_text, description_text)


def has_words(text, words):
    """Whether the text (lower case) has one of the words, as whole words."""

    return any(re.search(r"(?<![\w-])" + r"\s+".join(map(re.escape, word.split())) + r"(?![\w-])", text)
               for word in words)


def refined_action(action_type, action_text, description_text):
    """The catalog action read in place of action_type when the step also says what it asks (catalog "refines":
    "Wait for 5 seconds" waits a time, not for an element), else action_type."""

    for refinement in ACTION_CATALOG["refinements"]:
        if action_type not in refinement["of"]:
            continue
        if refinement["action_words"] and not any(
                action_text == word or action_text.startswith(word + " ") for word in refinement["action_words"]):
            continue
        if refinement["words"] and not has_words(description_text, refinement["words"]):
            continue
        if refinement["also_words"] and not has_words(description_text, refinement["also_words"]):
            continue
        if refinement["duration"] and wait_seconds(description_text) is None:
            continue
        return refinement["action"]

    return action_type


def drag_parts(description):
    """
    (what is dragged, where it is dropped) of a Drag step: the words
    before and after the last of the catalog's drag_targets words outside
    quotes ("Drag the \"Report\" card onto the \"Archive\" folder" ->
    ('Drag the "Report" card', 'Archive')). Where it is dropped is its
    quoted text, else its words without articles and element kinds
    ("folder"). No such word: (description, "").
    """

    text = str(description or "")
    hidden = QUOTED_PATTERN.sub(lambda quoted: " " * len(quoted.group()), text).lower()
    words = ACTION_CATALOG["drop_words"]
    found = [match for word in words for match in
             re.finditer(r"(?<![\w-])" + r"\s+".join(map(re.escape, word.split())) + r"(?![\w-])", hidden)]
    if not found:
        return text, ""
    last = max(found, key=lambda match: (match.start(), match.end()))
    before, after = text[:last.start()].rstrip(), text[last.end():].strip(" .")
    quoted = extract_quoted_phrases(after)
    if quoted:
        return before, quoted[0]
    kept = [word for word in re.findall(r"[^\s]+", after)
            if word.lower() not in {"the", "a", "an"} and word.lower().strip(".,") not in ELEMENT_KIND_WORDS]
    return before, " ".join(kept).strip(" .,")


def wait_seconds(description):
    """The time a step names to wait, in seconds ("Wait for 5 seconds": 5, "wait 2 minutes": 120; catalog
    wait_times), else None. Several ("1 minute 30 seconds") add up."""

    units = ACTION_CATALOG["wait_units"]
    if not units:
        return None
    text = QUOTED_PATTERN.sub(" \" ", " ".join(str(description or "").lower().split()))
    names = "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))
    found = list(re.finditer(rf"(?<![\w.])(\d+(?:[.,]\d+)?)\s*({names})(?![\w-])", text))
    if not found:
        return None
    # The first run of times ("1 minute 30 seconds", "1 minute and 30 seconds") is what the step waits for only
    # when it is the whole object of the wait (catalog wait_times lead_words / clause_words), not part of a name.
    run = [found[0]]
    for match in found[1:]:
        if text[run[-1].end():match.start()].strip(" ,") not in ("", "and"):
            break
        run.append(match)
    lead = re.findall(r"[^\W\d_]+|\S", text[:run[0].start()])
    if any(word not in ACTION_CATALOG["wait_lead_words"] for word in lead):
        return None
    rest = text[run[-1].end():].strip(" .!;:")
    if rest and not rest.startswith(",") and rest.split()[0] not in ACTION_CATALOG["wait_clause_words"]:
        return None
    seconds = sum(float(match.group(1).replace(",", ".")) * units[match.group(2)] for match in run)
    return int(seconds) if seconds == int(seconds) else round(seconds, 3)


# QUOTED_PATTERN (qe_common): straight and curly quotes alike.


def _starts_with_word(text, words):
    return any(re.match(re.escape(w) + r"\b", text) for w in words)


def _ends_with_word(text, words):
    text = re.sub(r"\s+the$", "", text)
    return any(re.search(r"(?:^|\s)" + re.escape(w) + r"$", text) for w in words)


def quoted_parts(description):
    """
    [(phrase, is_label, start)] of a step's quoted phrases: a label
    names a field (the "Pin" field, in the "Pin") - catalog
    typed_values - anything else quoted is a value.
    """

    parts = []

    for match in QUOTED_PATTERN.finditer(description or ""):
        phrase = quoted_phrase(match)

        if not phrase:
            continue

        after = " ".join(description[match.end():].lower().split())
        before = " ".join(description[:match.start()].lower().split())
        label = (_starts_with_word(after, TYPED_VALUES["field_words"])
                 or _ends_with_word(before, TYPED_VALUES["label_before_words"]))
        parts.append((phrase, label, match.start()))

    return parts


def field_labels(description):
    """The quoted phrases of a typing step that name its field."""

    return [phrase for phrase, label, _ in quoted_parts(description) if label]


def unquoted_value(description, action_type):
    """
    The words a typing step types when only its field is quoted: those
    between the action word and the label's in / into / to / on
    ("Type 7219 in the "Pin" field" -> "7219"); "" when there is no
    quoted label, or nothing between.
    """

    labels = [start for _, label, start in quoted_parts(description) if label]

    if not labels:
        return ""

    before = description[:labels[0]].strip()
    before = re.sub(r"\s+the$", "", before, flags=re.IGNORECASE)
    words = "|".join(re.escape(w) for w in sorted(TYPED_VALUES["label_before_words"], key=len, reverse=True))
    before = re.sub(rf"\s+(?:{words})$", "", before, flags=re.IGNORECASE)
    actions = sorted((p for p, t in ACTION_SYNONYMS.items() if t == action_type), key=len, reverse=True)

    for phrase in actions:
        match = re.match(rf"\s*{re.escape(phrase)}\b\s*", before, flags=re.IGNORECASE)
        if match:
            before = before[match.end():]
            break
    else:
        return ""

    return before.strip(" \t,.;:")


def described_value(description, action_type):
    """
    The words of a typing step that describe its value instead of giving
    it ("Type the email in the "Email" field" -> "the email"), else "".
    """

    if action_type not in ENTERED_VALUE_ACTIONS - OPTIONAL_ELEMENT_ACTIONS:
        return ""

    # A quoted value, or one an earlier Read step stored ("the order
    # number read in step 9"), is given.
    if any(not label for _, label, _ in quoted_parts(description)) or read_reference(description):
        return ""

    words = unquoted_value(description, action_type)
    first = words.split()[0].lower() if words else ""

    return words if first in TYPED_VALUES["description_words"] else ""


def extract_entered_value(description, action_type, arguments):
    """
    Data entered by INPUT / PRESS / UPLOAD steps: capability-plan
    argument, else a quoted value (not the field's quoted label: catalog
    typed_values), else the unquoted words before a quoted label
    ("Type 7219 in the "Pin" field") unless they describe the value
    ("the email": none given), else (PRESS) the key after "press".
    """

    if action_type not in ENTERED_VALUE_ACTIONS:
        return ""

    for value in (arguments or {}).values():
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()

    values = [phrase for phrase, label, _ in quoted_parts(description) if not label]

    if values:
        return values[0]

    if action_type not in OPTIONAL_ELEMENT_ACTIONS and not described_value(description, action_type):
        value = unquoted_value(description, action_type)

        if value:
            return value

    if action_type == "PRESS":
        match = re.search(
            r"\b(?:press|hit)(?:es)?\s+(?:the\s+)?([A-Za-z0-9+]+)",
            description,
            flags=re.IGNORECASE,
        )

        if match:
            return match.group(1)

    return ""
