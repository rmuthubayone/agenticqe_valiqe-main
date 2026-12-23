"""
Concrete steps: an abstract test case ("Log in", "Proceed to payment")
rewritten by Claude as steps the pipeline can build ("Click on "My
Account"", "Type ||me@example.com|| in the Email field", "Click on "Sign
In" in the dialog"), from the crawled pages only.

The abstract test case is never changed. Claude proposes the steps of
each abstract step; code checks every proposed step against the scans
(the page and state it names were crawled, its control is in that state,
its quoted text is the control's, a Type step's control takes text, the
step's test data ||values|| are kept). The person approves, edits or
rejects each abstract step's proposal (the platform's Test cases page),
and the approved steps are saved as a new test case.

Two Claude calls on the user's Claude plan (activity "concrete_steps",
plan-based usage): the pages the test goes through, from the crawl's
page types; then the steps, from those pages' states and controls (the
crawl of each page type that recorded the most states). A third call
only when a proposal failed a check: Claude answers again for those
steps, told the checks' problems (repair_proposals); what still fails is
the person's to decide. A quoted place ('under "To"') is checked on the
page, not as the control's text.

A page type's crawl stands for every page of that type: an item or
option the test names that the crawl does not show (a product not
crawled, a size the crawled product lacks) is written as ||test data||
with its kind (the data kinds of test_data.json and the application's
crawl config: "the product ||X||", "the size ||1K||") and acts on a
control of that kind there; the later stages find an item of the kind in
its place and the run uses the value. Such a value must name its kind.

In a build (orchestrator.py, before Enrich test cases): code finds the
abstract steps (abstract_steps: no model); only a test with one is
converted, once per version of its steps (the same proposals file the
platform shows and decides). The build uses a copy: each step as the
person decided it, else an abstract step's proposal that passed every
check with no question from Claude; an abstract step with neither stops
the build until a person decides it (build_case). A step code finds
concrete is kept as written, unless Claude wrote several steps for it and
every one passed the checks (rewritten: "Add another item: ||X|| with
a quantity of ||Y||" starts with an action word but is four steps). With
--again-for-new-pages (the build's Make concrete setting on), such a step
is proposed again once the crawl has pages the proposals were not made
with - a discovery run's capture of the page the step needs - the
person's decisions on the other steps kept. A page captured in another
test's run (--test: this test's name) is not a new page for it.

Usage:
    python agent\\src\\concrete_steps.py --test-case <abstract test case .json>
        [--scans-dir agent\\input\\pages] [--out <proposals .json>]
        default out: agent\\generated\\<test name>\\concrete_steps.json
    python agent\\src\\concrete_steps.py --out <proposals .json> --decide 3 accept
    python agent\\src\\concrete_steps.py --out <proposals .json> --decide 3 edit "Click on \\"Sign In\\""
    python agent\\src\\concrete_steps.py --out <proposals .json> --decide 3 reject
    python agent\\src\\concrete_steps.py --test-case <file> --scans-dir <crawl> --out <proposals .json>
        --build <converted test case .json> --build-info <info .json> [--again-for-new-pages]
        [--test <test name>]
        a build's copy: written only when a step is abstract (build_case)
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import crawl_scans
import dom_pruner
import locator_actions
import model_backend
import model_usage
import prompts
import test_case_format
import test_data
from qe_common import overrides_for
import state_home
from workspace import crawl_configs_dir, generated_dir, input_dir


# ============================================================
# Configuration
# ============================================================

AGENT_DIR = Path(__file__).resolve().parent.parent
PROPOSALS_FILE = "concrete_steps.json"
ACTIVITY = "concrete_steps"

MAX_PAGES = 10                 # crawled pages Claude may pick for one test
MAX_PER_TYPE = 3               # crawls of one page type offered (the ones with the most states), journeys aside
MAX_REACHED = 12               # crawl actions listed per crawl offered
MAX_FIELDS = 20              # dialogs and form fields listed per crawl offered
MAX_STATES = 15                # states listed per page type
MAX_CONTROLS = 120             # controls listed per state (new ones only after the first)
MAX_ALIKE = 6                  # controls of one kind in one area listed before "N more"
MAX_RELEVANT = 10              # more of them listed when their text shares a word with the test
MAX_LABEL = 70                 # characters of a control's label
LONG_PAGE = 2000               # px: a page this tall has a top and a bottom worth telling apart
PAGE_TOP = 200                 # px: a control ending above this is at the page top (a header)
PAGE_BOTTOM = 0.85             # share of the page's height: a control starting below it is at the bottom
# A build's abstract steps made concrete by Claude (orchestrator.py, Enrich test cases). Off here: a
# command-line build or a test calls no Claude - proposals made earlier still apply, other abstract
# steps are built as written; the platform's Agent settings turn it on.
CONVERT_IN_BUILD = False

_SET = overrides_for("concrete_steps.py", {"CONVERT_IN_BUILD": CONVERT_IN_BUILD})
CONVERT_IN_BUILD = _SET["CONVERT_IN_BUILD"]

DECISIONS = ("accept", "edit", "reject")

# A step is abstract (abstract_steps) when it has no action word, a second
# action after "and" / "then" / a comma (an action word, or a verb the
# action catalog's "abstract_steps" lists), an Open step naming several
# places and no address, or an acting step whose target is only a vague
# word (the catalog's list) with nothing quoted and no test data.
JOINERS = re.compile(r"\s*(?:,|\band\b|\bthen\b)\s*", re.I)
SEVERAL_PLACES = re.compile(r"\band\b|\bthen\b|→|>", re.I)
ADDRESS = re.compile(r"https?://", re.I)
DATA_MARK = re.compile(r"\|\|[^|]*\|\|")
NAMING_ACTIONS = {"VERIFY", "WAIT"} | crawl_scans.NO_TARGET_ACTIONS   # need no control named in the step
TEXT_ACTIONS = {"INPUT", "CLEAR"}
CHECK_ACTIONS = {"CHECK", "UNCHECK"}
EDITABLE_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}
NOT_TYPED = {"checkbox", "radio", "submit", "button", "reset", "image", "file", "hidden"}
CHECKABLE_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
DIALOG_ROLES = {"dialog", "alertdialog"}

# What Claude makes of an abstract step (the prompt's OUTCOME): any other
# than concrete leaves it to a person, with Claude's question.
OUTCOMES = ("concrete", "needs_data", "outside_browser", "unclear")
ASKED = {"needs_data": "which values should the test use?", "outside_browser": "it is done outside the browser",
         "unclear": "the pages do not show how to do it"}

PAGES_SCHEMA = {
    "type": "object",
    "properties": {"pages": {"type": "array", "items": {"type": "string"}}},
    "required": ["pages"],
}

STEPS_SCHEMA = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step": {"type": "integer"},
                    "concrete": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "page": {"type": "string"},
                                "state": {"type": "integer"},
                                "control": {"type": "string"},
                            },
                            "required": ["text", "page", "state", "control"],
                        },
                    },
                    "outcome": {"type": "string", "enum": list(OUTCOMES)},
                    "question": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["step", "concrete"],
            },
        },
    },
    "required": ["steps"],
}


# ============================================================
# Small helpers
# ============================================================

def load(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def save(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False)


def clip(text, limit=MAX_LABEL):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def plain(text):
    """Text compared case, spaces and quote styles aside."""

    text = re.sub(r"[‘’“”]", "'", str(text or ""))
    return " ".join(text.lower().split())


def data_values(text):
    """The ||values|| (test data) of a step sentence."""

    opened, closed = test_case_format.data_markers()
    return re.findall(re.escape(opened) + r"(.+?)" + re.escape(closed), text or "")


def quoted(text):
    """The "quoted" texts of a step sentence (the visible text it names)."""

    return [q for pair in re.findall(r'"([^"]+)"|“([^”]+)”', text or "") for q in pair if q]


# A quoted text after one of these words says where the control is ('under "To"', 'in the "Payment" dialog').
PLACE_BEFORE = re.compile(r"\b(?:under|in|on|within|inside|below|above|beside|near|next\s+to)\s+(?:the\s+)?$", re.I)


def place_quotes(text):
    """
    The quoted texts of a step that say where its control is (PLACE_BEFORE), not what the control shows:
    never the first one, which is what the step acts on ('Click on "Sign In"', 'Type ... in the "Email" field').
    """

    text = text or ""
    found = list(re.finditer(r'"([^"]+)"|“([^”]+)”', text))
    return [m.group(1) or m.group(2) for m in found[1:] if PLACE_BEFORE.search(text[:m.start()])]


def on_state(text, controls):
    """Whether the text is a whole phrase of the state's controls (their labels, or the text near them)."""

    shown = " | ".join(plain(" ".join((label_of(e), e.get("nearby_text") or ""))) for e in controls.values())
    return re.search(r"(?<!\w)" + re.escape(plain(text)) + r"(?!\w)", shown) is not None


