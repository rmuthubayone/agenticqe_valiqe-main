"""
Code locator editor: Accept of a locator built in Playwright code - a
getBy* call (TypeScript, JavaScript, Java), get_by_* call (Python) or
GetBy* call (C#) - or a Selenium By call (Java), where the selector is
not written as one string anywhere:

    await page.getByRole('button', { name: 'Pay' }).click();
        healed to role=button[name="Pay now"s]  ->  getByRole('button', { name: 'Pay now', exact: true })
        healed to #pay-2025                     ->  locator('#pay-2025')
    page.getByRole(AriaRole.BUTTON, new Page.GetByRoleOptions().setName("Pay"))      (Java)
    Page.GetByRole(AriaRole.Button, new() { Name = "Pay" })                         (C#)
    driver.findElement(By.id("pay"))
        healed to xpath=//main/button[2]        ->  By.xpath("//main/button[2]")    (Selenium, Java)

A Selenium step's selector is the one the Java side made of its By
(webdriver_selector: By.id("pay") is id=pay); a heal is written as the By
of its kind (By.id, By.cssSelector, By.xpath).

The call is found by the selector Playwright made of it (the record's old
value: internal:role=button[name="Pay"i] is getByRole('button', { name:
'Pay' })): on the failing call's line first, then anywhere in that file,
then in the project's code files - written once, or it is left for a
person. Only the call is replaced; what it is called on (page, this.page,
a frameLocator) and what follows (.click()) stay. Backup, check (Python
compiled, playwright.accept.check) and Undo as for any Accept.

Usage:
    target = locate(record, config)              # {"file", "line", "column", "kind": "call", "text", ...} or {"error"}
    code = call_for(new_selector, target)        # the call written in its place
    change = apply(target, new_selector, state_dir, config=..., root=...)
"""

import json
import re
from pathlib import Path

from selfheal.editors import common


# ============================================================
# Configuration
# ============================================================

PYTHON, SCRIPT, JAVA, CSHARP = "python", "script", "java", "csharp"
METHODS = {
    "getByRole": "role", "getByText": "text", "getByLabel": "label", "getByPlaceholder": "placeholder",
    "getByTestId": "testid", "getByTitle": "title", "getByAltText": "alt",
    "get_by_role": "role", "get_by_text": "text", "get_by_label": "label", "get_by_placeholder": "placeholder",
    "get_by_test_id": "testid", "get_by_title": "title", "get_by_alt_text": "alt",
    "GetByRole": "role", "GetByText": "text", "GetByLabel": "label", "GetByPlaceholder": "placeholder",
    "GetByTestId": "testid", "GetByTitle": "title", "GetByAltText": "alt",
}
CALL = re.compile(r"\b(" + "|".join(METHODS) + r")\s*\(")
SUFFIXES = {".py": PYTHON, ".ts": SCRIPT, ".tsx": SCRIPT, ".js": SCRIPT, ".mjs": SCRIPT, ".cjs": SCRIPT,
            ".mts": SCRIPT, ".cts": SCRIPT, ".java": JAVA, ".cs": CSHARP}
# Selenium for Java: the By calls whose selector the Java side sends (webdriver_selector), in the records it makes.
WEBDRIVER = "webdriver"
WEBDRIVER_ADAPTERS = ("selenium-java",)
BY_CALL = re.compile(r"\bBy\s*\.\s*(id|cssSelector|xpath|name|className|tagName|linkText|partialLinkText)\s*\(")
STRING = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)"""


# ============================================================
# Selectors and calls: what each one asks for
# ============================================================

def text_of(literal):
    """A quoted string of code as its text."""

    body = literal[1:-1]
    if literal[0] == '"':
        try:
            return json.loads(literal)
        except ValueError:
            return body
    return re.sub(r"\\(.)", r"\1", body)


def selector_wants(selector):
    """
    (kind, value, exact) a Playwright selector asks for - internal:role=
    button[name="Pay"i] -> ("role", "button|Pay", False) - or None for one no
    getBy call makes (a CSS selector, an id).
    """

    selector = str(selector or "").strip()
    found = re.match(r'^(?:internal:)?role=([\w-]+)(?:\[name=("(?:[^"\\]|\\.)*")([is])\])?$', selector)
    if found:
        name = json.loads(found.group(2)) if found.group(2) else ""
        return "role", f"{found.group(1)}|{name}", found.group(3) == "s"
    found = re.match(r'^internal:testid=\[data-testid=("(?:[^"\\]|\\.)*")s\]$', selector)
    if found:
        return "testid", json.loads(found.group(1)), True
    found = re.match(r'^internal:(text|label)=("(?:[^"\\]|\\.)*")([is])$', selector)
    if found:
        return found.group(1), json.loads(found.group(2)), found.group(3) == "s"
    found = re.match(r'^internal:attr=\[(placeholder|title|alt)=("(?:[^"\\]|\\.)*")([is])\]$', selector)
    if found:
        return found.group(1), json.loads(found.group(2)), found.group(3) == "s"
    return None


def call_end(text, start):
    """The index just after the call's closing bracket (start: at its opening one), or None."""

    depth, quote, index = 0, None, start
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def webdriver_selector(how, value):
    """The selector the Java side sends for Selenium's By.<how>(value) (adapters/java: WebDriverHooks)."""

    return {"id": f"id={value}", "cssSelector": f"css={value}", "xpath": f"xpath={value}",
            "name": f'css=[name="{value}"]', "className": f"css=.{value}", "tagName": f"css={value}",
            "linkText": f'xpath=//a[normalize-space(.)="{value}"]',
            "partialLinkText": f'xpath=//a[contains(normalize-space(.), "{value}")]'}[how]


