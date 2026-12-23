"""
Framework index: the keywords already published in the framework the
agents write to (agent/framework.json), read by code - each with its
page, name, action type (its first word, as the action catalog reads a
step's action), arguments, the locators it acts on and the tests using
it. No model.

The build uses it in two places, so a step on an element a published
keyword already acts on reuses that keyword instead of making a new one:

    Identify pages  among the elements of a state that match a step's
                    words equally well, the one a published keyword acts
                    on is tried first (crawl_scans._shows)
    Plan steps    a step bound to such an element, with the same action
                    type, takes the published keyword's name (reuse_names);
                    Publish then finds it the same keyword by what it does

A published locator matches an element when it is one of the element's
recorded selectors, the runtime's suffixes (>> visible=true, >> nth=0)
left out. A locator with an argument (role=link[name="${product}"]) is a
template for the items a step names by its test data: it matches only
for a step that passes a value, its argument standing for any text.

Usage (what the index holds):
    python agent\\src\\framework_index.py
"""

import argparse
import json
import re
from pathlib import Path

from dated_values import exact_forms_of
from locator_agent import classify_action
from qe_common import framework_dir, publish_layout, tokenize_text
from robot_merge import keyword_blocks, key, variable_values
import state_home


# ============================================================
# Configuration
# ============================================================

DEFAULT_PAGES = "Resources/pages"

VARIABLE = re.compile(r"\\?\$\{([^}]+)\}")
SUFFIX = re.compile(r"(?:\s*>>\s*(?:visible=true|nth=-?\d+))+\s*$")
USED_BY = re.compile(r"Used by:\s*(.+)$")
NUMBERED = re.compile(r"\s\d+$")         # a near-duplicate the publisher numbered
DATA_MARK = re.compile(r"\|\|[^|]+\|\|")
VALUE_ACTIONS = ("INPUT", "SELECT", "VERIFY", "PRESS")

_INDEX = {}      # pages folder -> (its files' mtimes, the index)
_SCANS = {}      # scan path -> {element key: [selector]}


# ============================================================
# Reading the framework
# ============================================================

def pages_folder(config_file=None):
    """The framework's published pages folder, else None (no framework configured)."""

    layout = publish_layout(config_file)
    if not layout:
        return None
    folder = framework_dir(config_file) / (layout.get("pages") or DEFAULT_PAGES)
    return folder if folder.is_dir() else None


def locator_pattern(value):
    """A published locator as a pattern over recorded selectors: arguments match any text."""

    value = SUFFIX.sub("", str(value or "").strip())
    if not value:
        return None
    parts = VARIABLE.split(value)
    # split: text, name, text, name, ... - the names are the arguments
    source = "".join(re.escape(part) if i % 2 == 0 else ".+?" for i, part in enumerate(parts))
    exact = exact_forms_of(value) if len(parts) == 1 else None
    # a stable-part locator ([data-testid^="x-"]) also stands for the exact selector of a record or day (dated_values)
    return re.compile("^(?:" + source + "|" + exact + ")$" if exact else "^" + source + "$")


def keyword_entry(page, name, lines, values, elements=None, tests_of=None):
    """
    One published keyword: its page, name, action type, arguments, locator patterns, tests. values: {variable key:
    selector} of the file's ${VARIABLES}; elements: {"<Page>.<key>": selector} of an application's locator files
    (the Web layer names an element so); tests_of: the file's own list, when its keywords name none.
    """

    arguments, locators, templates, tests = [], [], [], []
    for line in lines:
        cells = [cell.strip() for cell in re.split(r"\s{2,}|\t", line.strip()) if cell.strip()]
        if not cells:
            continue
        if cells[0] == "[Arguments]":
            arguments = [VARIABLE.sub(r"\1", cell) for cell in cells[1:]]
        elif cells[0] == "[Documentation]":
            used = USED_BY.search(" ".join(cells[1:]))
            tests = [t.strip() for t in used.group(1).split(",")] if used else []
        else:
            for cell in cells:
                if elements and cell in elements:
                    pattern = locator_pattern(elements[cell])
                    found = templates if VARIABLE.search(elements[cell]) else locators
                    if pattern is not None and pattern.pattern not in {p.pattern for p in found}:
                        found.append(pattern)
                for variable in VARIABLE.findall(cell):
                    value = values.get(key(variable))
                    pattern = locator_pattern(value) if value else None
                    found = templates if VARIABLE.search(str(value or "")) else locators
                    if pattern is not None and pattern.pattern not in {p.pattern for p in found}:
                        found.append(pattern)
    words = tokenize_text(name)
    return {"page": page, "name": name, "action_type": classify_action(words[0] if words else ""),
            "arguments": arguments, "locators": locators, "templates": templates, "tests": tests or list(tests_of or ())}


