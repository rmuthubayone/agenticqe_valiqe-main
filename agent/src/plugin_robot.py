"""
Robot Framework plug-in: a test model (test_model.py) written as Robot Framework - the page resources' keywords.

It reads ops and writes Robot lines; which keyword does each action is the framework's action map
(framework_maps/robot.json, action_map.py), by the kind of the element the action is on (element_kind.py). The
language - how a value, a locator, a variable set by a keyword, a comment are written - is this module's. A
framework with other keywords gets its own map; this module does not change.

    emit_keyword(params, ops, kinds, amap)  -> (keyword lines, unmapped actions): "    [Arguments] ..." first
    TARGET                                  "robot"

Usage:
    lines, unmapped = emit_keyword(["email"], ops, {"EMAIL_INPUT": "textbox"}, action_map.load("robot"))
"""

import json
import re

import action_map
from test_model import operand_kind, robot_selector

TARGET = "robot"
INDENT = "    "
SEP = "    "
SOFT_CHECK = "Run Keyword And Warn On Failure"       # a soft check: a failure is a warning
SPECIALS = {"SPACE": "${SPACE}", "EMPTY": "${EMPTY}", "NONE": "${None}", "TRUE": "${True}", "FALSE": "${False}"}
PLACEHOLDER = re.compile(r"\{(\d+|by|assign|app|resource)(?::(\w+))?\}")
# What the language writes itself (no keyword does it): notes, a form no map has.
LANGUAGE_FORMS = {"comment", "unsupported", "call"}
# A raw selector's value as an XPath string literal (a part {"var", "quote": "xpath"}, model_builder.literal_value),
# made when the keyword runs - Robot's inline Python, written without '=', backslashes or two spaces (one cell).
XPATH_LITERAL = ("${{{{'concat(' + chr(39)*2 + ', ' + chr(39) + str(${name}).replace(chr(39), chr(39) + ', ' "
                 "+ chr(34) + chr(39) + chr(34) + ', ' + chr(39)) + chr(39) + ')'}}}}")


# ============================================================
# Operands
# ============================================================

def escape(value):
    """One cell of literal text: robot_runtime.robot_escape, the one escaping of every Robot writer (BUG-102)."""

    from robot_runtime import robot_escape
    return robot_escape(value)


def cell(operand, style=None, where=None):
    """
    An operand as a Robot cell; style "bare": a variable as an expression reads it ($name). where: how this
    keyword writes its elements (Where) - a locator as its variable (${NAME}), or as its locator file's entry
    (<Page>.<key>, its values collected for the end of the line).
    """

    kind = operand_kind(operand)
    if kind == "var" and where and where.files and operand["var"] in where.aliases:
        # In a locator file the entry takes its values itself: the alias of a filled template is the entry.
        operand, kind = {"loc": where.aliases[operand["var"]]}, "loc"
    if kind == "loc":
        return where.element(operand["loc"]) if where and where.files else f"${{{operand['loc']}}}"
    if kind == "var":
        return f"${operand['var']}" if style == "bare" else f"${{{operand['var']}}}"
    if kind == "special":
        return SPECIALS[operand["special"]]
    if kind == "text":
        text = escape(operand["text"])
        return named_safe(text) if where and where.files else text
    if kind == "raw":
        text = "".join(part["text"] if operand_kind(part) == "text"
                       else XPATH_LITERAL.format(name=part["var"]) if part.get("quote") == "xpath"
                       else cell(part) for part in operand["raw"])
        return named_safe(text) if where and where.files else text
    raise ValueError(f"not an operand: {operand}")


def named_safe(text):
    r"""A cell a Web keyword (it takes named values: &{params}) would read as name=value: each = escaped (\=)."""

    return re.sub(r"(?<!\\)=", r"\\=", text) if "=" in text else text


class Where:
    """
    How a keyword writes its elements. Without a context: as the suite's variables (${NAME}). With
    {"page", "entries": {NAME: (key, values)}, "app"} and a map whose "elements" is "locator-file": as the page's
    locator file entries (<Page>.<key>), a templated entry's values after the line (name=${name}).
    """

    def __init__(self, amap, context):
        context = context or {}
        self.files = amap.get("elements") == "locator-file" and bool(context.get("page"))
        self.page, self.app = context.get("page"), context.get("app") or ""
        self.resource = context.get("resource") or ""
        self.entries = context.get("entries") or {}
        self.aliases, self.values = {}, []

    def element(self, name):
        key, values = self.entries.get(name, (name, []))
        self.values += [v for v in values if v not in self.values]
        return f"{self.page}.{key}"

    def take_values(self):
        values, self.values = self.values, []
        return "".join(f"{SEP}{v}=${{{v}}}" for v in values)