# ============================================================
# The crawl: page types, their states and controls
# ============================================================

def label_of(element):
    return element.get("text") or element.get("accessible_name") or element.get("placeholder") or ""


def kind_of(element):
    return " ".join(dict.fromkeys(filter(None, (element.get("role") or element.get("tag"), element.get("type")))))


def area_of(element):
    section = element.get("section") or {}
    name = section.get("label") or section.get("heading") or ""
    return " ".join(filter(None, (section.get("role"), repr(clip(name, 40)) if name else "",
                                  element.get("_place") or "")))


def mark_places(controls):
    """
    Each control's place on a long page, from its position: at the page
    top (a header) or at the page bottom (a footer) - a footer link is a
    shortcut, not the route a step names. A dialog's controls are its own.
    """

    bottoms = [(e.get("rect") or {}).get("y", 0) + (e.get("rect") or {}).get("height", 0) for e in controls.values()]
    height = max(bottoms, default=0)
    if height < LONG_PAGE:
        return controls
    for element in controls.values():
        rect = element.get("rect") or {}
        if (element.get("section") or {}).get("role") in DIALOG_ROLES or "y" not in rect:
            continue
        if rect["y"] + rect.get("height", 0) <= PAGE_TOP:
            element["_place"] = "at the page top"
        elif rect["y"] >= height * PAGE_BOTTOM:
            element["_place"] = "at the page bottom (footer)"
    return controls


def is_field(element):
    """A form field: typed into, picked from or checked."""

    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    kind = str(element.get("type") or "").lower()
    return ((tag in ("input", "textarea", "select") and kind not in ("submit", "button", "reset", "image", "hidden"))
            or role in EDITABLE_ROLES | CHECKABLE_ROLES | {"listbox"})


def is_control(element):
    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    return (tag in dom_pruner.INTERACTIVE_TAGS or role in dom_pruner.INTERACTIVE_ROLES) and bool(label_of(element))


def scan_controls(scan_file):
    """The controls of one scan (pruned like the pipeline's), by key."""

    try:
        raw = dom_pruner.extract_elements(load(scan_file))
    except (OSError, ValueError):
        return {}
    elements = dom_pruner.normalize_elements(raw)
    kept = dom_pruner.prune(elements)[0]
    return mark_places({e["key"]: e for e in dom_pruner.deduplicate(kept)[0] if is_control(e)})


