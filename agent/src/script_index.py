"""
Script index: the page methods and flows already published in a script framework's project (Playwright
TypeScript, JavaScript or Python, Apps/<app>/<the map's folder>/), read by code from the framework's map alone -
the same entries framework_index.py reads from Robot page resources, so a build reuses a published method or
flow as it reuses a published keyword (framework_index.offered_keywords, reuse_names, is_published). No model.

What is read, and where the map says it is:

    page classes      files "page" (pages/methods/{class}.ts, pages/{module}.py); the class by the line of
                      "page_file" that names {class}
    methods, flows    "member": the line naming {method} (its parameters: {params} / {comma_params}) and the
                      line naming {doc} / {doc_literal} (the keyword's name; a flow's says it is one: FLOW_DOC)
    locators          the method's language "locate" calls ({key}), looked up in Apps/<app>/Pages/locators/
                      <class>.locators.json (a {{value}} in a selector: a template, as ${value} in Robot)
    page, tests       the class's header (publish_engine.PAGE_NOTE, TESTS_NOTE)

Usage:
    entries = script_index.load(Path("Apps/<app>"), "playwright-ts")
"""

import json
import re
from pathlib import Path

import framework_index
import script_language
from framework_publisher import FRAME_HOP
from learning_store import locator_file
from locator_agent import classify_action
from publish_engine import FLOW_DOC, PAGE_NOTE, TESTS_NOTE
from qe_common import tokenize_text

QUOTED = r'"(?:[^"\\]|\\.)*"'
VALUE = re.compile(r"\{\{(\w+)\}\}")
_CACHE = {}      # (root, target) -> (its files' mtimes, the index)


def note_pattern(template, groups):
    """A template as a pattern: the placeholders in `groups` named groups of those patterns, any other any text."""

    parts, last = [], 0
    for match in re.finditer(r"\{(\w+)\}", template):
        parts.append(re.escape(template[last:match.start()]))
        name = match.group(1)
        parts.append(f"(?P<{name}>{groups[name]})" if name in groups else ".*?")
        last = match.end()
    return "".join(parts) + re.escape(template[last:])


def line_pattern(line, groups):
    """A line of a map's template as a whole-line pattern (its indent any)."""

    return re.compile(r"^[ \t]*" + note_pattern(line.strip(), groups) + r"[ \t]*$", re.M)


def reader(target):
    """The patterns a framework's map gives for its published page classes."""

    amap = script_language.load(target)
    files, lang = amap["files"], amap["language"]

    def at(lines, *names):
        return next(i for i, line in enumerate(lines) if any("{" + n + "}" in line for n in names))

    member = files["member"]
    method_at, doc_at = at(member, "method"), at(member, "doc", "doc_literal")
    return {
        # The folder publish writes: the map's, or the one an older name of the framework always had (BUG-111).
        "folder": script_language.folder(target, amap),
        "glob": script_language.fill(files["page"], {"class": "*", "module": "*"}),
        "class": line_pattern(files["page_file"][at(files["page_file"], "class")], {"class": r"\w+"}),
        "method": line_pattern(member[method_at], {"method": r"\w+", "params": ".*?", "comma_params": ".*?"}),
        "doc": line_pattern(member[doc_at], {"doc": ".+?", "doc_literal": QUOTED}),
        "doc_first": doc_at < method_at,
        "locate": re.compile(re.escape(lang["locate"].split("{key}")[0]) + f"({QUOTED})"),
        "self": lang.get("self"),
    }


def locator_selector(entry):
    """A locator file entry as one selector (its iframes joined), a {{value}} written ${value}."""

    hops = [hop.get("primary", "") for hop in entry.get("frame") or []] + [entry.get("primary", "")]
    return VALUE.sub(r"${\1}", FRAME_HOP.join(hop for hop in hops if hop))


def keyword_name(doc, method):
    """The published keyword's name: its doc (a flow's without what it calls), else its method's words."""

    if doc:
        marker = FLOW_DOC.split("{name}", 1)[1].split("{calls}", 1)[0]
        return doc.split(marker, 1)[0].strip() if marker in doc else doc.strip()
    return " ".join(word.capitalize() for word in re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", method).replace("_", " ").split())


def read_page(file, root, patterns):
    """[keyword entry] of one published page class (framework_index.keyword_entry's shape)."""

    text = Path(file).read_text(encoding="utf-8")
    found = patterns["class"].search(text)
    if not found:
        return []
    page_class = found.group("class")
    page = re.search(note_pattern(PAGE_NOTE, {"page": ".+?", "page_class": re.escape(page_class)}), text)
    tests = re.search(note_pattern(TESTS_NOTE, {"tests": ".*"}), text)
    tests = [t.strip() for t in tests.group("tests").split(",") if t.strip() not in ("", "-")] if tests else []
    try:
        locators = json.loads(locator_file(root, page_class).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        locators = {}
    methods = list(patterns["method"].finditer(text))
    docs = list(patterns["doc"].finditer(text))
    entries = []
    for i, method in enumerate(methods):
        end = methods[i + 1].start() if i + 1 < len(methods) else len(text)
        if patterns["doc_first"]:
            since = methods[i - 1].end() if i else 0
            doc = next((d for d in reversed(docs) if since <= d.start() < method.start()), None)
        else:
            doc = next((d for d in docs if method.end() <= d.start() < end), None)
        doc_text = None
        if doc is not None:
            doc_text = json.loads(doc.group("doc_literal")) if "doc_literal" in doc.groupdict() else doc.group("doc")
        name = keyword_name(doc_text, method.group("method"))
        groups = method.groupdict()
        params = groups.get("params") if groups.get("params") is not None else groups.get("comma_params") or ""
        arguments = [m.group(1) for m in (re.match(r"\s*(\w+)", p) for p in params.split(","))
                     if m and m.group(1) != patterns["self"]]
        own, templates = [], []
        for key in patterns["locate"].findall(text[method.end():end]):
            entry = locators.get(json.loads(key))
            if not isinstance(entry, dict) or not entry.get("primary"):
                continue
            selector = locator_selector(entry)
            pattern = framework_index.locator_pattern(selector)
            kept = templates if entry.get("params") or "${" in selector else own
            if pattern is not None and pattern.pattern not in {p.pattern for p in kept}:
                kept.append(pattern)
        words = tokenize_text(name)
        entries.append({"page": page.group("page") if page else page_class, "name": name,
                        "action_type": classify_action(words[0] if words else ""), "arguments": arguments,
                        "locators": own, "templates": templates, "tests": tests})
    return entries


def load(root, target):
    """[keyword entry] of every published page class of the project (cached while its files are unchanged)."""

    root = Path(root)
    patterns = reader(target)
    folder = root / patterns["folder"]
    files = sorted(folder.glob(patterns["glob"])) if folder.is_dir() else []
    located = sorted((root / "Pages" / "locators").glob("*.locators.json")) + sorted(
        (root / "Pages").glob("*.locators.json"))
    stamp = tuple((str(f), f.stat().st_mtime) for f in files + located)
    cached = _CACHE.get((str(root), target))
    if cached and cached[0] == stamp:
        return cached[1]
    entries = [entry for file in files for entry in read_page(file, root, patterns)]
    _CACHE[(str(root), target)] = (stamp, entries)
    return entries
