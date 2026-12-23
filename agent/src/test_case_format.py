"""
Test case format: steps are plain sentences, the action of each step is
the action word it uses (agent/src/action_catalog.json "words").

    {
        "objective": "Verify that a user can change the shipping country ...",
        "steps": [
            "Open the application.",
            "Wait for the \"we ship to India\" popup overlay to appear.",
            "Below size, Click 7"
        ],
        "expected_results": ["Application is opened.", "Popup is displayed."]
    }

The action of a step is the catalog word that comes first in it (Click,
Select, Enter, Verify ...; "clicks", "selected" count too), the longest
word when two start at the same place. Words inside quotes or data
markers ("Open", ||Save||) are values, not actions. A step with no
action word is reported, never guessed.

Several data sets make one data-driven test, a test per data set: an
optional "data_sets": [{"name": "Gold customer", "Email": "..."}, ...],
each field named by its data field or column (publish_engine.py).

The older format, steps as {"step", "action", "description"}, is still
read: a step's own "action" is kept. normalize_test_case() turns either
format into that form, which the agents read.

Usage:
    python agent\\src\\test_case_format.py <test case .json> ...
        prints each step's action
    python agent\\src\\test_case_format.py <test case .json> ... --convert
        rewrites older-format files as plain sentences (only when every
        step's own action is the one its sentence gives)
"""

import argparse
import copy
import json
import re
import sys
from pathlib import Path

import locator_actions
import state_home


# ============================================================
# Configuration
# ============================================================


# Endings an action word may carry: "clicks", "selected", "verifies".
WORD_ENDINGS = r"(?:s|es|d|ed|ing)?"

# Quoted values: "..." and curly quotes (single quotes are apostrophes too).
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”")

FIELD_ORDER = ("objective", "preconditions", "steps", "expected_results")


# ============================================================
# Action catalog
# ============================================================

def load_catalog(path=None):
    """{"words": [(word, action type)], "verify_phrases": (...)} of the action catalog."""

    catalog = locator_actions.catalog_file_data(path)

    words = []
    for action_type, spec in catalog["actions"].items():
        if action_type.startswith("//") or not isinstance(spec, dict):
            continue
        for word in spec.get("words", []):
            words.append((" ".join(word.lower().split()), action_type))

    phrases = tuple((catalog.get("verify_phrases") or {}).get("phrases") or ())

    def lowered(listed):
        return tuple(dict.fromkeys(" ".join(str(w).lower().split()) for w in listed or ()))

    def section_words(listed):
        # A name instead of a list: that catalog section's "words" (a dotted name: a section inside it).
        if isinstance(listed, str):
            section = catalog
            for part in listed.split("."):
                section = section.get(part) if isinstance(section, dict) else None
            listed = section.get("words") if isinstance(section, dict) else ()
        return lowered(listed)

    # Actions the catalog names by what the step says, not by an action word of its own ("Switch to the new tab":
    # a switching word and a word naming the browser's new tab): read when no action word is found.
    named = []
    for action_type, spec in catalog["actions"].items():
        if action_type.startswith("//") or not isinstance(spec, dict):
            continue
        ways = spec.get("refines")
        for way in [ways] if isinstance(ways, dict) else [w for w in ways or () if isinstance(w, dict)]:
            if "UNKNOWN" in (way.get("actions") or ()) and way.get("action_words") and way.get("words"):
                named.append((action_type, lowered(way["action_words"]), section_words(way["words"]),
                              section_words(way.get("also_words"))))
    return {"words": words, "verify_phrases": phrases, "named": named}


def data_markers(path=None):
    """(open, close) data markers of test_data.json (default ||)."""

    try:
        marker = json.loads(Path(path or state_home.test_data_file()).read_text(encoding="utf-8")).get("marker", "||")
    except (OSError, ValueError):
        marker = "||"

    if isinstance(marker, dict):
        return marker.get("open", "||"), marker.get("close", "||")

    return str(marker), str(marker)


_CATALOG = None
_MARKERS = None


def _defaults():
    global _CATALOG, _MARKERS
    if _CATALOG is None:
        _CATALOG, _MARKERS = load_catalog(), data_markers()
    return _CATALOG, _MARKERS


# ============================================================
# Action of a step
# ============================================================

def _blank_values(text, markers):
    """The text with quoted and marked values replaced by spaces (same length)."""

    def blank(match):
        return " " * len(match.group(0))

    text = QUOTED.sub(blank, text)
    opening, closing = markers
    if opening and closing:
        pattern = re.escape(opening) + r".*?" + re.escape(closing)
        text = re.sub(pattern, blank, text)
    return text


