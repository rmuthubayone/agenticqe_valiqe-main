"""
Code flow editor: Accept of a flow change in Playwright code
(TypeScript, JavaScript, Python) - the steps a person showed or
described written as Playwright calls just before the failing call, at
its indentation, on the page the code there has (`page`, `this.page`,
`self.page`); or, for a step no longer needed, the failing statement
removed. As editors/robot.py does for Robot.

    // selfheal: a flow change - A missing step a person described: Agree to the new terms
    await page.locator("id=agree").click();
    await page.locator("#pay").click();            <- the failing call, as it was

A step "may not always show" (optional) is done only when its first
element shows within flow.optional_wait.

A step that opens a new tab (SH-19) is written waiting for it, and the
steps after it act on it; steps that end there move the test to it (the
page there is assigned the new tab, so the failing call and the ones
after it run in it):

    const [selfhealTab1] = await Promise.all([page.waitForEvent("popup"), page.locator("#terms").click()]);
    await selfhealTab1.waitForLoadState();
    await selfhealTab1.locator("#agree").click();
    page = selfhealTab1;

Steps that are the test's own next calls (the answer's "reorder": the
run saw them act on the same elements, SH-19): the failing statement is
moved after them, nothing written twice.

Where (flow_target): the failing call's file and line (the test code's
first stack frame). It is written only when that line starts a
statement and the page there is known; otherwise the code is shown for
a person to add by hand. A typed secret is never written.

apply_flow() keeps a backup and a log (editors.common) and checks the
file - Python is compiled; playwright.accept.check (e.g. ["npx", "tsc",
"--noEmit"]) is run when set - and puts the backup back when that fails.

Usage:
    target = flow_target(answer, config)        # {"file", "line", "language", "page", "indent", "call"} or {"error"}
    code = code_text(answer, target, config)    # the lines written
    change = apply_flow(answer, state_dir, config, root=..., record_id=...)
"""

import json
import re
from pathlib import Path

from selfheal import config as settings
from selfheal.editors import common


# ============================================================
# Configuration
# ============================================================

PYTHON, SCRIPT = "python", "script"
SUFFIXES = {".py": PYTHON, ".ts": SCRIPT, ".tsx": SCRIPT, ".js": SCRIPT, ".mjs": SCRIPT, ".cjs": SCRIPT,
            ".mts": SCRIPT, ".cts": SCRIPT}
PAGE_EXPRESSIONS = ("this.page", "self.page", "context.page", "page")      # context.page: behave's steps
FUNCTION_START = {
    SCRIPT: re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function\b|[\w$]+\s*\([^)]*\)\s*(?::[^{]*)?\{\s*$|"
                       r"(?:test|it)(?:\.\w+)?\s*\(|.*=>\s*\{\s*$)"),
    PYTHON: re.compile(r"^\s*(?:async\s+)?def\s"),
}
# A line that ends in the middle of a statement: the next line is not where a statement starts.
# (A Python line ending in ":" opens a block: a statement starts after it.)
CONTINUES = {SCRIPT: re.compile(r"[(\[,.=+\-*/&|?:<>!]\s*$|^\s*$"), PYTHON: re.compile(r"[(\[,.=+\-*/&|\\]\s*$")}
STATEMENT_START = {SCRIPT: re.compile(r"^\s*(?:await\s|return\s|const\s|let\s|var\s|[\w$][\w$.]*\s*[(.=])"),
                   PYTHON: re.compile(r"^\s*(?:await\s|return\s|[A-Za-z_][\w.]*\s*[(.=\[])")}
HEADER = "selfheal: a flow change"


def language_of(path):
    return SUFFIXES.get(Path(path).suffix.lower())


# ============================================================
# Where: the failing call
# ============================================================