class Crawl:
    """
    The crawled pages by name (a crawl output's page folder), their page
    type and journey, and their states' controls (read when needed).
    """

    def __init__(self, scans_dir):
        types = crawl_scans.page_types(scans_dir)
        self.pages = {}
        for page in crawl_scans.load_crawl(scans_dir):
            self.pages.setdefault(page["name"], page)
        self.type = {name: types.get(page["label"]) or page["label"] for name, page in self.pages.items()}
        self.journey, self.captured = {}, {}
        for name, page in self.pages.items():
            try:
                report = load(Path(page["folder"]) / "crawl_report.json")
            except (OSError, ValueError):
                report = {}
            self.journey[name] = report.get("journey") or None
            # A page a test run captured (orchestrator discovery): the step it was captured for.
            self.captured[name] = (report.get("captured") or {}).get("text") or None
        self._controls = {}

    def candidates(self):
        """
        The crawls offered to Claude: every journey's checkpoints in
        journey order, then per page type its MAX_PER_TYPE crawls with
        the most states.
        """

        journeys = sorted((name for name, j in self.journey.items() if j),
                          key=lambda name: (self.journey[name].get("name") or "", self.journey[name].get("steps") or 0))
        by_type = {}
        for name in self.pages:
            if name not in journeys:
                by_type.setdefault(self.type[name], []).append(name)
        others = [name for names in by_type.values()
                  for name in sorted(names, key=lambda n: -len(self.pages[n]["states"]))[:MAX_PER_TYPE]]
        return journeys + others

    def states(self, name):
        page = self.pages.get(name)
        return sorted(page["states"], key=lambda s: int(s["n"]))[:MAX_STATES] if page else []

    def controls(self, name, n):
        state = next((s for s in self.states(name) if str(s["n"]) == str(n)), None)
        if state is None:
            return None
        key = str(state["scan"])
        if key not in self._controls:
            self._controls[key] = scan_controls(state["scan"])
        return self._controls[key]

    def actions(self, name):
        """The crawl actions that reached its states: {state n: (action, name, from state n)}."""

        page = self.pages[name]
        by_id = {s.get("state_id"): s for s in page["states"]}
        found = {}
        for state in page["states"]:
            if not state.get("reached_by"):
                continue
            action = next((t for t in page["transitions"] if str(t.get("id")) == str(state["reached_by"])), None)
            if action:
                what = action.get("action") or {}
                parent = by_id.get(action.get("from_state"))
                found[str(state["n"])] = (what.get("type") or "click", clip(what.get("name"), 50),
                                          parent["n"] if parent else None)
        return found

    def shows(self, name):
        """(dialogs, form fields) its states show: what tells a crawl's purpose beyond its actions."""

        dialogs, fields = {}, {}
        for state in self.states(name):
            for element in (self.controls(name, state["n"]) or {}).values():
                section = element.get("section") or {}
                if section.get("role") in DIALOG_ROLES and (section.get("label") or section.get("heading")):
                    dialogs[clip(section.get("label") or section.get("heading"), 50)] = True
                # Radio buttons (a list of choices) say little of a page's purpose.
                if is_field(element) and str(element.get("role") or element.get("type") or "").lower() != "radio":
                    near = element.get("nearby_text") or ""
                    label = near if near and plain(near) not in plain(label_of(element)) else label_of(element)
                    fields[clip(label, 40)] = True
        return list(dialogs)[:MAX_FIELDS], list(fields)[:MAX_FIELDS]

    def reached_by(self, name, state):
        what = self.actions(name).get(str(state["n"]))
        if not what:
            return ""
        return f"after {what[0]} '{what[1]}'" + (f" in state {what[2]}" if what[2] is not None else "")


# ============================================================
# Prompts
# ============================================================

def numbered(steps):
    return "\n".join(f"{i}. {text}" for i, text in enumerate(steps, start=1))


def crawl_line(crawl, name):
    """One crawl offered to Claude: its type, journey, first URL and what its states were reached by."""

    states = crawl.states(name)
    journey = crawl.journey.get(name) or {}
    reached = list(dict.fromkeys(f"{a[0]} '{a[1]}'" for a in crawl.actions(name).values()))
    dialogs, fields = crawl.shows(name)
    return (f"- {name}: {crawl.type[name]}, {len(crawl.pages[name]['states'])} state(s)"
            + (f", journey {journey.get('name')} step {journey.get('steps')}" if journey else "")
            + (f"; {clip(states[0].get('url'), 80)}" if states else "")
            + (f"; captured in a test run, as the page of the step '{clip(crawl.captured[name], 80)}'"
               if crawl.captured.get(name) else "")
            + (f"; states reached by {', '.join(reached[:MAX_REACHED])}" if reached else "")
            + (f"; dialogs {', '.join(repr(d) for d in dialogs)}" if dialogs else "")
            + (f"; fields {', '.join(repr(f) for f in fields)}" if fields else ""))


def pages_prompt(case, crawl):
    return prompts.sent("concrete_pages", prompts.fill(
        "concrete_pages", max_pages=MAX_PAGES, objective=case.get('objective') or '',
        steps=numbered(case['steps']),
        crawls="\n".join(crawl_line(crawl, name) for name in crawl.candidates())))


STOP_WORDS = {"the", "and", "with", "for", "from", "that", "this", "then", "into", "are", "its", "page", "step"}


def test_words(case):
    """The words the test uses (objective and steps), lower case, plural 's' dropped: what a control must share to matter."""

    text = " ".join([str(case.get("objective") or "")] + [str(s) for s in case.get("steps") or []])
    return {w.rstrip("s") for w in re.findall(r"[a-z]{2,}", DATA_MARK.sub(" ", text).lower())} - STOP_WORDS


def names_test_word(element, words):
    """Whether the control's text or name shares a word with the test (Plan, Order, Invoice ...)."""

    return bool(words) and bool({w.rstrip("s") for w in re.findall(r"[a-z]{2,}", label_of(element).lower())} & words)


def control_lines(controls, shown_before=(), words=()):
    """
    The lines of a state's controls not shown before. A long run of one kind in one area is cut after
    MAX_ALIKE - except the controls of the run that share a word with the test (words: test_words), up to
    MAX_RELEVANT more: a link to the page the test opens must not be one of "5 more links".
    """

    lines, runs, cut, extra = [], {}, {}, {}
    for key, element in controls.items():
        label = clip(label_of(element))
        if (key, label) in shown_before:
            continue
        run = (kind_of(element), area_of(element))
        runs[run] = runs.get(run, 0) + 1
        if runs[run] > MAX_ALIKE:
            extra[run] = extra.get(run, 0) + (1 if names_test_word(element, words) else 0)
            if not names_test_word(element, words) or extra[run] > MAX_RELEVANT:
                cut[run] = cut.get(run, 0) + 1
                continue
        near = clip(element.get("nearby_text"), 40)
        lines.append(f"      {key}: {kind_of(element)} '{label}'"
                     + (f" labelled '{near}'" if near and plain(near) not in plain(label) else "")
                     + (f" in {area_of(element)}" if area_of(element) else ""))
    lines = lines[:MAX_CONTROLS]
    lines += [f"      ... {n} more {kind} in {area or 'the page'} (none shares a word with the test)"
              for (kind, area), n in cut.items()]
    return lines


