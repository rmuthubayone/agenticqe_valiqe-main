"""
Test model: a generated test in no tool's language - what a target plug-in
(Playwright TypeScript, Robot, Selenium ...) writes its files from.

The pipeline up to Find elements and Assign pages already produces plain
data (the plans, the elements, the data). This module is the next layer: each
page keyword as an ordered list of OPS - what the test does on the page - and
the test as the steps that call them. A target needs only to know how to write
each op; nothing in the model is Robot's, Playwright's or Selenium's.

An op is {"op": name, "args": [operand, ...], "assign": variable?, "by": text?}
and an operand is one of:
    {"text": "abc"}                     a literal
    {"var": "country"}                  a keyword argument, test data or a local value
    {"loc": "SEARCH_BOX"}               a locator of the page's locator file (a template when its
                                        selector holds {{argument}}s: the target fills them from the
                                        arguments it was given - see "resolve")
    {"raw": [{"text"|"var"}, ...]}      a selector written here (text=<argument> ...)
    {"special": "NONE"}                 none / empty / space

The ops (what each does on the page):
    open                                the application, at the keyword's path
    go_back, reload                     the browser's
    wait_for_load  [state]              the page loaded
    title / url  (assign)               read the page's title or address
    title_should_contain / url_should_contain  [text]
    press_key  [key]                    a key on the page
    click_as_user / click / clear / check / uncheck / check_as_user / uncheck_as_user /
        hover / focus / scroll_to  [target]
    reveal_for  [control, target]       click the control only while the target is not shown
    fill  [target, value]               press  [target, key]               upload  [target, file]
    select_option  [target, value] by   by "label" or "value"
    wait_visible / wait_hidden  [target]
    wait_time  [seconds]                a time passes (the step names it: "Wait for 5 seconds")
    drag_to  [target, place]            the element dragged and dropped on the place
    switch_to_new_tab / switch_to_previous_tab   the tab the application opened / the one before it
    dialog_arm  [accept|dismiss]        the browser's next alert / confirm box is accepted or dismissed (made
                                        ready before the step that opens it), its text kept
    dialog_handled                      such a box came and was handled
    dialog_text_should_contain  [text]  the box's text holds the value ("": any box)
    download_arm                        the browser's next download is waited for (before the step starting it)
    download_should_exist  [name]       a file was downloaded, its name holding the value ("": any file)
    get_text  [target] (assign)         text_should_contain / text_should_be  [target, text]
    selected_labels / checkbox_state  [target] (assign)
    shown_should_be / hidden_should_be  [target]   a check: the element is shown / gone; expected and found are recorded
    state_should_be  [target, state]   enabled / disabled / checked / unchecked
    text_should_not_contain  [target, text]   the element's text does not hold the value
    count_should_be / number_should_be  [target, comparison, number]   how many elements the target finds / the
                                        first number it shows compares (">", ">=", "<", "<=", "==") with the number
    attribute_should_be / attribute_should_contain  [target, name, value]   an attribute's value is / holds it
    set  [operand] (assign)             a local value
    regex_escape / value_only  [var] (assign)   a value made safe for a pattern / the part after "label:"
    resolve  (assign) [loc]             a templated locator filled with the arguments, named
    return  [operand]                   what the keyword gives back
    comment  [text]                     a note (never an action)
    fail  [text]                        the test must fail here, saying why
    unsupported  [text]                 a form no target has yet (named, so it is reported)
    call  [text name, value...]         a flow's call of a page method (by its name), with its values

An op may also be "disabled" (written, commented out: not run) or "incomplete" (the value it acts with is
missing: a target writes what it can and says it cannot run).

A keyword part is {"name", "page", "params": [names], "ops": [...]}; a step part
keeps its "keyword", "page", "args": [names], "soft", "assign" beside the comments
it always had. Everything is JSON: models are kept and read by any process.
"""

import copy
import re

MODEL_VERSION = 1
# A locator that takes a value (a product's link: role=link[name="{{product_name}}"s]) names it {{name}} in the model;
# a target writes it its own way (Robot: ${name}).
PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
ROBOT_PLACEHOLDER = re.compile(r"\$\{(\w+)\}")

OPS = {
    "open", "go_back", "reload", "wait_for_load", "title", "url", "title_should_contain", "url_should_contain",
    "press_key", "click_as_user", "click", "clear", "check", "uncheck", "check_as_user", "uncheck_as_user",
    "hover", "focus", "scroll_to", "reveal_for", "fill", "press", "upload", "select_option", "wait_visible",
    "wait_hidden", "wait_time", "drag_to", "switch_to_new_tab", "switch_to_previous_tab", "dialog_arm",
    "dialog_handled", "dialog_text_should_contain", "download_arm", "download_should_exist", "get_text",
    "text_should_contain", "text_should_be", "selected_labels", "checkbox_state",
    "shown_should_be", "hidden_should_be", "state_should_be", "text_should_not_contain", "count_should_be", "number_should_be", "attribute_should_be",
    "attribute_should_contain",
    "set", "regex_escape", "value_only", "resolve", "return", "comment", "fail", "unsupported", "call",
}
# The ops acting on one element: the page keyword's action word, by the generator's action type.
ELEMENT_OPS = {"CLICK": "click_as_user", "CLEAR": "clear", "CHECK": "check_as_user", "UNCHECK": "uncheck_as_user",
               "HOVER": "hover", "FOCUS": "focus", "SCROLL": "scroll_to"}
