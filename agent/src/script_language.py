"""
Script languages: how a framework of the Playwright family writes its code - its expressions, its page and test files
and its runtime - read from the framework's map (framework_maps/<framework>.json: "language", "files", "runtime").
The publish engine (publish_engine.ScriptWriter) and the plug-in (plugin_script.py) write every such framework from
the test model with what this module reads; nothing here names a language, so a framework of another language is a
map of its own (and its runtime in script_support/), not code.

    script_targets()            the frameworks whose map has a "language": the publish engine writes them
    canonical(target)           a target's map name: an older name a map lists in its "aliases" is that map's
    load(target)                the framework's map (by its name or an older one)
    not_offered(targets, offered)   why targets asked for cannot be written (withdrawn_frameworks.json, or unknown)
    language(amap)              ScriptLanguage: the map's "language" (names, literals, statements, comments)
    fill(template, values)      a template's {name} placeholders filled; other braces left as they are
    expand(lines, values, sections)   a file's template lines, a line that is only {section} replaced by its lines
    runtime_files(amap, marker) {published path: text} of the framework's runtime (script_support/<from>/)

A map's "language" (all templates; {name} is a placeholder):
    title                       the language's name, for a person ("TypeScript")
    names                       "camel" (productName) or "snake" (product_name): variables and methods
    literals                    SPACE, EMPTY, NONE, TRUE, FALSE as the language writes them
    end                         what ends a statement (";" or "")
    comment                     a comment line
    declare, assign             a variable's first assignment and a later one; declare_empty: one declared only
    return, unsupported         a return; a statement that fails saying what has no form
    param, param_default        a method's parameter, without and with a default
    locate, locate_with, locate_param   an element of the page's locator file, without and with its values
    raw, to_text, xpath_literal         an element by its selector; a value as text; a value as an XPath literal
    self, self_call, when       the page object's own name; a call of its own method; a call made only when a switch
                                is on (a flow)
    test_scope                  the names a test file uses itself: a data field never hides one of them
    reserved_members            the base page's members a page method must not be named as

Usage:
    amap = script_language.load("playwright-py")
    lang = script_language.language(amap)
    lang.statement("total", "self.get_text(...)", declared)       # 'total = self.get_text(...)'
"""

import json
import re
from functools import lru_cache
from pathlib import Path

import action_map

SUPPORT_DIR = Path(__file__).resolve().parent / "script_support"
# The frameworks no longer offered, with why ({name: reason}): a project or command asking for one is told so.
WITHDRAWN_FILE = Path(__file__).resolve().parent / "withdrawn_frameworks.json"
PLACEHOLDER = re.compile(r"\{(\w+)\}")
SECTION = re.compile(r"^\{(\w+)\}$")
# An XPath string literal made when the test runs: concat('', 'piece', "'", 'piece').
XPATH_HEAD, XPATH_GLUE, XPATH_TAIL = json.dumps("concat('', '"), json.dumps("', \"'\", '"), json.dumps("')")


# ============================================================
# The maps
# ============================================================

@lru_cache(maxsize=None)
def _maps():
    """{name: map} of every framework map with a "language" (the script frameworks)."""

    found = {}
    for path in sorted(action_map.MAPS_DIR.glob("*.json")):
        try:
            amap = action_map.load(str(path))
        except ValueError:
            continue
        if isinstance(amap.get("language"), dict):
            found[amap.get("framework") or path.stem] = amap
    return found


def script_targets():
    """The frameworks the publish engine writes as scripts: the maps with a "language"."""

    return tuple(sorted(_maps()))


def aliases():
    """{older name: map name} the maps list ("aliases")."""

    return {alias: name for name, amap in _maps().items() for alias in amap.get("aliases") or ()}


def canonical(target):
    """A target's map name: an older name a map lists is that map's; any other name as it is."""

    target = str(target or "").strip()
    return aliases().get(target, target)


def folder(requested, amap):
    """
    The folder a script framework publishes into under Apps/<app>/: its map's, but a project that asks for the
    framework by an older name (an alias) keeps the folder that name always had, so its hand edits and runs stay.
    """

    requested = str(requested or "").strip()
    return requested if requested in aliases() else amap["files"]["folder"]


def load(target):
    """The framework's map, by its name or an older one."""

    return action_map.load(canonical(target))


