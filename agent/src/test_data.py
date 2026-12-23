"""
Test data in test steps: which values in a step are data - a product, a
size, a search term: values that change from run to run and need not be
in the crawl - and which are labels (fixed on-screen text naming the
element: a button, a heading). A data value becomes the generated
keyword's argument; its element is found from an example of its kind
(another product tile) when the value itself was never crawled.

Each quoted value of a step is decided by the first rule that applies:

    1. correction   the test folder's data_decisions.json says so
    2. marker       written between data markers: ||Cowboy VentTEK Western Boot||
                    (test_data.json "marker", default "||")
    3. value        the value of a Type / Select / Verify step (its
                    argument already)
    4. kind         the step names a data kind: Click on the product "X",
                    Click on the size "7" (test_data.json "data_kinds", plus
                    the application's crawl config "data_kinds")
    5. crawl        the crawl shows the value as one of several similar
                    items in the page content - product tiles, size
                    buttons, not menus or footers (crawl_scans.py) - else
                    it is a single element there: a label
    6. otherwise    a label

A Read step ("Read the "price" of the product") reads its value at run
time: its quotes name what it reads (labels). Only a value named with
its kind ("Read the "price" of the product ||Canyon Boot||") is data:
the item the value is read for.

The decisions and their reasons go to data_review.json next to the
generated files; a decision copied to <test folder>/data_decisions.json
with "data" true / false corrects it in later runs.

Usage (the decisions without a crawl - rules 1 to 4):
    python agent\\src\\test_data.py <test_case.json>
"""

import argparse
import copy
import json
import re
from pathlib import Path

import state_home
from urllib.parse import urlparse

from locator_actions import Lazy
from locator_agent import (
    ENTERED_VALUE_ACTIONS, NO_VALUE_ACTIONS, READ_ACTIONS, SHOWN_VALUE_ACTIONS, classify_action, described_value,
    extract_entered_value,
)
from test_case_format import normalize_test_case
from qe_common import extract_expected_value, extract_quoted_phrases, normalize_text, read_reference, tokenize_text


# ============================================================
# Configuration
# ============================================================


# In the test case's folder: the user's corrections of earlier decisions.
CORRECTIONS_FILE = "data_decisions.json"

# Next to the generated files: every decision with its reason.
REVIEW_FILE = "data_review.json"

# The data kind a name recorded earlier is read as: the general kind of an item was once named after one
# kind of shop; a decision, a step or an application's config written with the old name keeps working.
KIND_ALIASES = {"product": "item"}

# Steps with no element and no value (the catalog's: Open, Go back, a wait of a time), and key presses (the key is
# part of the action).
NO_DATA_ACTIONS = Lazy(lambda catalog: NO_VALUE_ACTIONS.value() | {"PRESS"})

# Section roles of site chrome (menus, header, footer).
CHROME_ROLES = {"navigation", "banner", "contentinfo", "menu", "menubar"}

URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", flags=re.IGNORECASE)


def canonical_kind(kind):
    """The kind a recorded kind name is read as (KIND_ALIASES), the name itself when it has no alias."""

    return KIND_ALIASES.get(kind, kind) if isinstance(kind, str) else kind


def load_config(path=None, extra_kinds=None):
    """
    The data settings: {"open", "close" (the marker), "kinds": {kind:
    {"step_words", "element_words"}}, "chrome_words", "min_repeated_items"}.
    extra_kinds (an application's "data_kinds") are added to the defaults.
    """

    raw = json.loads(Path(path or state_home.test_data_file()).read_text(encoding="utf-8"))
    marker = raw.get("marker") or "||"
    opening, closing = (marker.get("open"), marker.get("close")) if isinstance(marker, dict) else (marker, marker)
    kinds = {}

    for source in (raw.get("data_kinds") or {}, extra_kinds or {}):
        for kind, spec in source.items():
            if kind.startswith("//") or not isinstance(spec, dict):
                continue
            kind = canonical_kind(kind)
            entry = kinds.setdefault(kind, {"step_words": {kind}, "element_words": {kind}})
            entry["step_words"] |= {word.lower() for word in spec.get("step_words") or []}
            entry["element_words"] |= {word.lower() for word in spec.get("element_words") or []}

    return {
        "open": opening, "close": closing, "kinds": kinds,
        "chrome_words": {word.lower() for word in raw.get("chrome_words") or []},
        "min_repeated_items": int(raw.get("min_repeated_items", 3)),
    }