OPERAND_KINDS = ("text", "var", "loc", "raw", "special")


# ============================================================
# Building blocks
# ============================================================

def text(value):
    return {"text": str(value)}


def var(name):
    return {"var": str(name)}


def loc(name):
    return {"loc": str(name)}


def raw(*parts):
    """A selector written in the model: its parts are text / var operands."""
    return {"raw": list(parts)}


def special(name):
    return {"special": name}


def op(name, *args, assign=None, by=None, disabled=False, incomplete=False):
    """An op. disabled: written but not run (a click the build could not verify: commented out in the code).
    incomplete: an action missing the value it acts with (the step gave none): the target says it cannot run."""
    entry = {"op": name, "args": list(args)}
    if assign:
        entry["assign"] = assign
    if by:
        entry["by"] = by
    if disabled:
        entry["disabled"] = True
    if incomplete:
        entry["incomplete"] = True
    return entry


def comment(note):
    """A note, with its words on one line (what the generator's comments do)."""
    return op("comment", text(" ".join(str(note).split())))


# ============================================================
# Reading a model
# ============================================================

def operand_kind(operand):
    return next((kind for kind in OPERAND_KINDS if kind in operand), None)


def locators_of(ops):
    """The locator names a list of ops uses, in order of first use."""

    found = []

    def visit(operand):
        if "loc" in operand and operand["loc"] not in found:
            found.append(operand["loc"])
        for part in operand.get("raw") or []:
            visit(part)

    for entry in ops or []:
        for operand in entry.get("args") or []:
            visit(operand)
    return found


def locators_in(ops):
    """The names of the locators the ops point at (in a selector written in the model too), in order, once each."""

    found = []

    def visit(operand):
        if isinstance(operand, dict) and "loc" in operand:
            found.append(operand["loc"])
        elif isinstance(operand, dict) and "raw" in operand:
            for part in operand["raw"]:
                visit(part)

    for entry in ops or []:
        for operand in entry.get("args") or []:
            visit(operand)
    return list(dict.fromkeys(found))


def renamed(ops, renames):
    """A copy of the ops with locators renamed ({old name: new name}): a page library that gives two tests'
    locators one name changes what the ops point at, as it changes the lines of a Robot keyword."""

    if not renames or not ops:
        return copy.deepcopy(ops)

    def visit(operand):
        if "loc" in operand:
            return {"loc": renames.get(operand["loc"], operand["loc"])}
        if "raw" in operand:
            return {"raw": [visit(part) for part in operand["raw"]]}
        return dict(operand)

    return [{**entry, "args": [visit(operand) for operand in entry.get("args") or []]} for entry in ops]


def problems(ops):
    """What is wrong with a list of ops (an unknown op, an operand of no kind, a missing target), [] when fine."""

    found = []
    for number, entry in enumerate(ops or [], start=1):
        name = entry.get("op")
        if name not in OPS:
            found.append(f"op {number}: '{name}' is not an op of the model")
            continue
        for operand in entry.get("args") or []:
            if operand_kind(operand) is None:
                found.append(f"op {number} ({name}): an operand of no kind: {operand}")
    return found


def validate(parts):
    """The problems of a test's parts (keywords' ops, steps' args), [] when the model is complete."""

    found = []
    for keyword in parts.get("keywords") or []:
        if "ops" not in keyword:
            found.append(f"keyword '{keyword.get('name')}' has no ops")
            continue
        found += [f"keyword '{keyword['name']}': {p}" for p in problems(keyword["ops"])]
    for step in parts.get("steps") or []:
        if step.get("keyword") and "args" not in step:
            found.append(f"step {step.get('step')} calls '{step['keyword']}' without args")
    return found


# ============================================================
# Selectors that take values
# ============================================================

def neutral_selector(selector):
    """A selector with the generator's Robot placeholders (${name}) as the model's ({{name}})."""

    return ROBOT_PLACEHOLDER.sub(lambda found: "{{" + found.group(1) + "}}", str(selector)) if selector else selector


def robot_selector(selector):
    """A model selector as Robot writes it: {{name}} -> ${name}."""

    return PLACEHOLDER.sub(lambda found: "${" + found.group(1) + "}", str(selector)) if selector else selector