def data_kinds(case):
    """{kind: {"step_words", ...}} of the test's application (test_data.py: the defaults and its crawl config's)."""

    return test_data.load_config(None, test_data.app_data_kinds(test_case_format.normalize_test_case(case),
                                                                crawl_configs_dir(__file__)))["kinds"]


def steps_prompt(case, crawl, names, kinds=None):
    # A page's first state lists only the controls no earlier page listed (the header, the footer).
    listed, blocks, words = set(), [], test_words(case)

    for name in names:
        states = crawl.states(name)
        journey = crawl.journey.get(name) or {}
        shown = {}
        lines = [f"Page {name} ({crawl.type[name]}" + (f", journey {journey.get('name')} step {journey.get('steps')}"
                                                      if journey else "") + "):"]
        for state in states:
            controls = crawl.controls(name, state["n"]) or {}
            parent = next((s for s in states if s.get("state_id") == state.get("parent")), None)
            if parent is None and state is not states[0]:
                parent = states[0]          # scanned on its own: what it adds to the page
            mine = {(k, clip(label_of(e))) for k, e in controls.items()}
            shown[str(state["n"])] = mine
            before = shown.get(str(parent["n"]), set()) if parent else listed
            how = crawl.reached_by(name, state) or ("scanned on its own" if state is not states[0] else "")
            lines.append(f"  state {state['n']} {clip(state.get('url'), 80)}"
                         + (f" - {how}" if how else "")
                         + (f"; controls new since state {parent['n']}:" if parent
                            else "; controls (those an earlier page listed left out):" if listed else "; controls:"))
            lines += control_lines(controls, before, words)
            if not parent:
                listed |= mine
        blocks.append("\n".join(lines))

    return prompts.sent("concrete_steps", prompts.fill(
        "concrete_steps", kinds=', '.join(sorted(kinds or {})) or 'item, size',
        objective=case.get('objective') or '', steps=numbered(case['steps']),
        blocks="\n\n".join(blocks)))


# ============================================================
# Claude
# ============================================================

def ask(prompt, schema):
    """Claude's answer (a dict) and the call's usage; model_backend raises ClaudeError."""

    started = time.time()
    result = model_backend.claude_generate(prompt, schema, ACTIVITY)
    model_usage.record(result, ACTIVITY, purpose="concrete steps")
    return json.loads(result["response"]), {
        "model": result.get("model"),
        "prompt_tokens": result.get("prompt_eval_count"),
        "output_tokens": result.get("eval_count"),
        "seconds": round(time.time() - started, 1),
    }


def claude_available():
    """None when the activity can run, else why not."""

    config = model_backend.load_config()
    if model_backend.activity(ACTIVITY, config)["use"] != model_backend.CLAUDE:
        return f"the {ACTIVITY} activity is not set to Claude in {model_backend.config_file().name}"
    if not model_backend.find_claude(config["claude"].get("command") or ""):
        return "the Claude Code CLI was not found"
    return None


# ============================================================
# Checks (code, before the person sees a proposal)
# ============================================================

def names_kind(text, value, kinds):
    """Whether the step names the kind of its ||value|| before it ("the size ||1K||")."""

    before = plain(text.split(value)[0]) if value in text else ""
    words = set(re.findall(r"[a-z]+", before.lower()))
    return any(words & set(spec.get("step_words") or ()) for spec in (kinds or {}).values())


def off_page(action, text):
    """Whether the step acts on what the browser shows outside the page - a tab, an alert box, a download, a time
    (a catalog action on no element that the step's words read it as): what it quotes is not on the page."""

    import locator_agent

    catalog = locator_agent.ACTION_CATALOG
    browsers = {r["action"] for r in catalog["refinements"]} & set(catalog["no_element"])
    return locator_agent.classify_action(action, text) in browsers


def check_concrete(item, crawl, names, kinds=None):
    """
    Problems of one proposed concrete step ([] when it passed). A
    ||value|| picked (not typed) that is not the control's text must name
    its kind (an item of that kind stands in for it in the build).
    """

    text, page, control = item.get("text") or "", item.get("page") or "", item.get("control") or ""
    action, action_type = test_case_format.infer_action(text)
    found = []
    # A step read by its words ("Switch to the new tab") has an action though no action word starts it.
    browser = off_page(action, text)

    if not action and not browser:
        found.append("no action word")
    if page not in names:
        return found + [f"page '{page}' is not one of the pages listed"]

    controls = crawl.controls(page, item.get("state") or 0)
    if controls is None:
        return found + [f"page {page} has no state {item.get('state')}"]

    if not control:
        if browser:
            return found                   # the browser's own (an alert's text, a download): not the page's
        # Open / Wait / a page check: its quoted text must be on the state.
        labels = " | ".join(plain(label_of(e)) for e in controls.values())
        found += [f"'{q}' is not on {page} state {item['state']}" for q in quoted(text) if plain(q) not in labels]
        return found

    element = controls.get(control)
    if element is None:
        return found + [f"{control} is not in {page} state {item['state']}"]

    shown = plain(" ".join((element.get("text") or "", element.get("accessible_name") or "",
                            element.get("placeholder") or "", element.get("nearby_text") or "")))
    # A quoted place ('under "To"') is on the state, not the control's text - when another quote or a value
    # names the control: a step whose only quote is a place ('in the "Email" field') still names it there.
    places = set(place_quotes(text))
    names_control = any(plain(q) in shown for q in quoted(text) if q not in places) \
        or any(plain(v) in shown for v in data_values(text))
    found += [f"'{q}' is not the text of {control} ('{clip(label_of(element), 50)}')"
              for q in quoted(text) if plain(q) not in shown
              and not (q in places and names_control and on_state(q, controls))]
    if action_type not in TEXT_ACTIONS:
        # A value typed is never the field's text; a value picked is the control's, or an item of its kind.
        found += [f"||{value}|| is not the text of {control}: name its kind before it ('the <kind> ||{value}||'"
                  + (f": {', '.join(sorted(kinds))})" if kinds else ")")
                  for value in data_values(text) if plain(value) not in shown and not names_kind(text, value, kinds)]

    role, kind = str(element.get("role") or "").lower(), str(element.get("type") or "").lower()
    tag = str(element.get("tag") or "").lower()
    if action_type in TEXT_ACTIONS and not ((tag in ("input", "textarea") and kind not in NOT_TYPED)
                                            or role in EDITABLE_ROLES):
        found.append(f"{control} ({kind_of(element)}) does not take typed text")
    if action_type in CHECK_ACTIONS and not (role in CHECKABLE_ROLES or kind in ("checkbox", "radio")):
        found.append(f"{control} ({kind_of(element)}) is not a checkbox, radio or switch")
    return found