def app_data_kinds(test_case, configs_dir=None):
    """
    The "data_kinds" of the application's crawl config: the config whose
    start_url has the host of the test's URL (objective or steps).
    """

    host = None
    texts = [test_case.get("objective") or ""] + [s.get("description", "") for s in test_case.get("steps", [])]
    for text in texts:
        match = URL_PATTERN.search(str(text))
        if match:
            host = urlparse(match.group(0)).netloc.lower()
            break
    if not host:
        return {}

    for path in sorted(Path(configs_dir or state_home.shared_crawl_configs()).glob("*.json")):      # GAP-94
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(config, dict) and urlparse(str(config.get("start_url") or "")).netloc.lower() == host:
            return config.get("data_kinds") or {}
    return {}


# ============================================================
# The marker
# ============================================================

def _marker_pattern(config):
    return re.compile(re.escape(config["open"]) + r"\s*(.+?)\s*" + re.escape(config["close"]))


def marked_values(text, config):
    """The values written between data markers."""

    return [value for value in _marker_pattern(config).findall(str(text or "")) if value.strip()]


def unmark(text, config):
    """The text with each marked value quoted instead ("||X||" -> "\"X\"")."""

    return _marker_pattern(config).sub(lambda match: f'"{match.group(1)}"', str(text or ""))


def unmarked_test_case(test_case, config):
    """A copy of the test case with marked values quoted (the pipeline reads quotes)."""

    result = copy.deepcopy(test_case)
    if "objective" in result:
        result["objective"] = unmark(result["objective"], config)
    for step in result.get("steps", []):
        if isinstance(step, dict) and "description" in step:
            step["description"] = unmark(step["description"], config)
    if isinstance(result.get("expected_results"), list):
        result["expected_results"] = [unmark(text, config) for text in result["expected_results"]]
    return result


# ============================================================
# Kinds
# ============================================================

def kind_before(description, value, config):
    """
    The data kind named right before a quoted value ("of the product
    \"Canyon Boot\"": product), or None - how a Read step names the item
    it reads for ("Read \"price\" ... for the product" names none).
    """

    text = str(description or "")
    for form in (f'"{value}"', f"'{value}'"):
        at = text.find(form)
        if at >= 0:
            words = re.findall(r"[A-Za-z0-9]+", text[:at].lower())
            for kind, spec in config["kinds"].items():
                if words and words[-1] in spec["step_words"]:
                    return kind
    return None


def step_kind(description, value, config):
    """
    The data kind the step names for this value ("Click on the size
    \"7\"": size), or None. With several quoted values, a kind word goes
    with the nearest one.
    """

    text = str(description or "")
    quotes = [(match.start(), match.end(), match.group(1) or match.group(2))
              for match in re.finditer(r'"([^"]+)"|(?:^|(?<=\s))\'([^\']+)\'', text)]
    outside = text
    for start, end, _ in reversed(quotes):
        outside = outside[:start] + " " * (end - start) + outside[end:]

    best = None
    for match in re.finditer(r"[A-Za-z0-9]+", outside):
        word = match.group(0).lower()
        for kind, spec in config["kinds"].items():
            if word not in spec["step_words"]:
                continue
            # The quoted value nearest to the kind word.
            nearest = min(quotes, key=lambda quote: min(abs(match.start() - quote[1]), abs(quote[0] - match.end())),
                          default=None)
            if nearest is not None and normalize_text(nearest[2]) == normalize_text(value):
                distance = min(abs(match.start() - nearest[1]), abs(nearest[0] - match.end()))
                if best is None or distance < best[0]:
                    best = (distance, kind)
    return best[1] if best else None


def element_words(element):
    """Words of an element's classes and ids (its own, its parent's and grandparent's)."""

    words = set()
    for node in (element, element.get("parent") or {}, element.get("grandparent") or {}):
        attributes = node.get("attributes") or {}
        for value in list(node.get("classes") or []) + [node.get("id"), attributes.get("id"), attributes.get("class")]:
            words |= set(re.findall(r"[a-z]+", str(value or "").lower()))
    section = element.get("section") or {}
    words |= set(re.findall(r"[a-z]+", str(section.get("label") or "").lower()))
    return words