def infer_action(text, catalog=None, markers=None):
    """
    (action word as written, action type) of a step sentence, or
    (None, None) when it has no action word.

    infer_action("Below size, Click 7") -> ("Click", "CLICK")
    """

    default_catalog, default_markers = _defaults() if catalog is None or markers is None else (None, None)
    catalog = catalog or default_catalog
    markers = markers or default_markers

    text = str(text or "")
    searched = _blank_values(text, markers).lower()
    best = None

    for word, action_type in catalog["words"]:
        pattern = r"(?<![\w])" + r"\s+".join(map(re.escape, word.split())) + WORD_ENDINGS + r"(?![\w])"
        match = re.search(pattern, searched)
        if match is None:
            continue
        key = (match.start(), -(match.end() - match.start()))
        if best is None or key < best[0]:
            best = (key, match, action_type)

    if best is None:
        return _named_action(text, searched, catalog)

    _, match, action_type = best
    written = text[match.start():match.end()]
    written = written[:1].upper() + written[1:]

    # "Check that the total is shown" verifies, it does not tick a box.
    rest = " ".join(text[match.start():].lower().split())
    if action_type == "CHECK" and rest.startswith(catalog["verify_phrases"]):
        action_type = "VERIFY"

    return written, action_type


def _find_word(searched, words):
    """The first (earliest) match of any of the words as whole words in the text, or None."""

    found = [re.search(r"(?<![\w-])" + r"\s+".join(map(re.escape, word.split())) + r"(?![\w-])", searched)
             for word in words]
    found = [m for m in found if m]
    return min(found, key=lambda m: (m.start(), -(m.end() - m.start()))) if found else None


def _named_action(text, searched, catalog):
    """(action word as written, action type) of a step with no catalog action word that the catalog names by what
    it says (catalog "refines" of UNKNOWN: "Switch to the new tab" -> ("Switch", "NEW_TAB")); else (None, None)."""

    for action_type, action_words, words, also_words in catalog.get("named") or ():
        word = _find_word(searched, action_words)
        if word is None or _find_word(searched, words) is None:
            continue
        if also_words and _find_word(searched, also_words) is None:
            continue
        written = text[word.start():word.end()]
        return written[:1].upper() + written[1:], action_type
    return None, None


# ============================================================
# Test case forms
# ============================================================

def step_text(step):
    """The sentence of a step in either format."""

    if isinstance(step, dict):
        return str(step.get("description") or "").strip()
    return str(step or "").strip()


def normalize_test_case(test_case, catalog=None, markers=None):
    """
    A copy with every step as {"step", "action", "description"} (the
    form the agents read). A step's own action is kept; else the action
    is inferred from its sentence ("" when it has none: see problems()).
    """

    result = copy.deepcopy(test_case)
    steps = []

    for index, step in enumerate(test_case.get("steps") or [], start=1):
        if isinstance(step, dict):
            entry = copy.deepcopy(step)
            entry.setdefault("step", index)
            entry["description"] = step_text(step)
            if not str(entry.get("action") or "").strip():
                entry["action"] = infer_action(entry["description"], catalog, markers)[0] or ""
        else:
            text = step_text(step)
            entry = {"step": index, "action": infer_action(text, catalog, markers)[0] or "",
                     "description": text}
        steps.append(entry)

    result["steps"] = steps
    return result


def steps_without_action(normalized):
    """Problems of the steps of a normalized test case that have no action word."""

    return [f"step {s['step']} has no action word (Open, Click, Enter, Select, Verify, Wait ...): "
            f"{s['description']!r}" for s in normalized.get("steps") or [] if not s.get("action")]


def describe_steps(test_case, catalog=None, markers=None):
    """
    [{"step", "text", "action", "action_type", "inferred", "own_action"}] of a
    test case: "action" is the step's own action (older format) or the
    inferred one; "inferred" what its sentence gives.
    """

    rows = []
    for index, step in enumerate(test_case.get("steps") or [], start=1):
        text = step_text(step)
        written, action_type = infer_action(text, catalog, markers)
        own = str(step.get("action") or "").strip() if isinstance(step, dict) else ""
        rows.append({"step": index, "text": text, "action": own or written, "action_type": action_type,
                     "inferred": written, "own_action": own or None})
    return rows


