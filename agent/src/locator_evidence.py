"""The evidence text of a step and its elements, and the rules that apply to the step."""

import json
from urllib.parse import urlparse
from locator_actions import CLOSE_CONTROLS, ENTERED_VALUE_ACTIONS
from locator_settings import EVIDENCE_FIELDS, MAX_EVIDENCE_TEXT, MAX_SECTION_TEXT
from locator_states import ACTION_RULE_ALIASES, ACTION_RULE_LINES, SHOWN_VALUE_ACTIONS, STATE_KINDS


# ============================================================
# Prompt evidence
# ============================================================

def compact_text(value, limit):
    text = " ".join(str(value or "").split())

    return text if len(text) <= limit else text[:limit - 3] + "..."


def build_element_evidence(element):
    """
    One compact evidence object per element. Empty fields and an
    accessible name equal to the text are omitted.
    """

    evidence = {
        "key": element.get("key"),
        "tag": element.get("tag"),
    }

    for field in EVIDENCE_FIELDS:
        value = compact_text(element.get(field), MAX_EVIDENCE_TEXT)

        if not value:
            continue

        if field == "accessible_name" and value == evidence.get("text"):
            continue

        evidence[field] = value

    section = element.get("section")

    if isinstance(section, dict) and section.get("heading"):
        evidence["section"] = compact_text(
            section["heading"],
            MAX_SECTION_TEXT,
        )

    if element.get("frame"):
        # Inside a frame (GAP-06): which one, so "the Pay button in the card frame" is told from the page's own.
        evidence["frame"] = compact_text(frame_label(element), MAX_SECTION_TEXT)

    return evidence


def frame_label(element):
    """The frame an element is in, in words: its frame path and the frame's address path ("" on the page)."""

    frame = str(element.get("frame") or "")
    if not frame:
        return ""
    path = urlparse(str(element.get("frame_url") or "")).path
    return f"{frame} ({path})" if path.strip("/") else frame


def to_json_lines(items):
    return "\n".join(json.dumps(item, ensure_ascii=False) for item in items)


def build_step_evidence(step):
    evidence = {
        "step": step["step"],
        "action": step["action"],
        "description": step["description"],
    }

    values = dict(step.get("arguments") or {})

    if not values and step.get("expected_value"):
        values["value"] = step["expected_value"]

    if not values and step.get("entered_value"):
        values["value"] = step["entered_value"]

    if not values and step.get("data_value"):
        values["value"] = step["data_value"]

    if values:
        evidence["values"] = values

    return evidence


def rule_key(step):
    action_type = step.get("action_type")

    if is_close_step(step):
        return "CLOSE"

    if action_type == "VERIFY" and (step.get("verify_kind") == "visible" or is_state_check(step)):
        return "VERIFY_VISIBLE"

    if action_type == "VERIFY" and step.get("verify_kind") == "reference":
        return "VERIFY_REFERENCE"

    return ACTION_RULE_ALIASES.get(action_type, action_type)


def action_rules_for(steps):
    """
    Rule lines for the action types present in `steps`, in catalog
    order. Unknown actions get no specific rule.
    """

    types = {rule_key(step) for step in steps}

    return "\n".join(
        line for action_type, line in ACTION_RULE_LINES.items()
        if action_type in types
    ) or "   - the element the step names"


def values_rule_for(steps, shown_clause):
    types = {step.get("action_type") for step in steps}
    rule = '3. "values" are the exact data the step uses.'

    if types & SHOWN_VALUE_ACTIONS:
        rule += " " + shown_clause

    if types & ENTERED_VALUE_ACTIONS:
        rule += (
            "\n   For Input, Press and Upload they are entered by the step"
            " and are NOT\n   shown on the element yet."
        )

    return rule


def is_close_step(step):
    """A Click whose action word is a close word (Close the popup, Dismiss the banner)."""

    return (step.get("action_type") == "CLICK"
            and " ".join(str(step.get("action") or "").lower().split()) in CLOSE_CONTROLS["words"])


def is_state_check(step):
    """A Verify of an element's state ("is not shown", "is disabled") naming the element, with no value."""

    return step.get("verify_kind") in STATE_KINDS and not step.get("expected_value")
