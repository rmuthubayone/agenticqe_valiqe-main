"""
Step reading: how the build understands each step of a test case, read
once by code (Enrich test cases) and written to step_reading.json next
to the generated files, so a person sees it and the later stages agree
on it - Identify pages and Find elements take a step's field labels and
value the same way (locator_agent.quoted_parts / extract_entered_value).

Each step gets:

    action_type   from the action catalog (Click, Type, Select, Verify ...)
    labels        the quoted labels naming a typing step's field ("Pin" field)
    quoted        the other quoted phrases (what the element shows, or the
                  typed value)
    value         the value typed, selected or verified ("" when none)
    place         where the element is ("in the dialog")
    target        the words naming the element
    status        READY, NEEDS_DATA, UNCLEAR or CANT_AUTOMATE, with a reason

A step that needs data (a typing step describing its value instead of
giving it) or cannot be automated (it acts outside the browser: catalog
"not_automatable") stops the build; all such steps of the test are
asked about together, in one list. An unclear step (an action word not
in the catalog, or an action on an element the step does not name) is
only warned about: the later stages may still place it.

Usage (the reading of a test case, without a crawl):
    python agent\\src\\step_reading.py <test_case.json>
"""

import argparse
import json
import re
from pathlib import Path

from locator_actions import action_catalog, Lazy
from locator_agent import (
    ENTERED_VALUE_ACTIONS,
    SHOWN_VALUE_ACTIONS,
    UNKNOWN_ACTION,
    classify_action,
    described_value,
    extract_entered_value,
    quoted_parts,
    target_tokens,
)
from qe_common import extract_expected_value, split_place
from test_case_format import normalize_test_case
from test_data import load_config, marked_values


# ============================================================
# Configuration
# ============================================================

READING_FILE = "step_reading.json"

READY = "READY"
NEEDS_DATA = "NEEDS_DATA"
UNCLEAR = "UNCLEAR"
CANT_AUTOMATE = "CANT_AUTOMATE"
STOPPING = (NEEDS_DATA, CANT_AUTOMATE)

_OUTSIDE_BROWSER = Lazy(lambda catalog: load_outside_browser(catalog))


def vocabulary():
    """(element actions, no-element actions, outside-browser phrases) of the action catalog the installation uses:
    the one cached reader of locator_actions (action_catalog), so the sets are the ones the locator computes."""

    catalog = action_catalog()
    return catalog["element_required"], catalog["no_element"], _OUTSIDE_BROWSER.value()


def load_outside_browser(catalog):
    """[(compiled phrase, reason)] of the catalog's "not_automatable" phrases."""

    found = []
    for entry in catalog.get("not_automatable") or []:
        words = [w for w in str(entry.get("words") or "").lower().split() if w]
        if words:
            pattern = re.compile(r"(?<![a-z0-9])" + r"\s+".join(map(re.escape, words)) + r"(?![a-z0-9])")
            found.append((pattern, str(entry.get("why") or "it is done outside the browser")))
    return found



# ============================================================
# One step
# ============================================================

def outside_browser(description):
    """Why the step is done outside the browser (catalog "not_automatable"), else ""."""

    text = " ".join(str(description or "").lower().split())
    return next((why for pattern, why in vocabulary()[2] if pattern.search(text)), "")


def read_step(step, config=None):
    """The reading of one normalized step (see the module docstring)."""

    config = config or load_config()
    description = str(step.get("description") or "")
    action_type = classify_action(step.get("action"), description)
    parts = quoted_parts(description)
    marked = marked_values(description, config)
    _, place = split_place(description)

    if action_type in ENTERED_VALUE_ACTIONS:
        value = extract_entered_value(description, action_type, {})
    elif action_type in SHOWN_VALUE_ACTIONS:
        value = extract_expected_value(description, action_type) or ""
    else:
        value = ""
    marker = config.get("marker") or "||"
    value = value.replace(marker, "").strip()

    labels = [phrase for phrase, label, _ in parts if label] if action_type in ENTERED_VALUE_ACTIONS else []
    if any(label in place for label in labels):
        place = ""      # "in the "Pin" field" names the field, not where it is
    reading = {
        "step": step.get("step"),
        "description": description,
        "action_type": action_type,
        "labels": labels,
        "quoted": [phrase for phrase, label, _ in parts
                   if not label or action_type not in ENTERED_VALUE_ACTIONS],
        "value": value or (marked[0] if marked else ""),
        "place": place,
        "target": [] if action_type in vocabulary()[1] else
                  sorted(target_tokens({"description": description, "action_type": action_type})),
    }
    reading["status"], reading["reason"] = readiness(step, reading, marked)
    return reading


def readiness(step, reading, marked):
    """(status, reason) of a step: what keeps the build from automating it, if anything."""

    description = reading["description"]
    why = outside_browser(description)
    if why:
        return CANT_AUTOMATE, why
    described = "" if marked or str(step.get("data") or "").strip() else \
        described_value(description, reading["action_type"])
    if described:
        return NEEDS_DATA, f"the step gives no value to type, only \"{described}\""
    if reading["action_type"] == UNKNOWN_ACTION:
        return UNCLEAR, f"the action word \"{step.get('action')}\" is not in the action catalog"
    if (reading["action_type"] in vocabulary()[0] and not reading["target"] and not reading["quoted"]
            and not reading["labels"] and not marked):
        return UNCLEAR, "the step names no element to act on"
    return READY, ""


# ============================================================
# A test case
# ============================================================

def read_test_case(test_case, config=None):
    """[reading] of every step of a normalized test case."""

    config = config or load_config()
    return [read_step(step, config) for step in test_case.get("steps") or [] if isinstance(step, dict)]


def questions(readings):
    """
    What a person must answer before the build goes on: [{"step",
    "status", "question"}] of the steps that stop it (needs data, cannot
    be automated) and those that are unclear.
    """

    asks = {
        NEEDS_DATA: "give the value in the step, in quotes or between data markers (||value||)",
        CANT_AUTOMATE: "do this step by hand, or remove it from the automated test",
        UNCLEAR: "name the element the step acts on, as it shows on the page",
    }
    return [{"step": r["step"], "status": r["status"], "reason": r["reason"], "question": asks[r["status"]]}
            for r in readings if r["status"] != READY]


def summary(readings):
    """{status: count} of the readings."""

    counts = {}
    for reading in readings:
        counts[reading["status"]] = counts.get(reading["status"], 0) + 1
    return counts


def save_reading(out, readings):
    """Writes <out>/step_reading.json; returns its path."""

    path = Path(out) / READING_FILE
    path.write_text(json.dumps({"summary": summary(readings), "questions": questions(readings),
                                "steps": readings}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


# ============================================================
# Main
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="How the build reads each step of a test case")
    parser.add_argument("test_case", type=Path)
    args = parser.parse_args(argv)

    test_case = normalize_test_case(json.loads(args.test_case.read_text(encoding="utf-8")))
    readings = read_test_case(test_case)
    for reading in readings:
        status = reading["status"] + (f" - {reading['reason']}" if reading["reason"] else "")
        print(f"{reading['step']}: {reading['action_type']} target={reading['target']} "
              f"labels={reading['labels']} value={reading['value']!r} place={reading['place']!r} {status}")
    print(json.dumps(summary(readings)))


if __name__ == "__main__":
    main()
