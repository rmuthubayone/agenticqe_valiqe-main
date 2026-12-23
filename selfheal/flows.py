"""
Flows: a flow change a person answered - the steps they showed, or that
the step is a bug, or no longer needed - kept so the next runs use the
answer, and turned into Robot code for Accept.

    <state_dir>/flows.json
        {key: {"answer": "steps" | "bug" | "not_needed" | "described", "steps": [...],
               "name", "optional", "test", "source", "line", "page", "at",
               "text": the missing step in a person's words (described; kept with the
                       steps Claude did for it: the keyword's documentation),
               "described": true when Claude did the steps, "error": why it could not}}

"described" waits for the next run to reach the step: describe.py does
it on the live page, and the answer becomes "steps".

A key is the step's selector value and the page it failed on (its
address without the query): the same broken spot in another test gets
the same answer, without asking again.

A step: {"action": "click" | "fill" | "select" | "press" | "check" | "uncheck" | "hover", "selector",
"name", "value", "key", "secret"} - the element's best selector from its
scan profile (selectors.best), the value typed or chosen. Or a move to
another tab (SH-19): {"action": "tab", "to": "new"} - the tab the step
before it opened, the steps after it done there - or {"action": "tab",
"to": "back"} - the tab the steps started in. Steps that end in a new tab
leave the test there: the failing step and the ones after it run in it.

Usage:
    store = FlowStore(".selfheal")
    store.save(key_of(value, url), {"answer": "steps", "steps": steps_of(events), ...})
    text = keyword_text("Agree To The Notice", steps, optional=False, config=config)
"""

import json
import re
import time
from pathlib import Path

from selfheal.baseline import Lock, fingerprint, read, write
from selfheal.selectors import best


# ============================================================
# Configuration
# ============================================================

FILE = "flows.json"
ANSWERS = ("steps", "bug", "not_needed", "described")
NAME_FIELDS = ("accessibleName", "label", "text", "placeholder", "title", "alt")


def path_of(url):
    """A URL's address without its query or fragment."""

    return re.split(r"[?#]", str(url or ""))[0].rstrip("/")


def key_of(value, url):
    return f"{value} @ {path_of(url)}"


# ============================================================
# Store
# ============================================================