def fill(template, op, where=None):
    """The template's placeholders filled; a placeholder whose operand the op lacks is left out with its cell."""

    args = op.get("args") or []

    def one(found):
        key, style = found.group(1), found.group(2)
        if key == "by":
            if style == "value":            # only when not the default: "    by=value"
                return f"{SEP}by=value" if op.get("by") == "value" else ""
            return op.get("by") or "label"
        if key == "assign":
            return f"${{{op['assign']}}}" if op.get("assign") else ""
        if key == "app":
            return where.app if where else ""
        if key == "resource":
            return where.resource if where else ""
        index = int(key)
        return cell(args[index], None if style == "selector" else style, where) if index < len(args) else "\0"

    line = PLACEHOLDER.sub(one, template)
    line = re.sub(rf"(?:{SEP})?\0", "", line)
    return line + (where.take_values() if where and where.files else "")


# ============================================================
# A keyword
# ============================================================

def emit_keyword(params, ops, kinds, amap=None, notes=(), context=None):
    """(the keyword's lines, the actions the map has no form for) - see the module's docstring. notes: the
    keyword's build notes - the build's report's, never written into the keyword (RUL-11). context: where its
    elements are (Where)."""

    amap = amap or action_map.load(TARGET)
    where = Where(amap, context)
    if any(op["op"] == "open" for op in ops) and (amap.get("params") or {}).get("open"):
        params = [p for p in params if p != "url"]
        own = list(amap["params"]["open"])
    else:
        own = []
    lines = []
    cells = [f"${{{name}}}" for name in params] + own
    lines += [INDENT + "[Arguments]" + "".join(f"{SEP}{c}" for c in cells)] if cells else []
    unmapped = []

    for op in ops:
        name, args = op["op"], op.get("args") or []
        if name == "comment":
            lines.append(f"{INDENT}# {args[0]['text']}")
            continue
        if name == "resolve" and op.get("assign"):
            where.aliases[op["assign"]] = args[0].get("loc")
            if where.files:
                continue                    # the entry takes its values itself: nothing to fill in first
        if name == "call":
            call = SEP.join([args[0]["text"]] + [cell(arg, None, where) for arg in args[1:]])
            lines.append(INDENT + (f"IF{SEP}${{{op['when']}}}{SEP}{call}" if op.get("when") else call))
            continue
        if name == "unsupported":
            lines.append(INDENT + (args[0]["text"] if args else "Fail    unsupported"))
            unmapped.append(args[0]["text"] if args else name)
            continue
        form = action_map.template(amap, action_map.action_of(amap, op), action_map.kind_of(op, kinds, where.aliases))
        if form is None:
            unmapped.append(name)
            lines.append(f"{INDENT}Fail{SEP}{escape(f'No Robot keyword for the action {name} (framework map)')}")
            continue
        written = [fill(line, op, where) for line in (form if isinstance(form, list) else [form])]
        if op.get("assign") and not any("{assign}" in line for line in (form if isinstance(form, list) else [form])):
            written[-1] = f"${{{op['assign']}}}={SEP}{written[-1]}"
        for line in written:
            lines.append(f"{INDENT}# {line}" if op.get("disabled") else INDENT + line)
    return lines, unmapped


# ============================================================
# The suite: the test, its locators and its keywords in one file
# ============================================================

def step_lines(step, kinds, amap):
    """
    A test step's lines: its one comment line, its pre-actions (ops), then its call of the page keyword. A model's
    further comments (a model built before RUL-11: notes) are the build report's, not written.
    """

    lines, commented = [], False
    for op in step.get("ops") or []:
        if op["op"] == "comment":
            if not commented:
                lines.append(f"{INDENT}# {op['args'][0]['text']}")
            commented = True
        else:
            lines += emit_keyword([], [op], kinds, amap)[0]
    if step.get("keyword"):
        cells = ([f"${{{step['assign']}}}="] if step.get("assign") else []) + \
            ([SOFT_CHECK] if step.get("soft") else []) + [step["keyword"]] + [f"${{{a}}}" for a in step.get("args") or []]
        lines.append(INDENT + SEP.join(cells))
    return lines


