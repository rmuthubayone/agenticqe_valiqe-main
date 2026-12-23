"""
Selenium locator editor: Accept of a locator healed in a plain Selenium
test (Python: adapters/selenium_py) - the By locator changed where the
code writes it, strategy and value together:

    driver.find_element(By.ID, "checkout-old")
    CHECKOUT = (By.ID, "checkout-old")
    find_element(by="id", value="checkout-old")
        healed to xpath://button[...]  ->  By.XPATH, '//button[...]'  ("xpath", value='//button[...]')

Where (locate): the record's old locator (id:checkout-old: By.ID and
"checkout-old") written as a By pair - By.<NAME> or its string ("id",
"css selector" ...), then the value as one string - on the failing call's
line first, then anywhere in that file, then in the project's Python
files (playwright.accept.files): written once, or it is left for a
person. Not as a pair: the value alone - a locator file's entry (JSON,
YAML, key = value), a constant (CHECKOUT_ID = "checkout-old") the code
gives to find_element with its By - is changed only when the healed
locator has the same strategy (the code there says the strategy).

Backup, check (the Python compiled; playwright.accept.check when set)
and Undo as for any Accept (editors.common).

Usage:
    target = locate(record, config)             # {"file", "line", "column", "kind": "by", "text", ...} or {"error"}
    code = code_for("xpath://button", target)   # the pair written in its place
    change = apply(target, new_locator, state_dir, config=..., root=...)
"""

import ast
import re
from pathlib import Path

from selfheal.adapters.selenium_py.page import to_by
from selfheal.editors import code_locator, common, files


# ============================================================
# Configuration
# ============================================================

CONSTANTS = {"ID": "id", "NAME": "name", "XPATH": "xpath", "CSS_SELECTOR": "css selector", "LINK_TEXT": "link text",
             "PARTIAL_LINK_TEXT": "partial link text", "TAG_NAME": "tag name", "CLASS_NAME": "class name"}
CONSTANT_OF = {by: name for name, by in CONSTANTS.items()}
PAIR = re.compile(
    r"(?P<by>\bBy\s*\.\s*(?P<constant>" + "|".join(CONSTANTS) + r")\b"
    r"|(?P<q>[\"'])(?P<name>" + "|".join(CONSTANTS.values()) + r")(?P=q))"
    r"\s*,\s*(?P<key>value\s*=\s*)?"
    r"(?P<literal>[rRuU]?(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'))")
# What names a pair written at a line's start: CHECKOUT = (, self.checkout: tuple = (, "checkout": (
ASSIGNED = re.compile(r"""^\s*(?:[\w.]+\.)?["']?([A-Za-z_]\w*)["']?\s*(?::[^=\n]*=|[:=])\s*[(\[]?\s*$""")
QUOTES = ('"', "'")


# ============================================================
# Where: the By pair of the record's locator
# ============================================================

def value_of(literal):
    try:
        found = ast.literal_eval(literal)
    except (ValueError, SyntaxError):
        return None
    return found if isinstance(found, str) else None


def pairs_in(path, by, value, text=None):
    """[{file, line, column, kind: "by", text, style, quote, key, name}] of the By pairs in a file written with
    this strategy and value."""

    if text is None:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []
    if value not in text and "\\" not in text:
        return []
    found = []
    for match in PAIR.finditer(text):
        written = CONSTANTS[match.group("constant")] if match.group("constant") else match.group("name")
        if written != by or value_of(match.group("literal")) != value:
            continue
        start = match.start()
        line_start = text.rfind("\n", 0, start) + 1
        name = ASSIGNED.search(text[line_start:start])
        literal = match.group("literal")
        found.append({"file": str(Path(path).resolve()), "line": text.count("\n", 0, start) + 1,
                      "column": start - line_start, "kind": "by", "text": match.group(0),
                      "style": "constant" if match.group("constant") else "string",
                      "quote": literal.lstrip("rRuU")[0], "key": match.group("key") or "",
                      "name": name.group(1) if name else None, "language": code_locator.PYTHON, "by": by})
    return found


def python_files(root, config):
    return [path for path in files.files_under(Path(root or "."), config) if path.suffix.lower() == ".py"]


def places_of(record, config, by, value):
    """The pairs written for the record's locator: on its line, else in its file, else in the project."""

    source = record.get("source")
    if source and str(source).endswith(".py"):
        here = pairs_in(source, by, value)
        on_line = [place for place in here if place["line"] == record.get("line")]
        if len(on_line) == 1:
            return on_line
        if len(here) == 1:
            return here
    return [place for path in python_files(record.get("root"), config) for place in pairs_in(path, by, value)]


def locate(record, config):
    """Where the record's By locator is written (see the module docstring), or {"error"}."""

    old = record.get("old") or ""
    if not old:
        return {"error": "the step's locator is not known"}
    by, value = to_by(old)
    found = places_of(record, config, by, value)
    if len(found) == 1:
        return found[0]
    if found:
        where = ", ".join(f"{Path(p['file']).name}:{p['line']}" for p in found[:5])
        return {"error": f"the locator is written {len(found)} times ({where}): which one is meant is not known"}
    alone = files.locate({**record, "old": value, "frame": None}, config)
    if "error" in alone:
        return {"error": f"the locator ({by}, {value!r}) is not written as a By pair or as one value in the "
                         "project's files: change it by hand"}
    new_by = to_by(record.get("new"))[0] if record.get("new") else by
    if new_by != by:
        return {"error": f"{Path(alone['file']).name}:{alone['line']} writes the value alone, and the code gives it "
                         f"to find_element as {by!r}: the healed locator is {new_by!r} - change it by hand"}
    return {**alone, "by": by}


def name_of(selector, root, config):
    """The name the step's By locator is written under (CHECKOUT = (By.ID, "checkout")), when written once."""

    by, value = to_by(selector)
    found = [place for path in python_files(root, config) for place in pairs_in(path, by, value)]
    return found[0]["name"] if len(found) == 1 else None


# ============================================================
# The new pair
# ============================================================

def literal(value, quote):
    """A Python string of the value, in the quote the code used (the other one when that saves escapes)."""

    other = QUOTES[1 - QUOTES.index(quote)] if quote in QUOTES else '"'
    if quote in value and other not in value:
        quote = other
    return quote + value.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote


def code_for(selector, target):
    """The By pair for the new locator, written as the old one was (By.XPATH or "xpath", value= kept)."""

    by, value = to_by(selector)
    quote = target.get("quote") or '"'
    strategy = f"By.{CONSTANT_OF[by]}" if target.get("style") == "constant" else literal(by, quote)
    return f"{strategy}, {target.get('key') or ''}{literal(value, quote)}"


# ============================================================
# Apply
# ============================================================

def apply(target, new_locator, state_dir, config=None, root=None, record_id=None):
    """Accept: the pair (or the value alone, same strategy) changed, a backup kept, the change checked."""

    if target.get("kind") != "by":
        by, value = to_by(new_locator)
        if target.get("by") and by != target["by"]:
            raise ValueError(f"the value is given to find_element as {target['by']!r}: a {by!r} locator cannot be "
                             "written there")
        return files.apply(target, value, state_dir, config=config, root=root, record_id=record_id)
    path = Path(target["file"])
    code = code_for(new_locator, target)
    return common.changed(path, target["line"], lambda p: code_locator.change_call(p, target, code), state_dir,
                          lambda: code_locator.check(path, target, config, root),
                          {"record": record_id, "name": target.get("name"), "old": target["text"], "new": code})