def read_lines(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read().splitlines(True)


def page_at(lines, index, language):
    """The page the code at that line has: on the line itself, else in its function, else in its class."""

    def found(text):
        for expression in PAGE_EXPRESSIONS:
            if re.search(r"(?<![\w$.])" + re.escape(expression) + r"\b", text):
                return expression
        return None

    on_line = found(lines[index])
    if on_line:
        return on_line
    start = index
    while start > 0 and not FUNCTION_START[language].match(lines[start]):
        start -= 1
    in_function = found("".join(lines[start:index + 1]))
    if in_function:
        return in_function
    field = "self.page" if language == PYTHON else "this.page"
    whole = "".join(lines)
    if re.search(re.escape(field) + r"\b", whole) or (
            language == SCRIPT and re.search(r"\b(?:private|public|protected|readonly)\s+(?:readonly\s+)?page\b",
                                             whole)):
        return field
    return None


def starts_statement(lines, index, language):
    """True when the line is where a statement starts (code may be put just before it)."""

    if not STATEMENT_START[language].match(lines[index]):
        return False
    above = index - 1
    while above >= 0 and (not lines[above].strip() or lines[above].strip().startswith(("//", "#", "*", "/*"))):
        above -= 1
    if above < 0:
        return True
    previous = re.sub(r"\s*(?://|#).*$", "", lines[above].rstrip("\r\n"))
    if language == SCRIPT and previous.rstrip().endswith((";", "{", "}")):
        return True
    return not CONTINUES[language].search(previous)


def flow_target(answer, config=None):
    """{"file", "line", "language", "page", "indent", "call", "awaits"} of the failing call, or {"error"}."""

    source, line = answer.get("source"), answer.get("line")
    if not source or not line or not Path(source).is_file():
        return {"error": "the failing call's file is not known"}
    language = language_of(source)
    if language is None:
        return {"error": f"{Path(source).name}: not a TypeScript, JavaScript or Python file"}
    try:
        lines = read_lines(source)
    except (OSError, UnicodeDecodeError) as error:
        return {"error": f"{source} could not be read: {error}"}
    index = int(line) - 1
    if not 0 <= index < len(lines):
        return {"error": f"no line {line} in {Path(source).name} (the file changed since the run?)"}
    if not starts_statement(lines, index, language):
        return {"error": f"{Path(source).name}:{line} is not where a statement starts: add the steps by hand"}
    configured = ((config or {}).get("playwright") or {}).get("flow_page")
    page = configured or page_at(lines, index, language)
    if not page:
        return {"error": f"the page at {Path(source).name}:{line} is not known (set playwright.flow_page): "
                         "add the steps by hand"}
    from selfheal.flows import ends_in_new_tab
    if ends_in_new_tab(answer.get("steps")) and not assignable(page, lines, language):
        return {"error": f"the steps end in a new tab and {page} at {Path(source).name}:{line} cannot be "
                         "assigned it: move the test to the new tab by hand"}
    text = lines[index].rstrip("\r\n")
    return {"file": str(Path(source).resolve()), "line": int(line), "language": language, "page": page,
            "indent": text[:len(text) - len(text.lstrip())], "call": text.strip(),
            "awaits": language == SCRIPT or bool(re.match(r"\s*await\s", text))}


def assignable(page, lines, language):
    """True when the page expression can be given the new tab (not a TypeScript const or readonly field)."""

    if language == PYTHON:
        return True
    whole = "".join(lines)
    name = page.split(".")[-1]
    if page == name and re.search(r"\bconst\s+(?:\{[^}]*\b" + name + r"\b[^}]*\}|" + name + r"\b)", whole):
        return False
    return not (page.startswith("this.") and re.search(r"\breadonly\s+" + re.escape(name) + r"\b", whole))


# ============================================================
# The code
# ============================================================

def literal(value):
    """A string as both languages write it (JSON's escapes are valid in TypeScript, JavaScript and Python)."""

    return json.dumps(str(value), ensure_ascii=False)


def value_of(step, target, config):
    """A typed value as code: the value, or a secret's environment variable (config flow.secret_env)."""

    if not step.get("secret"):
        return literal(step.get("value") or "")
    from selfheal.flows import env_of
    env = env_of(step, config or settings.DEFAULTS)
    return f"os.environ[{literal(env)}]" if target["language"] == PYTHON else f"process.env[{literal(env)}] ?? \"\""


def expression_of(step, target, config=None):
    """One step as a Playwright call, without its await."""

    python = target["language"] == PYTHON
    locator = f"{target['page']}.locator({literal(step['selector'])})"
    if step["action"] in ("click", "check", "uncheck", "hover"):
        call = f"{locator}.{step['action']}()"
    elif step["action"] == "fill":
        call = f"{locator}.fill({value_of(step, target, config)})"
    elif step["action"] == "select":
        call = f"{locator}.{'select_option' if python else 'selectOption'}({value_of(step, target, config)})"
    elif step["action"] == "press":
        call = f"{locator}.press({literal(step.get('key') or 'Enter')})"
    else:
        raise ValueError(f"a step Accept cannot write: {step['action']}")
    return call


def call_of(step, target, config=None):
    """One step as a Playwright statement."""

    prefix = "await " if target["awaits"] else ""
    return prefix + expression_of(step, target, config) + ("" if target["language"] == PYTHON else ";")


def tab_name(number, language):
    return f"selfheal_tab{number}" if language == PYTHON else f"selfhealTab{number}"


def opened(step, target, page, tab, config):
    """The statements of a step that opens a new tab: it is done waiting for the tab, kept in `tab`."""

    python, awaits = target["language"] == PYTHON, target["awaits"]
    expression = expression_of(step, {**target, "page": page}, config)
    if not python:
        return [f"const [{tab}] = await Promise.all([{page}.waitForEvent(\"popup\"), {expression}]);",
                f"await {tab}.waitForLoadState();"]
    if awaits:
        return [f"async with {page}.expect_popup() as {tab}_info:", f"    await {expression}",
                f"{tab} = await {tab}_info.value", f"await {tab}.wait_for_load_state()"]
    return [f"with {page}.expect_popup() as {tab}_info:", f"    {expression}",
            f"{tab} = {tab}_info.value", f"{tab}.wait_for_load_state()"]


def calls_of(steps, target, config):
    """The steps' statements (no indentation of their own), a move to another tab too (see the docstring)."""

    from selfheal.flows import TAB

    python = target["language"] == PYTHON
    page, out, tabs, last = target["page"], [], 0, None
    for step in steps:
        if step.get("action") != TAB:
            out.append(call_of(step, {**target, "page": page}, config))
            last = (step, page, len(out) - 1)
            continue
        if step.get("to") == "back":
            page, last = target["page"], None
            continue
        tabs += 1
        tab = tab_name(tabs, target["language"])
        if last is not None:                    # the step before opened it: done waiting for it
            done, opener, at = last
            out[at:at + 1] = opened(done, target, opener, tab, config)
        else:                                   # opened before the steps: the newest tab
            out.append(f"{tab} = {page}.context.pages[-1]" if python else
                       f"const {tab} = {page}.context().pages().at(-1);")
        page, last = tab, None
    if page != target["page"]:
        out.append(f"{target['page']} = {page}" + ("" if python else ";"))
    return out


def code_text(answer, target, config):
    """The lines written before the failing call (its indentation, no line ends)."""

    python, indent = target["language"] == PYTHON, target["indent"]
    steps = answer.get("steps") or []
    words = " ".join(str(answer.get("text") or "").split())
    comment = "# " if python else "// "
    head = f"{indent}{comment}{HEADER}" + (f" - {words}" if words else f": {answer.get('name') or 'new steps'}")
    calls = calls_of(steps, target, config)
    from selfheal.flows import element_steps
    first_step = element_steps(steps)[:1]
    if not answer.get("optional") or not first_step or steps[0] is not first_step[0]:
        return [head] + [indent + call for call in calls]
    wait_ms = int(settings.seconds(config["flow"]["optional_wait"]) * 1000)
    first = f"{target['page']}.locator({literal(first_step[0]['selector'])})"
    inner = indent + ("    " if python else "  ")
    prefix = "await " if target["awaits"] else ""
    if python:
        return [head + " (may not always show)", f"{indent}try:",
                f"{inner}{prefix}{first}.wait_for(state=\"visible\", timeout={wait_ms})",
                f"{indent}except Exception:", f"{inner}pass  # it did not show: nothing to do", f"{indent}else:"] + \
            [inner + call for call in calls]
    return [head + " (may not always show)",
            f"{indent}if (await {first}.waitFor({{ state: \"visible\", timeout: {wait_ms} }}).then(() => true, "
            "() => false)) {"] + [inner + call for call in calls] + [f"{indent}}}"]


def why_not(answer):
    """None when Accept can write the answer, else why a person writes it."""

    if answer.get("answer") == "not_needed":
        return None
    from selfheal.flows import element_steps
    if answer.get("answer") != "steps" or not element_steps(answer.get("steps")):
        return "this answer has nothing to write"
    return None


# ============================================================
# Apply
# ============================================================

def statement_end(lines, index, language):
    """The last line of the statement starting at index (brackets closed), or None when it is not found."""

    depth, quote = 0, None
    for end in range(index, min(len(lines), index + 40)):
        line = lines[end]
        position = 0
        while position < len(line):
            ch = line[position]
            if quote:
                if ch == "\\":
                    position += 1
                elif ch == quote:
                    quote = None
            elif ch in "'\"`":
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "#" and language == PYTHON or line.startswith("//", position):
                break
            position += 1
        if depth <= 0 and quote in (None, "`"):
            # A chained call on the next line (.click()) or a line ending mid-expression: the statement goes on.
            code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`', '""', line.rstrip("\r\n"))
            code = re.sub(r"\s*#.*$" if language == PYTHON else r"\s*//.*$", "", code)
            following = lines[end + 1].lstrip() if end + 1 < len(lines) else ""
            if not following.startswith((".", "?.")) and not (code.strip() and CONTINUES[language].search(code)):
                return end
    return None


def import_at(lines):
    """Where "import os" goes in a Python file: after its last top-level import, else after its docstring."""

    last = None
    for index, line in enumerate(lines):
        if re.match(r"(?:import|from)\s+\w", line):
            last = index
    if last is not None:
        return last + 1
    if lines and re.match(r'\s*[rRuU]?("""|\'\'\')', lines[0]):
        quote = re.match(r'\s*[rRuU]?("""|\'\'\')', lines[0]).group(1)
        for index, line in enumerate(lines):
            if line.count(quote) >= (2 if index == 0 else 1):
                return index + 1
    return 0


def insert(path, target, code, python_env=False):
    before = "".join(read_lines(path))
    lines = read_lines(path)
    index = target["line"] - 1
    if index >= len(lines) or lines[index].strip() != target["call"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
    lines[index:index] = [line + newline for line in code]
    if python_env and not any(re.match(r"import os\b|from os import environ\b", line) for line in lines):
        lines.insert(import_at(lines), "import os" + newline)       # a secret's value: os.environ
    after = "".join(lines)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(after)
    return before, after


def remove(path, target):
    lines = read_lines(path)
    before = "".join(lines)
    index = target["line"] - 1
    if index >= len(lines) or lines[index].strip() != target["call"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    end = statement_end(lines, index, target["language"])
    if end is None:
        raise ValueError(f"where the statement at {Path(path).name}:{target['line']} ends is not known: "
                         "remove it by hand")
    del lines[index:end + 1]
    after = "".join(lines)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(after)
    return before, after


def move(path, target, after_line):
    """Moves the target statement after the statement at after_line, in the same block; (before, after)."""

    lines = read_lines(path)
    before = "".join(lines)
    index, later = target["line"] - 1, int(after_line) - 1
    if index >= len(lines) or lines[index].strip() != target["call"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    language = target["language"]
    end = statement_end(lines, index, language)
    later_end = statement_end(lines, later, language) if 0 <= later < len(lines) else None
    if end is None or later_end is None or later <= end:
        raise ValueError(f"where the statements at {Path(path).name}:{target['line']} and line {after_line} end is "
                         "not known: move it by hand")
    indent = len(target["indent"])
    for line in lines[end + 1:later_end + 1]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            raise ValueError(f"line {after_line} is not in the block of {Path(path).name}:{target['line']}: "
                             "move it by hand")
    text = "".join(lines[:index] + lines[end + 1:later_end + 1] + lines[index:end + 1] + lines[later_end + 1:])
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return before, text


def check(path, target, config, root):
    """(ok, output): Python compiled; then playwright.accept.check, when set."""

    if target["language"] == PYTHON:
        try:
            compile(Path(path).read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as error:
            return False, f"not valid Python after the change: {error}"
    from selfheal.editors import files
    ok, output = files.check(path, "literal", config, root)
    return ok, ("compiled; " + output) if target["language"] == PYTHON and ok else output


def apply_flow(answer, state_dir, config, root=None, record_id=None, target=None):
    """
    Accept of a flow answer in Playwright code: "steps" writes the steps
    before the failing call, "not_needed" removes the failing statement; a
    backup, the check and the log. target: where the report showed it
    would be written (refused when that line changed since). Returns
    common.changed()'s result. Raises ValueError.
    """

    target = target or flow_target(answer, config)
    if "error" in target:
        raise ValueError(target["error"])
    why = why_not(answer)
    if why:
        raise ValueError(why)
    path = Path(target["file"])
    if answer.get("answer") == "not_needed":
        return common.changed(path, target["line"], lambda p: remove(p, target), state_dir,
                              lambda: check(path, target, config, root),
                              {"record": record_id, "name": target["call"], "old": target["call"], "new": None})
    after = (answer.get("reorder") or {}).get("after")
    if after:
        return common.changed(path, target["line"], lambda p: move(p, target, after), state_dir,
                              lambda: check(path, target, config, root),
                              {"record": record_id, "name": target["call"], "old": target["call"],
                               "new": f"{target['call']} (moved after line {after})"})
    code = code_text(answer, target, config)
    python_env = target["language"] == PYTHON and any(step.get("secret") for step in answer.get("steps") or [])
    return common.changed(path, target["line"], lambda p: insert(p, target, code, python_env), state_dir,
                          lambda: check(path, target, config, root),
                          {"record": record_id, "name": answer.get("name"), "old": target["call"],
                           "new": "\n".join(code)})