def is_submit(element):
    return str(element.get("type") or "").lower() == "submit"


def settle_states(answers, crawl):
    """
    A step whose control Claude placed in a state that does not show it,
    while another state of the same page does (the account icon in the
    states a dialog was scanned in): the state that shows it. A control
    no state of the page shows is left for the checks to refuse.
    """

    for answer in answers.values():
        for item in answer.get("concrete") or []:
            key, page = item.get("control") or "", item.get("page")
            if not key or page not in crawl.pages or key in (crawl.controls(page, item.get("state") or 0) or {}):
                continue
            shown = next((st["n"] for st in crawl.states(page) if key in (crawl.controls(page, st["n"]) or {})), None)
            if shown is not None:
                item["state"] = int(shown)


def add_form_submits(answers, crawl):
    """
    The click on a form's submit button where the steps type into the
    form and then act outside it without submitting it (an order lookup
    filled, then "Track Package"): added after the last field typed, the
    button the one of that form's area in the same state. {abstract step:
    [notes]} of what was added.
    """

    flat = [(step, i, item) for step in sorted(answers) for i, item in enumerate(answers[step].get("concrete") or [])]
    added = {}
    inserts = []

    for at, (step, i, item) in enumerate(flat):
        if test_case_format.infer_action(item.get("text") or "")[1] not in TEXT_ACTIONS:
            continue
        controls = crawl.controls(item.get("page"), item.get("state") or 0) or {}
        field = controls.get(item.get("control") or "")
        if field is None:
            continue
        area = area_of(field)
        following = flat[at + 1] if at + 1 < len(flat) else None
        if following is None:
            continue
        nxt = following[2]
        other = (crawl.controls(nxt.get("page"), nxt.get("state") or 0) or {}).get(nxt.get("control") or "")
        same_form = nxt.get("page") == item.get("page") and other is not None and area_of(other) == area
        if same_form and (is_submit(other) or test_case_format.infer_action(nxt.get("text") or "")[1] in TEXT_ACTIONS):
            continue                       # the next field of the form, or its submit button
        button = next((e for e in controls.values() if is_submit(e) and area_of(e) == area), None)
        if button is None:
            continue
        text = f'Click on "{clip(label_of(button))}"'
        inserts.append((step, i + 1, {"text": text, "page": item.get("page"), "state": item.get("state"),
                                      "control": button["key"]}))
        added.setdefault(step, []).append(f"{text} added by code: the form ({area}) is filled and its submit "
                                          "button was not clicked before the next step")

    for step, i, item in reversed(inserts):
        answers[step]["concrete"].insert(i, item)
    return added


def proposal(index, abstract, answer, crawl, names, kinds=None):
    """One abstract step's proposal: its concrete steps, their evidence and the checks' problems."""

    concrete = [item for item in (answer or {}).get("concrete") or [] if (item.get("text") or "").strip()]
    problems, evidence = [], []

    for n, item in enumerate(concrete, start=1):
        found = check_concrete(item, crawl, names, kinds)
        problems += [f"step {n}: {p}" for p in found]
        element = (crawl.controls(item.get("page"), item.get("state") or 0) or {}).get(item.get("control") or "")
        evidence.append({"page": item.get("page"), "state": item.get("state"), "control": item.get("control") or "",
                         "label": clip(label_of(element)) if element else "", "problems": found})

    written = " ".join(item["text"] for item in concrete)
    problems += [f"the test data ||{value}|| is not kept" for value in data_values(abstract)
                 if concrete and value not in data_values(written)]
    question = ((answer or {}).get("question") or "").strip()
    outcome = (answer or {}).get("outcome") if (answer or {}).get("outcome") in OUTCOMES else "concrete"
    if outcome != "concrete" and not question:
        question = ASKED[outcome]
    if not concrete and not question:
        question = "Claude wrote no steps for it"

    return {"index": index, "abstract": abstract, "proposed": [item["text"].strip() for item in concrete],
            "outcome": outcome, "evidence": evidence, "problems": problems, "question": question,
            "note": ((answer or {}).get("note") or "").strip(), "decision": None, "final": None}


# ============================================================
# Making the proposals
# ============================================================

def with_notes(record, notes):
    if notes:
        record["note"] = " ".join(filter(None, [record["note"], *notes]))
    return record


def repair_prompt(prompt, failed):
    """The steps prompt again, with the checks' problems of the proposals that failed them."""

    lines = "\n".join(f"- abstract step {r['index']} ({' / '.join(r['proposed'])}): {'; '.join(r['problems'])}"
                      for r in failed)
    return prompts.sent("concrete_repair", prompts.fill("concrete_repair", prompt=prompt, lines=lines))