def element_signature(element):
    """
    The shape of an element: tag, role and the classes (without those
    holding digits: "size-7") of it, its parent and its grandparent.
    Similar items in a list (product tiles, size buttons) share it.
    """

    def classes(node):
        return tuple(sorted(c for c in node.get("classes") or [] if not re.search(r"\d", str(c))))

    parent, grandparent = element.get("parent") or {}, element.get("grandparent") or {}
    return (element.get("tag"), element.get("role"), classes(element),
            parent.get("tag"), classes(parent), grandparent.get("tag"), classes(grandparent))


def is_chrome(element, config):
    """In a menu, header, footer or breadcrumb: fixed site navigation, not content."""

    section = element.get("section") or {}
    if str(section.get("role") or "").lower() in CHROME_ROLES:
        return True
    return bool(element_words(element) & config["chrome_words"])


def matches_kind(words, kind, config):
    spec = config["kinds"].get(canonical_kind(kind))
    return bool(spec and words & spec["element_words"])


# ============================================================
# Decisions
# ============================================================

def load_corrections(path):
    """{(step, normalized value): data true / false} from a data_decisions.json."""

    path = Path(path)
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("decisions", []) if isinstance(raw, dict) else raw
    corrections = {}
    for entry in entries or []:
        if isinstance(entry, dict) and "data" in entry and entry.get("value") is not None:
            corrections[(str(entry.get("step")), normalize_text(entry["value"]))] = bool(entry["data"])
    return corrections


def text_decisions(test_case, config, corrections=None):
    """
    The decisions the step text settles (rules 1 to 4), per value:
    [{"step", "value", "data" (True / False / None: for the crawl to
    decide), "kind", "source", "reason", "action"}]. test_case: as
    written (with its markers).
    """

    corrections = corrections or {}
    decisions = []

    for index, step in enumerate(test_case.get("steps", []), start=1):
        if not isinstance(step, dict):
            continue
        number = step.get("step", index)
        written = str(step.get("description") or "")
        description = unmark(written, config)
        action = classify_action(step.get("action"), description)
        if action in NO_DATA_ACTIONS:
            continue
        marked = {normalize_text(value) for value in marked_values(written, config)}

        if action in READ_ACTIONS:
            # What a Read step reads is found at run time; a quote names
            # it. A value named with its kind ("of the product ||Canyon
            # Boot||") is the item it is read for: data. A marked value
            # without a kind ("is ||INR||") still names what is read.
            item = None
            for value in extract_quoted_phrases(description):
                kind = kind_before(description, value, config)
                if item is None and kind:
                    item = value
                    decisions.append(_corrected({
                        "step": number, "action": action, "value": value, "data": True, "kind": kind,
                        "source": "marker" if normalize_text(value) in marked else "kind",
                        "reason": f"the {kind or 'item'} the value is read for"}, corrections))
                else:
                    decisions.append({"step": number, "action": action, "value": value, "data": False, "kind": None,
                                      "source": "read", "reason": "a Read step reads its value at run time: "
                                                                  "the quote names what is read"})
            continue

        reference = read_reference(description)
        if reference and action in ENTERED_VALUE_ACTIONS | SHOWN_VALUE_ACTIONS:
            decisions.append({"step": number, "action": action, "value": reference["phrase"], "data": True,
                              "kind": None, "source": "value",
                              "reason": f"the value read in step {reference['step']}: its Read variable at run time"})
            continue

        if action in ENTERED_VALUE_ACTIONS or action in SHOWN_VALUE_ACTIONS:
            # The step's value is its argument already; a marked value is it.
            given = str(step.get("data") or "").strip()
            value = next((v for v in marked_values(written, config)), "") or given or (
                extract_entered_value(description, action, {}) if action in ENTERED_VALUE_ACTIONS
                else extract_expected_value(description, action))
            if not value:
                continue
            decision = {"step": number, "action": action, "value": value, "data": True, "kind": None,
                        "source": "marker" if normalize_text(value) in marked else "value",
                        "reason": "marked as data" if normalize_text(value) in marked
                        else f"the value of a {step.get('action') or action.title()} step"}
            decisions.append(_corrected(decision, corrections))
            continue

        for value in extract_quoted_phrases(description):
            kind = step_kind(description, value, config)
            decision = {"step": number, "action": action, "value": value, "data": None, "kind": kind,
                        "source": None, "reason": None}
            if normalize_text(value) in marked:
                decision.update(data=True, source="marker", reason="marked as data")
            elif kind:
                decision.update(data=True, source="kind", reason=f"the step names a {kind}")
            decisions.append(_corrected(decision, corrections))
            if decision["data"]:
                break   # one data value per step: the others are labels
    return decisions