def suite_text(model, data_file_name, amap=None):
    """
    The test as one Robot suite file (a generated test's own suite, before the publisher splits it into pages):
    its settings, its locators as variables, the test case, the runtime keywords and its page keywords - every line
    written from the model (test_model.py) and the framework's action map.
    """

    import robot_runtime              # the Robot runtime's own keywords
    import runtime_scripts            # the browser settings every runtime takes

    amap = amap or action_map.load(TARGET)
    kinds = {locator["name"]: locator.get("kind") for locator in model.get("locators") or []}
    session = model.get("session")
    robot_name = data_file_name.rsplit(".", 1)[0] + ".robot"
    out = [
        "*** Settings ***",
        "Documentation       Generated by agent/src/robot_generator.py - do not edit by hand.",
        f"...                 Test case: {model.get('test_case') or ''}",
        "...",
        f"...                 Test data comes from {data_file_name} next to this suite.",
        "...                 Use another data set with:",
        f"...                 robot --variablefile path/to/other.json {robot_name}",
        "",
        "Library             Browser",
        f"Variables           {data_file_name}",
        "",
        "Suite Setup         Open Browser Session" + ("    ${SESSION}" if session else ""),
        "Suite Teardown      Close Browser    ALL",
        "",
        "",
        "*** Variables ***",
        "${HEADLESS}                 ${False}",
        f"${{BROWSER_CHANNEL}}          {runtime_scripts.DEFAULT_BROWSER_CHANNEL}",
        f"${{TIMEOUT}}                  {runtime_scripts.DEFAULT_TIMEOUT}",
    ] + ([f"${{SESSION}}                  {robot_runtime.robot_path(session)}"] if session else [])
    steps = [line for step in model.get("steps") or [] for line in step_lines(step, kinds, amap)]
    keywords = []
    for keyword in model.get("keywords") or []:
        keywords += ["", keyword["name"]] + emit_keyword(keyword.get("params") or [], keyword.get("ops") or [], kinds,
                                                        amap, keyword.get("notes") or ())[0]
    uploads = robot_runtime.calls_upload(steps + keywords)
    if uploads:
        out.append(robot_runtime.data_folders_variable(["${CURDIR}"]))   # an upload's file: next to the suite
    out.append("")

    rows = [(locator["name"], robot_selector(locator["selector"])) for locator in model.get("locators") or []]
    width = max([len(name) for name, _ in rows] + [20]) + 7
    out += [f"${{{name}}}".ljust(width) + escape(selector) for name, selector in rows]
    out += ["", "", "*** Test Cases ***", escape(model.get("test_name") or "Generated Test")]
    if model.get("documentation"):
        out.append(f"    [Documentation]    {escape(model['documentation'])}")
    out.append("    [Tags]    generated")
    out += steps
    out += ["", "", "*** Keywords ***"] + robot_runtime.OPEN_BROWSER_SESSION + [""] \
        + robot_runtime.shared_keywords(uploads) + keywords
    return "\n".join(out) + "\n"


# ============================================================
# The model with its Robot lines, for what reads Robot (the Robot publisher, a Robot run, the supervisor)
# ============================================================

def robot_parts(model, amap=None):
    """
    A copy of the model with each keyword's and step's Robot lines written from it ("lines"; a step's call values as
    cells, "arguments"; a flow's calls, "calls") - what the shared publish engine and a Robot run read.
    A part that already has its lines (a test built before the model) is left as it is.
    """

    amap = amap or action_map.load(TARGET)
    parts = json.loads(json.dumps(model))
    kinds = {locator["name"]: locator.get("kind") for locator in parts.get("locators") or []}
    for locator in parts.get("locators") or []:          # the values it takes as Robot names them: ${name}
        locator["selector"] = robot_selector(locator.get("selector"))
        if locator.get("fallbacks"):
            locator["fallbacks"] = [robot_selector(f) for f in locator["fallbacks"]]
    for keyword in parts.get("keywords") or []:
        if "lines" in keyword or "ops" not in keyword:
            continue
        keyword["lines"] = emit_keyword(keyword.get("params") or [], keyword["ops"], kinds, amap,
                                        keyword.get("notes") or ())[0]
        calls = [op for op in keyword["ops"] if op["op"] == "call"]
        if calls:
            keyword["calls"] = [{"keyword": op["args"][0]["text"], "arguments": [cell(a) for a in op["args"][1:]]}
                                for op in calls]
    for step in parts.get("steps") or []:
        if "lines" in step:
            continue
        call = dict(step, keyword=None)
        step["lines"] = step_lines(call, kinds, amap)
        step["arguments"] = [f"${{{name}}}" for name in step.get("args") or []]
    return parts