class FlowStore:
    def __init__(self, state_dir):
        self.file = Path(state_dir) / FILE

    def all(self):
        return read(self.file) or {}

    def get(self, key):
        return self.all().get(key)

    def save(self, key, answer):
        with Lock(self.file):
            found = read(self.file) or {}
            found[key] = {**answer, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            write(self.file, found)

    def remove(self, key):
        with Lock(self.file):
            found = read(self.file) or {}
            if found.pop(key, None) is not None:
                write(self.file, found)
                return True
        return False


# ============================================================
# Steps from what a person did
# ============================================================

def name_of(profile):
    return next((str(profile[field]).strip() for field in NAME_FIELDS if str(profile.get(field) or "").strip()), "")


ACTIONS = ("click", "fill", "select", "press", "check", "uncheck", "hover")
TAB = "tab"                     # a move to another tab: {"action": "tab", "to": "new" | "back"}
TABS = ("new", "back")


def tab_event(to, t_ms):
    """The event the engine adds when the person's steps move to another tab (seen by the adapter, not the page)."""

    return {"id": f"tab-{to}-{int(t_ms)}", "t": int(t_ms), "action": TAB, "to": to}


IDENTITY_FIELDS = ("accessibleName", "label", "placeholder", "title", "alt", "text")


def same_element(a, b):
    """
    True when two fingerprints (baseline.fingerprint) are the same element
    - its id and tag, else its tag, role and name (the first naming field
    both have, and the name attribute when both have one) - for a flow's
    step and a call of the test (SH-19's reorder).
    """

    a, b = a or {}, b or {}
    if not a or not b or a.get("tag") != b.get("tag"):
        return False
    if a.get("id") or b.get("id"):
        return a.get("id") == b.get("id")
    if a.get("role") != b.get("role"):
        return False
    names = [(a.get(f), b.get(f)) for f in IDENTITY_FIELDS if a.get(f) and b.get(f)]
    attributes = ((a.get("attributes") or {}).get("name"), (b.get("attributes") or {}).get("name"))
    if all(attributes) and attributes[0] != attributes[1]:
        return False
    return bool(names) and names[0][0] == names[0][1] or (not names and all(attributes))


def element_steps(steps):
    """The steps that act on an element (no tab moves)."""

    return [step for step in steps or [] if step.get("action") != TAB]


def ends_in_new_tab(steps):
    """True when the steps leave the test in a tab they opened (their last tab move is to a new one)."""

    moves = [step.get("to") for step in steps or [] if step.get("action") == TAB]
    return bool(moves) and moves[-1] == "new"


def env_of(step, config):
    """The environment variable a secret step's value comes from (config flow.secret_env)."""

    name = re.sub(r"\W+", "_", str(step.get("name") or "secret")).strip("_").upper() or "SECRET"
    return str(config["flow"]["secret_env"]).replace("{NAME}", name)


def steps_of(events):
    """
    The recorded events as steps, oldest first: each once (the page's list
    and its storage hold the same event), a field filled several times
    kept as its last value, an Enter's text filled first.
    """

    seen, ordered = set(), []
    events = [e for e in events or [] if isinstance(e, dict)]
    for event in sorted(events or [], key=lambda e: (e.get("t") or 0, e.get("id") or "")):
        if event.get("id") in seen or event.get("action") not in ACTIONS + (TAB,):
            continue
        seen.add(event.get("id"))
        if event["action"] == TAB:
            if event.get("to") in TABS:
                ordered.append({"action": TAB, "to": event["to"], "selector": "", "name": "", "page": {}})
            continue
        profile = event.get("profile") or {}
        selector = best(profile.get("selectors"))
        if not selector:
            continue
        step = {"action": event["action"], "selector": selector, "name": name_of(profile),
                "page": {"url": event.get("url"), "title": event.get("title")}, "fingerprint": fingerprint(profile)}
        if event["action"] in ("fill", "select", "press"):
            step["value"] = event.get("value")
            step["secret"] = bool(event.get("secret"))
        if event["action"] == "press":
            step["key"] = event.get("key") or "Enter"
        ordered.append(step)

    steps = []
    for step in ordered:
        last = steps[-1] if steps else None
        if step["action"] == TAB:
            if last and last["action"] == TAB and last["to"] == "new" and step["to"] == "back":
                steps.pop()                                     # a tab opened and left with nothing done in it
            elif not (last and last["action"] == TAB and last["to"] == step["to"]):
                steps.append(step)
            continue
        if last and last["action"] == TAB:
            last = None
        same_field = last and last["selector"] == step["selector"] and last["action"] == "fill"
        if step["action"] == "fill" and same_field:
            steps[-1] = step                                    # typed again: the last value
            continue
        if step["action"] == "press":
            typed = step.get("secret") or step.get("value") not in (None, "")
            if typed and not (same_field and last.get("value") == step.get("value") and not step.get("secret")):
                if same_field:
                    steps.pop()
                steps.append({k: v for k, v in step.items() if k != "key"} | {"action": "fill"})  # what Enter sent
            steps.append({k: v for k, v in step.items() if k not in ("value", "secret")})
            continue
        if step["action"] == "click" and last and last["action"] == "click" and last["selector"] == step["selector"] \
                and last["page"].get("url") == step["page"].get("url"):
            continue                                            # a double click on one element: one step
        steps.append(step)
    return steps


# ============================================================
# Robot code
# ============================================================

def for_library(config, library):
    """The settings for a suite on that library: SeleniumLibrary's lines (flow.selenium_keywords) for "selenium"."""

    if library != "selenium":
        return config
    return {**config, "flow": {**config["flow"], "keywords": config["flow"]["selenium_keywords"]}}


def keyword_text(name, steps, optional, config, documentation=None):
    """
    The new keyword's text (no section header): a line per step from
    config flow.keywords; typed values are its arguments (the values
    typed are their defaults), a secret has no default. optional: passed
    by when its first element does not show.
    """

    from selfheal.editors.robot import escape

    templates = config["flow"]["keywords"]
    arguments, lines, first_tab = [], [], False
    for step in steps:
        if step["action"] == TAB:
            # The tab the steps started in is kept in a variable the first time they move to a new one.
            fields = {"tab": TAB_VARIABLE, "assign": "" if first_tab or step["to"] != "new" else TAB_VARIABLE + "=    "}
            first_tab = first_tab or step["to"] == "new"
            lines.append("    " + templates["tab_" + step["to"]].format(**fields))
            continue
        fields = {"selector": escape(step["selector"], in_call=True), "key": step.get("key") or "Enter"}
        if step["action"] in ("fill", "select"):
            variable = "${" + f"value{len(arguments) + 1}" + "}"
            if step.get("secret"):                      # never kept: its default is the environment variable
                arguments.append(f"{variable}=%{{{env_of(step, config)}}}")
            else:
                arguments.append(variable if step.get("value") is None
                                 else f"{variable}={escape(step['value'], in_call=True)}")
            fields["value"] = variable
        lines.append("    " + templates[step["action"]].format(**fields))

    head = [name, "    [Documentation]    " + (escape(documentation) if documentation
                                                 else "Steps a person showed selfheal (a flow change).")]
    if arguments:
        head.append("    [Arguments]    " + "    ".join(arguments))
    first = element_steps(steps)[:1]
    if optional and first and steps[0] is first[0]:
        wait = escape(str(config["flow"]["optional_wait"]), in_call=True)
        waiting = templates.get("wait_visible") or "Wait For Elements State    {selector}    visible    timeout={wait}"
        head += ["    ${shown}=    Run Keyword And Return Status    "
                 + waiting.format(selector=escape(first[0]['selector'], in_call=True), wait=wait),
                 "    IF    not ${shown}    RETURN"]
    return "\n".join(head + lines) + "\n"


TAB_VARIABLE = "${first_tab}"


def documentation_of(answer):
    """The new keyword's documentation: the person's words for a described step, else the default (None)."""

    text = " ".join(str((answer or {}).get("text") or "").split())
    return f"A missing step a person described: {text}" if text else None


def suggested_name(steps, page_title=None):
    """A keyword name from the first step's element and the page: 'Click I Agree' style."""

    verbs = {"click": "Click", "fill": "Fill", "select": "Select", "press": "Submit", "check": "Check",
             "uncheck": "Uncheck", "hover": "Hover"}
    first = (element_steps(steps) or [{}])[0]
    words = re.sub(r"[^\w\s]", " ", first.get("name") or page_title or "New Step").split()[:5]
    name = " ".join(w[:1].upper() + w[1:] for w in words) or "New Step"
    return f"{verbs.get(first.get('action'), 'Do')} {name}"