def _corrected(decision, corrections):
    key = (str(decision["step"]), normalize_text(decision["value"]))
    if key in corrections:
        data = corrections[key]
        decision.update(data=data, source="correction",
                        reason=f"{CORRECTIONS_FILE} says {'data' if data else 'a label'}")
    return decision


def settle(decisions):
    """Values no rule decided (no crawl evidence): labels."""

    for decision in decisions:
        if decision["data"] is None:
            decision.update(data=False, source="none", reason="no rule makes it data: a label")
    return decisions


def steps_without_value(test_case, config=None):
    """
    [{"step", "described"}] of the typing steps that describe their value
    instead of giving it ("Type the email in the "Email" field": no
    quoted value, no ||marked|| value; locator_agent.described_value).
    The value is not in the test case, so the build cannot invent it.
    """

    config = config or load_config()
    missing = []
    for step in test_case.get("steps") or []:
        description = str(step.get("description") or "")
        if marked_values(description, config) or str(step.get("data") or "").strip():
            continue
        described = described_value(description, classify_action(step.get("action"), description))
        if described:
            missing.append({"step": step.get("step"), "described": described})
    return missing


def data_for_steps(decisions):
    """{step: the data decision} - at most one value per step."""

    found = {}
    for decision in decisions:
        if decision["data"] and str(decision["step"]) not in found:
            found[str(decision["step"])] = decision
    return found


def apply_to_test_case(test_case, decisions, config):
    """
    The test case the pipeline reads: marked values quoted, and each step
    with data: "data" (the value), "data_kind", "data_example" (the
    crawled element standing for it when the value was not crawled).
    """

    result = unmarked_test_case(test_case, config)
    by_step = data_for_steps(decisions)
    for index, step in enumerate(result.get("steps", []), start=1):
        if not isinstance(step, dict):
            continue
        decision = by_step.get(str(step.get("step", index)))
        if decision is None or decision["source"] == "value":
            continue    # a step value: read from the step as before
        step["data"] = decision["value"]
        if decision.get("kind"):
            step["data_kind"] = decision["kind"]
        if decision.get("example"):
            step["data_example"] = decision["example"]["text"]
    return result


def review(decisions, config, test_case_file=None):
    """The data_review.json content: every decision with its reason and how to correct it."""

    folder = Path(test_case_file).parent if test_case_file else None
    return {
        "//": (f"Which values are test data (keyword arguments) and which are labels. To correct one, copy it "
               f"to {folder / CORRECTIONS_FILE if folder else CORRECTIONS_FILE} as "
               '{"decisions": [{"step": 11, "value": "...", "data": false}]}. '
               f"Mark a value as data in the step itself with {config['open']}value{config['close']}."),
        "decisions": [
            {key: value for key, value in decision.items() if value is not None}
            for decision in decisions
        ],
    }


# ============================================================
# Command line
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Test data decisions of a test case (no crawl).")
    parser.add_argument("test_case")
    parser.add_argument("--config", help="data settings (default: the installation's test_data.json)")
    args = parser.parse_args(argv)

    test_case = normalize_test_case(json.loads(Path(args.test_case).read_text(encoding="utf-8")))
    config = load_config(args.config, app_data_kinds(test_case))
    corrections = load_corrections(Path(args.test_case).parent / CORRECTIONS_FILE)
    for decision in settle(text_decisions(test_case, config, corrections)):
        state = "DATA " if decision["data"] else "label"
        kind = f" ({decision['kind']})" if decision.get("kind") else ""
        print(f"step {decision['step']}: {state} {decision['value']!r}{kind} - {decision['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