def repair_proposals(records, prompt, crawl, names, kinds, asker, flagged=None):
    """
    One more Claude call for the abstract steps whose concrete proposal
    failed a check (repair_prompt): a new proposal with fewer problems
    takes the old one's place, its note saying so. A person decides only
    what still fails. flagged: the steps code found abstract; with it, a
    step that is neither one nor rewritten into several is not asked
    again (it stays as written). Returns the call's usage, or None (no call).
    """

    failed = [r for r in records if r["outcome"] == "concrete" and r["proposed"] and r["problems"]
              and (flagged is None or r["index"] in flagged or len(r["proposed"]) > 1)]
    if not failed:
        return None
    answer, call = asker(repair_prompt(prompt, failed), STEPS_SCHEMA)
    again = {int(item.get("step") or 0): item for item in answer.get("steps") or []}
    settle_states(again, crawl)
    for record in failed:
        item = again.get(record["index"])
        if item is None:
            continue
        submits = add_form_submits({record["index"]: item}, crawl)
        new = proposal(record["index"], record["abstract"], item, crawl, names, kinds)
        if new["outcome"] == "concrete" and new["proposed"] and len(new["problems"]) < len(record["problems"]):
            fixed = with_notes(new, submits.get(record["index"], []) + [
                f"Proposed again after the checks found: {'; '.join(record['problems'])}."])
            records[records.index(record)] = fixed
    return call


def propose(test_case_file, scans_dir=None, asker=ask):
    """The proposals of a test case (see the module docstring); raises ClaudeError / ValueError."""

    scans_dir = scans_dir or input_dir("pages", __file__)
    case = load(test_case_file)
    case = test_case_format.simple_test_case(case)
    if not case.get("steps"):
        raise ValueError(f"{test_case_file} has no steps")

    crawl = Crawl(scans_dir)
    if not crawl.pages:
        raise ValueError(f"no crawled pages in {scans_dir}")

    calls = []
    answer, call = asker(pages_prompt(case, crawl), PAGES_SCHEMA)
    calls.append({"purpose": "pages", **call})
    names = [name for name in dict.fromkeys(answer.get("pages") or []) if name in crawl.pages][:MAX_PAGES]
    if not names:
        raise ValueError("Claude named no crawled page for the test")

    kinds = data_kinds(case)
    prompt = steps_prompt(case, crawl, names, kinds)
    answer, call = asker(prompt, STEPS_SCHEMA)
    calls.append({"purpose": "steps", **call})
    answers = {int(item.get("step") or 0): item for item in answer.get("steps") or []}
    settle_states(answers, crawl)
    submits = add_form_submits(answers, crawl)
    records = [with_notes(proposal(i, text, answers.get(i), crawl, names, kinds), submits.get(i))
               for i, text in enumerate(case["steps"], start=1)]
    repaired = repair_proposals(records, prompt, crawl, names, kinds, asker, abstract_steps(case))
    if repaired:
        calls.append({"purpose": "steps again", **repaired})

    return {
        "test_case": str(test_case_file),
        "made": time.strftime("%Y-%m-%d %H:%M:%S"),
        "objective": case.get("objective") or "",
        "preconditions": case.get("preconditions") or "",
        "expected_results": case.get("expected_results") or [],
        "pages": names,
        "steps": records,
        "claude": calls,
        # The crawl they were made from: a page added since may be what an undecided step needs.
        "crawl_pages": sorted(crawl.pages),
    }


# ============================================================
# The person's decisions, and the test case they make
# ============================================================

def decide(proposals, index, decision, steps=None):
    """
    The person's decision on an abstract step's proposal: accept (its
    proposed steps), edit (the steps given) or reject (the abstract step
    is kept). Returns the step's record; raises ValueError.
    """

    if decision not in DECISIONS:
        raise ValueError(f"decision: one of {', '.join(DECISIONS)}")
    record = next((s for s in proposals["steps"] if s["index"] == int(index)), None)
    if record is None:
        raise ValueError(f"no step {index}")

    if decision == "accept":
        if not record["proposed"]:
            raise ValueError(f"step {index} has no proposed steps: edit or reject it")
        final = list(record["proposed"])
    elif decision == "edit":
        final = [" ".join(str(s).split()) for s in steps or [] if str(s).strip()]
        if not final:
            raise ValueError("edit: the steps are needed")
        missing = [f"step {n} has no action word: {text!r}" for n, text in enumerate(final, start=1)
                   if not test_case_format.infer_action(text)[0]]
        if missing:
            raise ValueError("; ".join(missing))
    else:
        final = [record["abstract"]]

    record.update(decision=decision, final=final)
    return record


def undecided(proposals):
    return [s["index"] for s in proposals["steps"] if not s.get("decision")]


def concrete_case(proposals):
    """The test case the decisions make (every step decided), in the sentence format; raises ValueError."""

    left = undecided(proposals)
    if left:
        raise ValueError(f"steps not decided yet: {', '.join(map(str, left))}")
    case = {"objective": proposals.get("objective") or "",
            "steps": [text for record in proposals["steps"] for text in record["final"]],
            "expected_results": proposals.get("expected_results") or []}
    if proposals.get("preconditions"):
        case["preconditions"] = proposals["preconditions"]
    return test_case_format.simple_test_case(case)


# ============================================================
# In a build: the abstract steps code finds, converted and used
# ============================================================

def _word_at(text, word):
    """Where the action word starts in text (as a whole word), or -1."""

    match = re.search(r"(?<![\w])" + re.escape(word.lower()), text.lower())
    return match.start() if match else -1


def abstract_words():
    """(verbs that start a second action, vague words) from the action catalog's "abstract_steps"."""

    try:
        words = locator_actions.action_catalog()["abstract_steps"]
    except (OSError, ValueError):
        words = {}
    return ([" ".join(str(w).lower().split()) for w in words.get("flow_verbs") or []],
            {str(w).lower() for w in words.get("vague_words") or []})


def _starts_an_action(clause, verbs):
    word = test_case_format.infer_action(clause)[0]
    if word and _word_at(clause, word) == 0:
        return True
    clause = " ".join(clause.lower().split())
    return any(re.match(re.escape(verb) + r"(?![\w])", clause) for verb in verbs)