def problems(test_case, catalog=None, markers=None):
    """Plain-language problems that stop a test case from being built ([] when none)."""

    found = []
    if not isinstance(test_case, dict):
        return ["a test case is a JSON object"]
    if not str(test_case.get("objective") or "").strip():
        found.append("the objective is empty")
    steps = test_case.get("steps")
    if not isinstance(steps, list) or not steps:
        return found + ["there are no steps"]
    for row in describe_steps(test_case, catalog, markers):
        if not row["text"]:
            found.append(f"step {row['step']} is empty")
        elif not row["action"]:
            found.append(f"step {row['step']} has no action word (Open, Click, Enter, Select, "
                         f"Verify, Wait ...): {row['text']!r}")
    expected = test_case.get("expected_results", [])
    if not isinstance(expected, list) or not all(isinstance(e, str) for e in expected):
        found.append("expected_results is a list of sentences")
    return found


def simple_test_case(test_case):
    """The test case with its steps as plain sentences (step numbers and actions left out)."""

    result = {}
    for field in FIELD_ORDER:
        if field == "steps":
            result["steps"] = [step_text(s) for s in test_case.get("steps") or []]
        elif field in test_case:
            result[field] = test_case[field]
    for field, value in test_case.items():
        if field not in result:
            result[field] = value
    return result


def conversion_conflicts(test_case, catalog=None, markers=None):
    """Steps whose own action is not the one their sentence gives (converting would change them)."""

    conflicts = []
    for row in describe_steps(test_case, catalog, markers):
        if row["own_action"] and (row["inferred"] or "").lower() != row["own_action"].lower():
            conflicts.append(f"step {row['step']}: own action {row['own_action']!r}, "
                             f"the sentence gives {row['inferred']!r}: {row['text']!r}")
    return conflicts


# ============================================================
# Command line
# ============================================================

# ============================================================
# The test cases of a folder (orchestrator's batch and the portal's lists: NEW-198 - listing them needs
# no more than this light module, so a portal's first list never imports the whole pipeline)
# ============================================================

TEST_CASE_NAME = "test_case.json"


def test_name(test_case_file):
    """
    A test's name: its folder (input/test_cases/<test>/test_case.json),
    or the file name for a test case file named otherwise.
    """

    test_case_file = Path(test_case_file)

    if test_case_file.name == TEST_CASE_NAME:
        return test_case_file.resolve().parent.name

    return test_case_file.stem


def is_test_case(path):
    """True for a JSON file holding a test case (a "steps" list)."""

    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return False

    return isinstance(data, dict) and isinstance(data.get("steps"), list)


def find_test_cases(tests_dir, skip=()):
    """
    ([(name, test case file)], errors) of a tests folder: every JSON file
    in it or in one of its sub-folders that holds a test case (a "steps"
    list), whatever its name - all the tests in one folder, or one folder
    per test. Other JSON files (the data decisions kept next to a test)
    are left out. The name is test_name's: the file's own, the folder's
    for a test_case.json. Two tests of one name: an error (their outputs
    would be one folder). skip: names left out of the batch (--exclude): tests of
    these names are not listed and cannot clash, so another application's
    "Abstract" does not stop this one's run.
    """

    tests_dir = Path(tests_dir)
    skip = set(skip)

    if not tests_dir.is_dir():
        return [], [f"no tests folder {tests_dir}"]

    files = sorted(tests_dir.glob("*.json")) + sorted(tests_dir.glob("*/*.json"))
    found, errors, names = [], [], {}

    for path in files:
        if not is_test_case(path):
            continue

        name = test_name(path)

        if name in skip:
            continue

        if name in names:
            errors.append(f"two tests named {name!r}: {names[name]} and {path} - rename one")
            continue

        names[name] = path
        found.append((name, path))

    return found, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="Show or convert test case steps and their actions.")
    parser.add_argument("files", nargs="+")
    parser.add_argument("--convert", action="store_true",
                        help="rewrite older-format files with plain-sentence steps")
    args = parser.parse_args(argv)

    failed = False
    for name in args.files:
        path = Path(name)
        test_case = json.loads(path.read_text(encoding="utf-8"))
        print(f"{path}:")
        for row in describe_steps(test_case):
            action = row["inferred"] or "-- no action word --"
            print(f"  {row['step']:>3}. [{action} / {row['action_type'] or '?'}] {row['text']}")
        issues = problems(test_case)
        for issue in issues:
            print(f"  PROBLEM {issue}")
        if not args.convert:
            failed = failed or bool(issues)
            continue
        conflicts = conversion_conflicts(test_case)
        if conflicts or issues:
            for conflict in conflicts:
                print(f"  NOT CONVERTED {conflict}")
            failed = True
            continue
        path.write_text(json.dumps(simple_test_case(test_case), indent=4, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        print("  converted")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