_SOURCE = {}     # the script project a build publishes into (use): {"root", "target"}


def use(app_root=None, target=None):
    """
    The framework the build publishes into, for load_index() without a folder (app_root: Apps/<app>): a script
    framework's project (target: a map with a language - playwright-ts, playwright-js, playwright-py) - its
    published page methods and flows, read from its map (script_index.py); a Robot application (target robot) - its
    page resources and locator files (load_app); else (nothing given) agent/framework.json's Robot pages.
    """

    _SOURCE.clear()
    if app_root and target:
        _SOURCE.update(root=Path(app_root), target=target)


def load_index(folder=None):
    """[keyword entry] of every published page resource, or of the script project use() names (cached while the
    files are unchanged)."""

    if folder is None and _SOURCE:
        import script_language
        if script_language.canonical(_SOURCE["target"]) not in script_language.script_targets():
            return load_app(_SOURCE["root"])
        import script_index
        return script_index.load(_SOURCE["root"], _SOURCE["target"])
    folder = Path(folder) if folder else pages_folder()
    if folder is None or not folder.is_dir():
        return []
    files = sorted(folder.glob("*.resource"))
    stamp = tuple((f.name, f.stat().st_mtime) for f in files)
    cached = _INDEX.get(str(folder))
    if cached and cached[0] == stamp:
        return cached[1]
    entries = []
    for file in files:
        text = file.read_text(encoding="utf-8")
        values = variable_values(text)
        for name, lines in keyword_blocks(text).values():
            entries.append(keyword_entry(file.stem, name, lines, values))
    _INDEX[str(folder)] = (stamp, entries)
    return entries


PAGE_NOTE = re.compile(r"Page:\s*(.+?)\.\s+Elements:")
TESTS_NOTE = re.compile(r"Tests:\s*(.+)$", re.M)


def load_app(root):
    """
    [keyword entry] of a Robot application the publish engine writes (Apps/<app>/): its page resources
    (Pages/Resources/*.resource, an older project's Pages/*.resource), each element its Web layer names
    (<Page>.<key>) looked up in the locator files (Pages/locators/, else Pages/), the page and tests from the
    file's header. Cached while the files are unchanged.
    """

    import script_index
    root = Path(root)
    files = sorted((root / "Pages" / "Resources").glob("*.resource")) + sorted((root / "Pages").glob("*.resource"))
    located = sorted((root / "Pages").glob("*.locators.json")) + sorted((root / "Pages" / "locators").glob("*.locators.json"))
    stamp = tuple((str(f), f.stat().st_mtime) for f in files + located)
    cached = _INDEX.get(str(root))
    if cached and cached[0] == stamp:
        return cached[1]
    elements = {}
    for file in located:                    # the newer layout read last: it wins
        try:
            entries = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        page_class = file.name[:-len(".locators.json")]
        for key_, entry in entries.items() if isinstance(entries, dict) else ():
            if isinstance(entry, dict) and entry.get("primary"):
                elements[f"{page_class}.{key_}"] = script_index.locator_selector(entry)
    index = []
    for file in files:
        text = file.read_text(encoding="utf-8")
        head = text.split("*** Keywords ***", 1)[0]
        page = PAGE_NOTE.search(head)
        tests = TESTS_NOTE.search(head)
        tests = [t.strip() for t in tests.group(1).split(",") if t.strip() and t.strip() != "-"] if tests else []
        values = variable_values(text)
        for name, lines in keyword_blocks(text).values():
            index.append(keyword_entry(page.group(1) if page else file.stem, name, lines, values, elements, tests))
    _INDEX[str(root)] = (stamp, index)
    return index