def withdrawn():
    """{framework: why} the frameworks no longer offered (withdrawn_frameworks.json): data, so a framework withdrawn
    later is a line there, not code."""

    try:
        found = json.loads(WITHDRAWN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: str(why) for name, why in found.items() if not name.startswith("/")}


def not_offered(targets, offered):
    """
    What to tell the person when a target asked for is not among `offered`: a withdrawn framework by name with why
    (its folder in a project is left as it is), any other as unknown; "" when every target is offered.
    """

    asked = [str(t).strip() for t in targets if str(t).strip()]
    gone, why = withdrawn(), []
    for target in [t for t in asked if t in gone and t not in offered]:
        why.append(f"{target} is no longer offered: {gone[target]}")
    unknown = [t for t in asked if t not in offered and t not in gone]
    if unknown:
        why.append(f"unknown framework target(s) {', '.join(unknown)}")
    return f"{'; '.join(why)}. Choose from: {', '.join(offered)}" if why else ""


# ============================================================
# Templates
# ============================================================

def fill(template, values):
    """The template with each {name} of `values` filled in (one pass); any other brace stays."""

    return PLACEHOLDER.sub(lambda found: str(values[found.group(1)]) if found.group(1) in values
                           else found.group(0), template)


def expand(lines, values, sections=None):
    """A file's lines: a template line that is only {section} becomes that section's lines (none: the line goes)."""

    sections = sections or {}
    out = []
    for line in lines:
        found = SECTION.match(line)
        if found and found.group(1) in sections:
            out += list(sections[found.group(1)])
        else:
            out.append(fill(line, values))
    return out


# ============================================================
# Names
# ============================================================

def _snake(text):
    from script_publisher import snake
    return snake(text)


def _camel(text):
    from script_publisher import camel
    return camel(text)


class ScriptLanguage:
    """A language's expressions and statements, as its framework map's "language" writes them."""

    def __init__(self, amap):
        spec = amap.get("language")
        if not isinstance(spec, dict):
            raise ValueError(f"the map of {amap.get('framework')} has no \"language\"")
        self.amap, self.spec = amap, spec
        self.framework = amap.get("framework")
        self.title = spec["title"]
        self.snake_names = spec.get("names") == "snake"
        self.python = self.snake_names              # script_publisher.local_var's older test
        self.specials = dict(spec["literals"])
        self.test_scope = frozenset(spec.get("test_scope") or ())
        self.end = spec.get("end", "")

    def form(self, template_name, **values):
        return fill(self.spec[template_name], values)

    # ---------------------------------------------------- names
    def var(self, name):
        return _snake(name) if self.snake_names else _camel(_snake(name))

    def method(self, snake_name):
        return snake_name if self.snake_names else _camel(snake_name)

    def joined(self, stem, word):
        """A name with a word added (a local name that would hide another): product_value / productValue."""
        return f"{stem}_{word}" if self.snake_names else stem + word.capitalize()

    # ---------------------------------------------------- values
    def string(self, text):
        return json.dumps(str(text), ensure_ascii=False)

    def locate(self, key, params):
        if not params:
            return self.form("locate", key=json.dumps(key))
        pairs = ", ".join(self.form("locate_param", name=name, value=value) for name, value in params)
        return self.form("locate_with", key=json.dumps(key), params=pairs)

    def raw(self, expr):
        return self.form("raw", expr=expr)

    def concat(self, parts):
        return " + ".join(p if p.startswith('"') else self.form("to_text", expr=p) for p in parts)

    def xpath_literal(self, expr):
        return self.form("xpath_literal", expr=expr, head=XPATH_HEAD, glue=XPATH_GLUE, tail=XPATH_TAIL,
                         quote=json.dumps(chr(39)))

    # ---------------------------------------------------- statements
    def comment(self, text):
        return self.form("comment", text=text)

    def statement(self, assign, expr, declared):
        if not assign:
            return expr + self.end
        if assign in declared:
            return self.form("assign", name=assign, expr=expr) + self.end
        declared.add(assign)
        return self.form("declare", name=assign, expr=expr) + self.end

    def declare_empty(self, name):
        return self.form("declare_empty", name=name) + self.end

    def returns(self, expr):
        return self.form("return", expr=expr) + self.end

    def unsupported(self, message):
        return self.form("unsupported", message=json.dumps(message)) + self.end

    def param(self, name, default):
        return self.form("param", name=name) if default is None else \
            self.form("param_default", name=name, default=default)

    def self_call(self, method, args):
        return self.form("self_call", method=method, args=", ".join(args)) + self.end

    def when(self, condition, statement):
        return self.form("when", condition=condition, statement=statement)

    def members_called(self, expression):
        """The page object's own members an expression of the action map calls (this.click( -> click)."""
        return re.findall(rf"\b{re.escape(self.spec['self'])}\.(\w+)\s*\(", str(expression))