def call_wants(method, arguments):
    """(kind, value, exact) a getBy (or By) call asks for, or None when its arguments are not plain strings."""

    first = re.match(r"\s*(" + STRING + r")", arguments)
    if method.startswith("By."):
        if not first or arguments[first.end():].strip():
            return None
        return WEBDRIVER, webdriver_selector(method[3:], text_of(first.group(1))), True
    kind = METHODS[method]
    role = re.match(r"\s*AriaRole\s*\.\s*(\w+)", arguments) if kind == "role" else None     # Java, C#
    if not first and not role:
        return None
    value = text_of(first.group(1)) if first else role.group(1).lower()
    rest = arguments[(first or role).end():]
    exact = bool(re.search(r"\b(?:exact|Exact)\s*[:=]\s*(?:true|True)\b|\bsetExact\s*\(\s*true\s*\)", rest))
    if kind == "role":
        name = re.search(r"\b(?:name|Name)\s*[:=]\s*(" + STRING + r")|\bsetName\s*\(\s*(" + STRING + r")\s*\)", rest)
        if name is None and re.search(r"\b(?:name|Name)\s*[:=]|\bsetName\s*\(", rest):
            return None                         # a name that is not a plain string (a RegExp, a variable)
        return "role", f"{value}|{text_of(name.group(1) or name.group(2)) if name else ''}", exact
    return kind, value, exact


def same(wanted, written):
    """True when a call asks for what the selector does (case aside, as Playwright's i flag)."""

    if not (wanted and written) or wanted[0] != written[0]:
        return False
    if wanted[0] == WEBDRIVER:
        return wanted[1] == written[1]
    return wanted[1].lower() == written[1].lower()


def calls_in(text):
    """[(start, end, method, arguments)] of the getBy calls in a text."""

    found = []
    for match in CALL.finditer(text):
        end = call_end(text, match.end() - 1)
        if end is not None:
            found.append((match.start(), end, match.group(1), text[match.end():end - 1]))
    for match in BY_CALL.finditer(text):
        end = call_end(text, match.end() - 1)
        if end is not None:
            found.append((match.start(), end, "By." + match.group(1), text[match.end():end - 1]))
    return sorted(found)


# ============================================================
# Where: the call that made the record's selector
# ============================================================

def language_of(path):
    return SUFFIXES.get(Path(path).suffix.lower())


def places_in(path, wanted):
    """[{file, line, column, text, method, quote}] of the calls in a file that ask for `wanted`."""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    found = []
    for start, end, method, arguments in calls_in(text):
        if same(wanted, call_wants(method, arguments)):
            line = text.count("\n", 0, start) + 1
            column = start - (text.rfind("\n", 0, start) + 1)
            quote = (re.match(r"\s*([\"'`])", arguments) or [None, '"'])[1]
            found.append({"file": str(Path(path).resolve()), "line": line, "column": column,
                          "text": text[start:end], "method": method, "quote": quote, "kind": "call",
                          "language": language_of(path)})
    return found


def locate(record, config):
    """Where the getBy call that made the record's selector is written, or {"error"}."""

    from selfheal.editors.files import files_under

    old = record.get("old") or ""
    frame = record.get("frame") or ""
    if record.get("adapter") in WEBDRIVER_ADAPTERS:
        wanted = (WEBDRIVER, old, True) if old else None
    else:
        wanted = selector_wants(old[len(frame):] if frame and old.startswith(frame) else old)
    if wanted is None:
        return {"error": "the selector is not one a getBy call makes"}
    source = record.get("source")
    if source and language_of(source):
        here = places_in(source, wanted)
        on_line = [p for p in here if p["line"] == record.get("line")]
        if len(on_line) == 1:
            return on_line[0]
        if len(here) == 1:
            return here[0]
    root = record.get("root") or "."
    everywhere = [place for path in files_under(Path(root), config) if language_of(path)
                  for place in places_in(path, wanted)]
    if len(everywhere) == 1:
        return everywhere[0]
    if everywhere:
        where = ", ".join(f"{Path(p['file']).name}:{p['line']}" for p in everywhere[:5])
        return {"error": f"the call is written {len(everywhere)} times ({where}): which one is meant is not known"}
    return {"error": "the getBy call that made the selector was not found in the code"}


# ============================================================
# The new call
# ============================================================

def quoted(value, quote, python):
    if python or quote == '"':
        return json.dumps(value, ensure_ascii=False)
    escaped = value.replace("\\", "\\\\").replace(quote, "\\" + quote)
    return f"{quote}{escaped}{quote}"