# ============================================================
# Elements
# ============================================================

def element_selectors(scan, element_key):
    """The recorded selectors of one element of a scan ([] when not found). A published stable-part locator fits an
    exact one through locator_pattern (dated_values.exact_forms_of), so the selectors are kept as recorded."""

    path = str(scan)
    if path not in _SCANS:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _SCANS[path] = {
            entry.get("key"): list(dict.fromkeys(
                s["selector"] for s in (entry.get("element") or {}).get("selectors") or []
                if isinstance(s, dict) and s.get("selector")))
            for entry in data.get("elements") or [] if entry.get("key")
        }
    return _SCANS[path].get(element_key) or []


def published_for(selectors, index, action_type=None, data=False):
    """
    The published keywords acting on an element with these selectors (of
    that action type); data: the step passes a value, so a template
    locator counts too.
    """

    found = []
    for entry in index:
        if action_type and entry["action_type"] != action_type:
            continue
        patterns = entry["locators"] + (entry.get("templates") or [] if data else [])
        if any(pattern.match(selector) for pattern in patterns for selector in selectors):
            found.append(entry)
    return found


def is_published(scan, element_key, index):
    """Whether a published keyword acts on this element."""

    return bool(index) and bool(published_for(element_selectors(scan, element_key), index))


# ============================================================
# Plan steps: the published keywords offered for each step
# ============================================================

KEYWORDS_FILE = "framework_keywords.json"   # <out>/: what Plan steps and its check are shown
MAX_OFFERED = 5                              # published keywords offered for one step (Qwen's prompt stays short)


def offered_keywords(route_pages, page_types, actions, index, per_step=MAX_OFFERED, texts=None, data=()):
    """
    {step: [{"name", "action_type", "page", "arguments"}]} - the published
    keywords of each step's action type on the step's page (the page
    type's resource, else the crawl page's own), those sharing the most
    words with the step first, at most per_step. route_pages: {step:
    crawl page label}; page_types: {label: page type name}; actions:
    {step: action type}; texts: {step: its description}; data: the steps
    passing a test value - only they are offered keywords taking arguments.
    """

    offered = {}
    for step, label in (route_pages or {}).items():
        names = {label, (page_types or {}).get(label)} - {None}
        fits = [entry for entry in index if entry["page"] in names and entry["action_type"] == actions.get(step)
                and (not entry["arguments"] or step in data)]
        words = set(tokenize_text((texts or {}).get(step)))
        # Not a numbered near-duplicate, nor a name saying nothing of the step (when its words are known).
        fits = [entry for entry in fits if not NUMBERED.search(entry["name"])
                and (not words or words & set(tokenize_text(entry["name"])[1:]))]
        fits.sort(key=lambda entry: -len(words & set(tokenize_text(entry["name"]))))
        if fits:
            offered[str(step)] = [{key: entry[key] for key in ("name", "action_type", "page", "arguments")}
                                  for entry in fits[:per_step]]
    return offered