def abstract_steps(case, words=None):
    """
    {step number: why} of the test case's abstract steps, by code (no
    model): a step with no action word ("Log in"); a step with a second
    action after "and" / "then" / a comma ("Enter the email and click
    Continue", "Select the size and add to bag"); an Open step naming
    several places and no address ("Go to My account and Order status");
    an acting step naming no control ("Select any product", "Enter the
    shipping details"). Quoted text and ||test data|| are not read for
    words. words: (verbs, vague words), default the action catalog's.
    """

    verbs, vague = words or abstract_words()
    found = {}
    for n, text in enumerate(test_case_format.simple_test_case(case).get("steps") or [], start=1):
        text = str(text or "")
        word, action = test_case_format.infer_action(text)
        if word is None:
            found[n] = "no action word"
            continue
        plain_words = test_case_format.QUOTED.sub('""', DATA_MARK.sub("||", text))
        at = _word_at(plain_words, word)
        rest = plain_words[at + len(word):] if at >= 0 else ""
        after = [c for c in JOINERS.split(rest)[1:] if c]
        acting = [c for c in JOINERS.split(plain_words) if c and _starts_an_action(c, verbs)]
        if any(_starts_an_action(clause, verbs) for clause in after) or len(acting) > 1:
            found[n] = "several actions"
        elif action == "OPEN" and not ADDRESS.search(text) and SEVERAL_PLACES.search(rest):
            found[n] = "several places to go"
        elif (action not in NAMING_ACTIONS and plain_words == text
              and vague & set(re.findall(r"[a-z]+", rest.lower()))):
            found[n] = "names no control"
    return found


def same_steps(proposals, case):
    """Whether the proposals were made for these steps and this objective."""

    return (bool(proposals)
            and [s.get("abstract") for s in proposals.get("steps") or []] == list(case.get("steps") or [])
            and (proposals.get("objective") or "") == (case.get("objective") or ""))


def waiting(proposals, flagged):
    """The abstract steps neither a person's decision nor a checked proposal settles (build_case's "undecided")."""

    return [r["index"] for r in proposals["steps"] if r["index"] in flagged and not r.get("decision")
            and not (r["proposed"] and not r["problems"] and not r["question"])]


def rewritten(record):
    """
    Whether Claude's proposal for a step code did not find abstract is used instead of the step: several
    steps, every one checked, no question. A single step (the step itself, or reworded) never is: a concrete
    step stays as written.
    """

    return (record.get("outcome", "concrete") == "concrete" and len(record.get("proposed") or []) > 1
            and not record.get("problems") and not record.get("question"))


def new_pages(proposals, scans_dir, test=None):
    """
    The crawled pages the proposals were not made with (every page for
    proposals that do not say), less the pages a discovery run captured
    for another test than `test`: a step of this test is not settled by
    the page another test's step failed on.
    """

    pages = {page["name"] for page in crawl_scans.load_crawl(scans_dir) if captured_for_test(page, test)}
    return sorted(pages - set(proposals.get("crawl_pages") or ()))


def captured_for_test(page, test):
    """True unless the page was captured in a run of a test other than `test` (crawl_scans.save_captured)."""

    report = Path(page.get("folder") or "") / "crawl_report.json"
    if not page["name"].startswith(crawl_scans.CAPTURED_PREFIX) or not report.is_file():
        return True
    owner = (load(report).get("captured") or {}).get("test")
    return not owner or owner == test


def keep_decisions(proposals, earlier):
    """The person's decisions of the earlier proposals on the steps that are the same."""

    before = {r["index"]: r for r in earlier.get("steps") or []}
    for record in proposals["steps"]:
        old = before.get(record["index"])
        if old and old.get("decision") and old.get("abstract") == record["abstract"]:
            record.update(decision=old["decision"], final=old["final"])


def refresh(proposals, case, scans_dir, asker, may_ask=False):
    """
    Proposals made earlier, reused by a build: the checks run again on
    each one no person decided (the checks or the crawl may have changed
    since), and - may_ask: the build's Make concrete calls Claude - the
    proposals that still fail get their one Claude call again
    (repair_proposals) when they never had it. Returns the call's usage;
    True when only the checks changed a problem; else None.
    """

    crawl = Crawl(scans_dir)
    names = [n for n in proposals.get("pages") or [] if n in crawl.pages]
    kinds = data_kinds(case)
    changed = False
    for record in proposals["steps"]:
        if record.get("decision") or not record["proposed"] or len(record["evidence"]) != len(record["proposed"]):
            continue
        items = [{"text": text, "page": ev.get("page"), "state": ev.get("state"), "control": ev.get("control") or ""}
                 for text, ev in zip(record["proposed"], record["evidence"])]
        again = proposal(record["index"], record["abstract"], {"concrete": items, "outcome": record.get("outcome"),
                                                                "question": record.get("question") or ""},
                         crawl, names, kinds)
        if again["problems"] != record["problems"]:
            record.update(problems=again["problems"], evidence=again["evidence"])
            changed = True
    asked = any(c.get("purpose") == "steps again" for c in proposals.get("claude") or [])
    flagged = abstract_steps(case)
    failed = [r for r in proposals["steps"] if not r.get("decision") and r.get("outcome", "concrete") == "concrete"
              and r["proposed"] and r["problems"] and (r["index"] in flagged or len(r["proposed"]) > 1)]
    if not may_ask or asked or not failed or not names or claude_available():
        return changed or None
    call = repair_proposals(proposals["steps"], steps_prompt(case, crawl, names, kinds), crawl, names, kinds, asker,
                            flagged)
    proposals.setdefault("claude", []).append({"purpose": "steps again", **call})
    return call