def by_call(selector):
    """Selenium's By for a WebDriver selector (id=, css=, xpath=; a bare one is CSS, //... XPath)."""

    selector = str(selector)
    for prefix, how in (("id=", "id"), ("css=", "cssSelector"), ("xpath=", "xpath")):
        if selector.startswith(prefix):
            return f"By.{how}({json.dumps(selector[len(prefix):], ensure_ascii=False)})"
    how = "xpath" if selector.startswith(("//", "(//")) else "cssSelector"
    return f"By.{how}({json.dumps(selector, ensure_ascii=False)})"


def typed_call(selector, target):
    """
    The call in Java (getByRole(AriaRole.BUTTON, new Page.GetByRoleOptions()
    .setName("Pay"))) or C# (GetByRole(AriaRole.Button, new() { Name = "Pay" })).
    A Java call's options class is the one the old call names (Page, Locator,
    FrameLocator ...), else Page's.
    """

    csharp = target.get("language") == CSHARP
    q = (lambda value: json.dumps(value, ensure_ascii=False))
    named = (lambda method: method[0].upper() + method[1:]) if csharp else (lambda method: method)
    owner = (re.search(r"\bnew\s+(\w+)\s*\.\s*GetBy\w+Options\b", target.get("text") or "") or [None, "Page"])[1]
    wants = selector_wants(selector)
    if wants is None:
        return f"{named('locator')}({q(selector)})"
    kind, value, exact = wants
    if kind == "role":
        role, name = value.split("|", 1)
        enum = f"AriaRole.{role.capitalize()}" if csharp else f"AriaRole.{role.upper()}"
        if not name:
            return f"{named('getByRole')}({enum})"
        if csharp:
            return f"GetByRole({enum}, new() {{ Name = {q(name)}{', Exact = true' if exact else ''} }})"
        return (f"getByRole({enum}, new {owner}.GetByRoleOptions().setName({q(name)})"
                f"{'.setExact(true)' if exact else ''})")
    if kind == "testid":
        return f"{named('getByTestId')}({q(value)})"
    method = {"text": "getByText", "label": "getByLabel", "placeholder": "getByPlaceholder", "title": "getByTitle",
              "alt": "getByAltText"}[kind]
    if not exact:
        return f"{named(method)}({q(value)})"
    if csharp:
        return f"{named(method)}({q(value)}, new() {{ Exact = true }})"
    return f"{method}({q(value)}, new {owner}.{method[0].upper() + method[1:]}Options().setExact(true))"


def call_for(selector, target):
    """The call that asks for the new selector, in the target's language and quotes."""

    if str(target.get("method") or "").startswith("By."):
        return by_call(selector)
    if target.get("language") in (JAVA, CSHARP):
        return typed_call(selector, target)
    python = target.get("language") == PYTHON
    q = (lambda value: quoted(value, target.get("quote") or "'", python))
    wants = selector_wants(selector)
    if wants is None:
        return f"locator({q(selector)})"
    kind, value, exact = wants
    exact_ts, exact_py = (", exact: true", ", exact=True") if exact else ("", "")
    if kind == "role":
        role, name = value.split("|", 1)
        if not name:
            return f"get_by_role({q(role)})" if python else f"getByRole({q(role)})"
        return (f"get_by_role({q(role)}, name={q(name)}{exact_py})" if python
                else f"getByRole({q(role)}, {{ name: {q(name)}{exact_ts} }})")
    if kind == "testid":
        return f"get_by_test_id({q(value)})" if python else f"getByTestId({q(value)})"
    names = {"text": ("getByText", "get_by_text"), "label": ("getByLabel", "get_by_label"),
             "placeholder": ("getByPlaceholder", "get_by_placeholder"), "title": ("getByTitle", "get_by_title"),
             "alt": ("getByAltText", "get_by_alt_text")}[kind]
    return f"{names[1]}({q(value)}{exact_py})" if python else f"{names[0]}({q(value)}{exact_ts})"


# ============================================================
# Apply
# ============================================================

def change_call(path, target, code):
    with open(path, encoding="utf-8", newline="") as handle:
        before = handle.read()
    lines = before.split("\n")
    index, column = target["line"] - 1, target["column"]
    start = sum(len(line) + 1 for line in lines[:index]) + column
    if before[start:start + len(target["text"])] != target["text"]:
        raise ValueError(f"{Path(path).name} changed since the run: the call is not where it was written")
    after = before[:start] + code + before[start + len(target["text"]):]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(after)
    return before, after


def check(path, target, config, root):
    if target.get("language") == PYTHON:
        try:
            compile(Path(path).read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as error:
            return False, f"not valid Python after the change: {error}"
    from selfheal.editors import files
    return files.check(path, "literal", config, root)


def apply(target, new_selector, state_dir, config=None, root=None, record_id=None):
    """Accept: the call replaced by one asking for the new selector, a backup kept, the change checked."""

    path = Path(target["file"])
    code = call_for(new_selector, target)
    return common.changed(path, target["line"], lambda p: change_call(p, target, code), state_dir,
                          lambda: check(path, target, config, root),
                          {"record": record_id, "name": target.get("method"), "old": target["text"], "new": code})