def write_offered(out, test_case_file, index=None):
    """
    Writes <out>/framework_keywords.json for a build: the published
    keywords offered for each step, from the route's pages
    (route_pages.json, page_types.json in out) and the steps' action
    types (the test case Plan steps reads). Returns its path.
    """

    out = Path(out)

    def read(name):
        try:
            return json.loads((out / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    steps = read_steps(test_case_file)
    actions = {str(step.get("step")): classify_action(step.get("action"), step.get("description") or "")
               for step in steps}
    texts = {str(step.get("step")): step.get("description") or "" for step in steps}
    # A step passing a value: a marked one (||value||), a quoted one it types or picks, or its data field.
    data = {str(step.get("step")) for step in steps
            if DATA_MARK.search(step.get("description") or "") or step.get("data")
            or (actions.get(str(step.get("step"))) in VALUE_ACTIONS and '"' in (step.get("description") or ""))}
    offered = offered_keywords(read("route_pages.json"), read("page_types.json"), actions,
                               load_index() if index is None else index, texts=texts, data=data)
    path = out / KEYWORDS_FILE
    path.write_text(json.dumps(offered, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def read_steps(test_case_file):
    try:
        return json.loads(Path(test_case_file).read_text(encoding="utf-8")).get("steps") or []
    except (OSError, ValueError):
        return []


def offered_for(offered, steps, limit=MAX_OFFERED):
    """The published keywords offered for some steps, each once, at most limit."""

    found = {}
    for step in steps:
        for entry in (offered or {}).get(str(step)) or []:
            found.setdefault(entry["name"], entry)
    return list(found.values())[:limit]


# ============================================================
# Plan steps: reuse the published names
# ============================================================

def reuse_names(plan, bindings, index, labels=None, texts=None):
    """
    Renames, in a capability plan, the keyword of each step bound to an
    element a published keyword of the same action type acts on, to that
    keyword's name - its definition too. Left as the model named it when
    other steps share the keyword but not the element, when the name is
    already another keyword's in the plan, or when several published
    keywords fit. labels: {plan step: the test's own step label} - the plan
    numbers the steps with the added checks in, the route's ties by label.
    texts: {plan step: its description}. A published name is taken only
    when it shares a word (besides its verb) with the step or the model's
    name, and is not a numbered near-duplicate ("Close Popup 2"): a name
    that says nothing of the step is not spread to it.
    Returns [{"step", "from", "to", "page"}] of the renames.
    """

    if not index:
        return []
    bound = {str(b["step"]): b for b in bindings or [] if b.get("key")}
    by_name = {}
    for item in plan.get("test_mapping") or []:
        by_name.setdefault(item["capability"], []).append(item)
    renames = {}
    for name, items in by_name.items():
        targets = set()
        for item in items:
            step = str(item.get("source_step", ""))
            binding = bound.get(str((labels or {}).get(step, step)))
            fits = published_for(element_selectors(binding["scan"], binding["key"]), index,
                                 item["action_type"], data=bool(item.get("arguments"))) if binding else []
            names = {entry["name"] for entry in fits}
            targets.add(next(iter(names)) if len(names) == 1 else None)
        target = next(iter(targets)) if len(targets) == 1 else None
        said = set(tokenize_text(name)[1:]) | {word for item in items
                                               for word in tokenize_text((texts or {}).get(str(item.get("source_step"))))}
        if target and (NUMBERED.search(target) or not set(tokenize_text(target)[1:]) & said):
            target = None
        if target and target != name and target not in by_name:
            renames[name] = target
    if not renames:
        return []
    done = []
    for item in plan["test_mapping"]:
        if item["capability"] in renames:
            done.append({"step": item["source_step"], "from": item["capability"], "to": renames[item["capability"]]})
            item["capability"] = renames[item["capability"]]
    for page in plan.get("pages") or []:
        for component in page.get("components") or []:
            for capability in component.get("capabilities") or []:
                if capability.get("name") in renames:
                    capability["name"] = renames[capability["name"]]
    return done


# ============================================================
# Main
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="The keywords published in the framework")
    parser.add_argument("--pages", type=Path, help="the published pages folder (default: agent/framework.json's)")
    args = parser.parse_args(argv)

    index = load_index(args.pages)
    for entry in index:
        print(f"{entry['page']}: {entry['name']} ({entry['action_type']}) args={entry['arguments']} "
              f"locators={len(entry['locators'])} tests={entry['tests']}")
    print(f"{len(index)} keywords, {sum(1 for e in index if e['locators'])} with locators")


if __name__ == "__main__":
    main()