@lru_cache(maxsize=None)
def _language(framework):
    return ScriptLanguage(load(framework))


def language(amap):
    """The ScriptLanguage of a map (a named map's is made once)."""

    name = amap.get("framework")
    if name and name in _maps() and _maps()[name] is amap:
        return _language(name)
    return ScriptLanguage(amap)


# ============================================================
# The runtime
# ============================================================

def playwright_version():
    """The Python Playwright of the venv: the generated tests use the same release, so its browsers."""

    from script_publisher import playwright_version as version
    return version()


def runtime_values():
    """The values a runtime's constants take when published (runtime_scripts.py's: every runtime acts alike)."""

    from runtime_scripts import COVER_CHECKS, COVER_PAUSE, MARK_SCRIPT, SPOT_SCRIPT, UNCOVER_SCRIPT, settle_script
    import framework_git          # the folder a project's runs write their results in (git-ignored in a copy)
    import secret_values          # the one secret rule's words (secret_words.json, extended by the config)
    import execution_report_data  # the name of the records a test keeps for its execution report (one reader)
    pause = float(re.sub(r"[^\d.]", "", COVER_PAUSE) or 0.5)
    return {"spot_script": json.dumps(SPOT_SCRIPT), "cover_checks": str(COVER_CHECKS),
            "cover_pause_ms": str(int(pause * 1000)), "cover_pause_s": str(pause),
            "uncover_script": json.dumps(UNCOVER_SCRIPT), "mark_script": json.dumps(MARK_SCRIPT),
            "settle_script": json.dumps(settle_script()),
            "secret_words": json.dumps(secret_values.secret_words()),
            "typed_secrets_folder": json.dumps(framework_git.RESULTS_FOLDER),
            "report_data": json.dumps(execution_report_data.ATTACHMENT)}


def fill_constants(text, form, constants):
    """Each constant's line of the runtime (form: "const {name} = {value};") given its value: the first line of that
    form for the name, whatever value it had."""

    for name, value in constants.items():
        line = fill(form, {"name": name, "value": value})
        pattern = "^" + re.escape(fill(form, {"name": name, "value": "\x00"})).replace("\x00", ".*") + ".*$"
        text = re.sub(pattern, lambda _: line, text, count=1, flags=re.M)
    return text


def runtime_files(amap, marker=""):
    """
    {published path: text} of the framework's runtime, as its map's "runtime" says: "files" {path: source file of
    script_support/<from>/}, "texts" {path: text} ({marker}: who wrote it; {playwright_version}), "json" {path: content}
    ({playwright_version}), "constants" {"file", "form", "values": {name: runtime_values() key}} (or a list of them,
    one per file).
    """

    runtime = amap.get("runtime") or {}
    folder = SUPPORT_DIR / runtime.get("from", "")
    files = {path: (folder / source).read_text(encoding="utf-8") for path, source in (runtime.get("files") or {}).items()}
    constants = runtime.get("constants")
    if constants:
        values = runtime_values()
        for each in constants if isinstance(constants, list) else [constants]:
            files[each["file"]] = fill_constants(files[each["file"]], each["form"],
                                                 {name: values[key] for name, key in each["values"].items()})
    # A text names the Playwright release VALIQE was built with ({playwright_version}), as a JSON file does.
    files.update({path: fill(text, {"marker": marker, **({"playwright_version": playwright_version()}
                                                          if "{playwright_version}" in text else {})})
                  for path, text in (runtime.get("texts") or {}).items()})

    def versioned(value):
        if isinstance(value, dict):
            return {k: versioned(v) for k, v in value.items()}
        if isinstance(value, list):
            return [versioned(v) for v in value]
        return fill(value, {"playwright_version": playwright_version()}) if isinstance(value, str) else value

    files.update({path: json.dumps(versioned(content), indent=2) + "\n"
                  for path, content in (runtime.get("json") or {}).items()})
    return files