def build_case(test_case_file, proposals_file, scans_dir=None, asker=ask, again_for_new_pages=False,
               test=None):
    """
    The test case a build uses: (case, info). (None, info) when no step is
    abstract (abstract_steps). Else the proposals are made once per version
    of the steps (two Claude calls, saved to proposals_file, which the
    platform's Make concrete page shows and decides too) and reused while
    the steps and objective are unchanged. Each step of the case: as the
    person decided it; else, for an abstract step, its proposal when it
    passed every check and Claude asked nothing ("auto"); else a step code
    found concrete, as written ("kept"). An abstract step with neither is
    "undecided": kept as written, listed in info["undecided"] with the
    number it has in the case ("at"). again_for_new_pages: an undecided
    step makes the proposals again when the crawl has pages they were not
    made with (info["again_for"]: those pages), the decisions kept; a
    page captured in another test's run than `test` is not one. The
    test case file is never changed. Raises ValueError / ClaudeError.
    """

    scans_dir = scans_dir or input_dir("pages", __file__)
    case = test_case_format.simple_test_case(load(test_case_file))
    flagged = abstract_steps(case)
    info = {"abstract": {str(n): why for n, why in flagged.items()}, "made": False, "claude": [],
            "proposals": str(proposals_file), "steps": [], "undecided": []}
    if not flagged:
        return None, info

    path = Path(proposals_file)
    proposals = load(path) if path.exists() else None
    earlier = None
    if again_for_new_pages and same_steps(proposals, case) and waiting(proposals, flagged):
        added = new_pages(proposals, scans_dir, test)
        if added:
            earlier, proposals = proposals, None
            info["again_for"] = added
    if not same_steps(proposals, case):
        why = claude_available()
        if why:
            raise ValueError(f"converting them needs Claude: {why}")
        proposals = propose(test_case_file, scans_dir, asker)
        if earlier:
            keep_decisions(proposals, earlier)
        save(path, proposals)
        info.update(made=True, claude=proposals.get("claude") or [])
    else:
        refreshed = refresh(proposals, case, scans_dir, asker, may_ask=again_for_new_pages)
        if refreshed:
            save(path, proposals)
            if isinstance(refreshed, dict):
                info["claude"] = [{"purpose": "steps again", **refreshed}]

    steps = []
    for record in proposals["steps"]:
        n = record["index"]
        if record.get("decision"):
            final, how = record["final"], record["decision"]
        elif n not in flagged and rewritten(record):
            # Code found it concrete ("Add another item: ||X|| with a quantity of ||Y||" starts with an action
            # word) but Claude wrote several steps for it, every one checked: that is what the step means.
            final, how = record["proposed"], "auto"
        elif n not in flagged:
            final, how = [record["abstract"]], "kept"
        elif record["proposed"] and not record["problems"] and not record["question"]:
            final, how = record["proposed"], "auto"
        else:
            final, how = [record["abstract"]], "undecided"
            info["undecided"].append({"step": n, "at": len(steps) + 1, "why": flagged[n],
                                      "problems": record["problems"], "question": record["question"] or None,
                                      "outcome": record.get("outcome") or "concrete"})
        info["steps"].append({"step": n, "how": how,
                              "becomes": list(range(len(steps) + 1, len(steps) + len(final) + 1))})
        steps += final

    return {**case, "steps": steps}, info


# ============================================================
# Command line
# ============================================================

def default_out(test_case_file):
    return generated_dir(__file__) / Path(test_case_file).stem / PROPOSALS_FILE


def print_proposals(proposals):
    for record in proposals["steps"]:
        print(f"{record['index']}. {record['abstract']}")
        for text in record["proposed"]:
            print(f"     -> {text}")
        for problem in record["problems"]:
            print(f"     ! {problem}")
        if record["question"]:
            print(f"     ? {record['question']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rewrite an abstract test case as concrete steps (Claude).")
    parser.add_argument("--test-case", type=Path)
    parser.add_argument("--scans-dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--decide", nargs="+", metavar=("STEP", "DECISION"))
    parser.add_argument("--build", type=Path, help="a build's copy of the test case (build_case)")
    parser.add_argument("--build-info", type=Path, help="with --build: what was converted, as JSON")
    parser.add_argument("--again-for-new-pages", action="store_true",
                        help="with --build: an undecided step is proposed again when the crawl has new pages")
    parser.add_argument("--test", help="with --again-for-new-pages: the test's name; another test's captured "
                                       "pages are not new pages for it")
    args = parser.parse_args(argv)

    if args.build:
        if not args.test_case or not args.build_info:
            parser.error("--build needs --test-case and --build-info")
        try:
            case, info = build_case(args.test_case, args.out or default_out(args.test_case), args.scans_dir,
                                    again_for_new_pages=args.again_for_new_pages, test=args.test)
        except (model_backend.ClaudeError, ValueError, OSError) as error:
            print(f"ERROR {error}")
            return 1
        if case is None:
            args.build.unlink(missing_ok=True)
            print("no abstract step")
        else:
            save(args.build, case)
            print(f"abstract steps: {', '.join(f'{n} ({why})' for n, why in info['abstract'].items())}"
                  + (f"; proposed again for the pages added to the crawl: {', '.join(info['again_for'])}"
                     if info.get("again_for") else "")
                  + (f"; proposals made ({len(info['claude'])} Claude calls)" if info["made"]
                     else "; the earlier proposals reused"))
            for step in info["steps"]:
                if step["how"] != "kept":
                    print(f"  step {step['step']}: {step['how']} -> {', '.join(map(str, step['becomes']))}")
        save(args.build_info, info)
        return 0

    if args.decide:
        if not args.out or len(args.decide) < 2:
            parser.error("--decide needs --out and: <step> accept|edit|reject [steps ...]")
        proposals = load(args.out)
        try:
            record = decide(proposals, args.decide[0], args.decide[1], args.decide[2:])
        except ValueError as error:
            print(f"ERROR {error}")
            return 1
        save(args.out, proposals)
        print(f"step {record['index']}: {record['decision']} -> {record['final']}")
        return 0

    if not args.test_case:
        parser.error("--test-case is needed")
    out = args.out or default_out(args.test_case)
    why = claude_available()
    if why:
        print(f"ERROR {why}: no steps can be proposed")
        return 1

    started = time.time()
    try:
        proposals = propose(args.test_case, args.scans_dir)
    except (model_backend.ClaudeError, ValueError, OSError) as error:
        print(f"ERROR {error}")
        return 1
    save(out, proposals)

    print_proposals(proposals)
    flagged = sum(1 for s in proposals["steps"] if s["problems"] or s["question"])
    tokens = sum((c.get("prompt_tokens") or 0) + (c.get("output_tokens") or 0) for c in proposals["claude"])
    print(f"\n{len(proposals['steps'])} step(s) proposed, {flagged} to look at; pages {', '.join(proposals['pages'])}")
    print(f"Claude: {len(proposals['claude'])} call(s), ~{tokens} tokens of plan-based usage, "
          f"{round(time.time() - started, 1)}s")
    print(f"Proposals: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
