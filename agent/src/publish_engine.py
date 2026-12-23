"""
Publish engine: the generated tests (their test models, test_model.py) published into a framework's application,
Apps/<app>/, as Page Object Model code in the framework's language - in three levels:

    1. page methods    one action on one page: a page keyword of the model
    2. flows           several methods of ONE page called in order (a task of the model: fill a form, sign in);
                       a flow never calls another page's methods: a task of the model that does is called
                       method by method from its test step, each on its page
    3. tests           the test case's steps calling flows and page methods, with their data

Nothing is written in another language first: each framework's files are written from the model and its framework's
map (framework_maps/<framework>.json) - Robot by its writer (RobotWriter, plugin_robot.py), and every script
framework by one writer (ScriptWriter, plugin_script.py) that takes all it writes from the map's "actions",
"language", "files" and "runtime" (script_language.py): Playwright TypeScript, JavaScript and Python differ by their
maps only.

    robot           Apps/<app>/<Name>.resource                       the application (imports its pages)
                    Apps/<app>/Pages/Resources/<Page>.resource       methods and flows (the framework's Web layer)
                    Apps/<app>/Tests/generated/<test>.robot          the tests
    playwright-ts   Apps/<app>/playwright-ts/pages/methods/<Page>.ts the page classes: methods and flows
                    Apps/<app>/playwright-ts/tests/<test>.spec.ts    the tests
                    Apps/<app>/playwright-ts/support/, config        the runtime (script_support/ts/)
    playwright-js   Apps/<app>/playwright-js/pages/methods/<Page>.js, tests/<test>.spec.js, support/ (script_support/js/)
    playwright-py   Apps/<app>/playwright-py/pages/<page>.py, tests/test_<test>.py, support.py, web_common.py
                    ("playwright", the older name, is this framework)
    all             Apps/<app>/Pages/locators/<Page>.locators.json   the elements, one file per page, shared
                    Apps/<app>/Data/<test>.xlsx, app.json            data and settings (framework_publisher's)

Merging the tests (the library): one locator name per selector on a page (a name another selector has gets a
word of what differs: its selector's, its kind - SAVE_FOOTER); one method per action body on a page (the same body
under another name is that method; a name another body has gets a word of what differs: the element, the field,
the action - "Enter Email Billing"); one flow per name: two tests' flows of one name whose calls differ become one
flow - the calls only one of them makes run when a switch argument says so (with_<method>) - while the flow takes
at most MAX_FLOW_ARGS arguments; past that the second is a flow of its own, named with a word of the methods only
it calls ("Sign In Remember Me"). A number tells two names apart only when no word does (clash_words.py); the
build says so. The tests merge in name order, and the names a page's locators and methods were published
under are kept in .generated-names.json (by selector, by body): the next build gives them the same names and a new
test never takes one of them, so names do not depend on the order tests are added in. A step's own
pre-actions (controls that reveal its element) are a method of its page, "Reveal For <keyword>", called first.

A script file edited by hand since it was published is merged per method (method_merge.py, the one piece the API
test generator shares; where a method starts and ends is each framework map's "method" block): a method the person
changed is kept as written, every other method is written again, a method the person added is kept, a kept method
the build no longer generates stays and is flagged, and lines outside the methods the person changed are kept (flagged
when the build changed the same lines). .generated.json records each file's digest as this engine last wrote it (a
merged file's too: a file still that text is not edited since), and beside it a digest of each method and of each
stretch between methods as the generation made them ("//methods": a method that differs from it is a person's, also
in a file a merge wrote). The build report lists, per file, the methods kept and updated. A merge never writes a file
that is not whole (script_check: its methods read, an import line when the generated file has one): the build's file
is written whole instead and the person's copied to .agent/removed, said; an emptied file is written whole again. A
file whose methods are not recorded (older record) or not read that way is kept whole as before; with discard_edits
everything is written again and the person's file is copied to .agent/removed first. A file this engine never wrote
is never touched.

One test's publish (test: a build's test) writes that test's own files only (NEW-279): its script in each framework,
its data file, and in the page and locator files it uses only the methods, flows and locators it calls - every other
method and every other test's script stays byte for byte as it is (method_merge.merge_only; own_members). The other
tests' models are still read, so names stay as published and a body another test calls keeps its name (a different
body for this test is a new method with a word name, clash_words). What only the test's earlier build used - a
method, a locator, a page - is withdrawn, and a page file's "Tests:" note brought up to date (NEW-287: earlier_only,
withdrawn_entries). A full publish (no test) writes everything.
A flow's arguments and the other tests' calls of a changed method or flow: publish_callers.py.

Project essentials, each from its framework's map: the test case's tags and priority as the test's tags ("tags":
Playwright tags, pytest marks, Robot's Test Tags); hooks of every test ("hooks": its preconditions noted before it,
the page it ended on captured after it); a fixture per page object ("fixtures": support/fixtures.ts, conftest.py);
a CI pipeline file ("ci": GitHub Actions or Azure DevOps) when the framework's config.json CI_PIPELINE names one
(off by default). Retries, workers and the browsers' projects are the runtime's, from config.json.

Data-driven tests: a test case with several data sets (its "data_sets": [{"name": .., <field>: value}]), or a
kept data file with several rows, is one data-driven test - a test per row of its data file, named by the row
(its "Data Set" column, else "Row <n>"), each reading its own row: Robot by a test template, a script framework by
its map's "data_sets" (a loop over the rows, pytest's parametrize). One row is one test, as before.

A test's data file stays the testers' (unless reset_data): its values are never overwritten, and its columns stay
the same from build to build. A data field a later build names differently (the model named its argument
otherwise: PASSCODE, then ONE_TIME_PASSCODE) keeps the file's column that held its value - the value this engine
wrote there (.generated-data.json), else the value the file shows - so a column is added only for a data field
that is new. A column the test no longer reads goes when nothing is lost: its values are those of a column the
test reads, or the ones this engine wrote and nobody changed; else it is kept and the build says so.

Usage:
    from publish_engine import publish
    written, warnings = publish("shop", generated=..., apps=..., targets=["playwright-ts"])
"""

import difflib
import json
import os
import re
import types
from pathlib import Path

import action_map
import clash_words
import environment_values
import handed_on
import method_merge
from script_check import NotWhole  # noqa: F401  (a build path catches it)
from publish_paths import inside, step_comment
from safe_files import write_text
import plugin_robot
import plugin_script
import script_language
import test_model as m
# The engine's parts, by what they do; their names are the engine's own too (callers and tests use publish_engine.X).
from publish_record import (  # noqa: F401
    MANIFEST, OLDER_SCRIPTS_MANIFEST, PUBLISH_LOCK_S, read_manifest, write_manifest, record_edit, publish_lock,
    text_or_none, edited_methods, edits_in, held_tests, listed_files, withdrawn_files, adopt_older_manifest,
    load_names_record, save_names_record, same_text,
)
from publish_callers import CALLERS, flow_signature, changed_members, update_calls, update_callers  # noqa: F401
from publish_scope import (  # noqa: F401
    own_members, present_classes, own_locators, own_files, locator_users, withdrawn_entries, earlier_only,
    unwritten_locator_files)
from publish_writes import write_files  # noqa: F401

# In a test's generated folder: the model its files were last published from (read_models).
PUBLISHED_MODEL = handed_on.PUBLISHED_MODEL
# per page: the name each locator (by selector) and method (by body) has; under TEST_FILES the test files' names
from script_publisher import NAMES_RECORD, TEST_FILES  # noqa: E402,F401
from publish_data import (  # noqa: E402,F401  (the engine's own names: callers and tests use publish_engine.X)
    DATA_RECORD, DATA_SET_COLUMN, FIXED_COLUMNS, digest, tag_names,
    framework_setting, ci_choices, test_names, _field_key, model_data_sets,
    file_data_sets, data_format, data_row, set_row, write_json_data,
    write_workbook_sets, load_data_record, read_data_table, name_words, stable_columns, data_fields,
    moved_column_line,
    leftover_columns, SECRET_DIGEST, secret_column, recorded_values, same_value,
    update_data_file, write_first_row, test_columns, secret_columns, withheld, withheld_lines, secret_rows,
    unmatched_secret_lines, hide_secret_text,
    secret_data_file, SECRET_DATA_SUFFIX,
)
MARKER = "Generated by agent/src/publish_engine.py"
SCRIPT_MARKER = "Generated by VALIQE - do not edit by hand."      # a script file names no generator file


def writer_of(target):
    """The writer of a framework's files its map names ("publish_writer": RobotWriter); a map with a "language"
    block is written by ScriptWriter."""

    return action_map.load(script_language.canonical(target)).get("publish_writer") or "ScriptWriter"


def _writer_targets():
    """The frameworks whose maps name a writer of their own ("publish_writer")."""

    found = []
    for path in sorted(action_map.MAPS_DIR.glob("*.json")):
        try:
            amap = action_map.load(str(path))
        except ValueError:
            continue
        if amap.get("publish_writer"):
            found.append(amap.get("framework") or path.stem)
    return tuple(found)


# The frameworks a map names a writer for (Robot), and every script framework whose map has its language
# (playwright-ts, playwright-js, playwright-py).
TARGETS = _writer_targets() + script_language.script_targets()
MAX_FLOW_ARGS = 5
REVEAL = "Reveal For {}"
RENAMED_METHODS = "renamed_methods"     # the names record's {published method name: the word name it gave way to}
APP_URL = "APP_URL"
# A script page class's header and a flow's doc (script_index.py reads the published methods back by them).
PAGE_NOTE = "Page: {page}. Elements: {page_class}.locators.json in the app's Pages folder."
TESTS_NOTE = "Tests: {tests}"
FLOW_DOC = "{name}: a flow - {calls}."


# ============================================================
# The models
# ============================================================

def model_of(folder, suite):
    """
    A generated test's model (<folder>/<suite>.parts.json). A test built before the model (its keywords have no
    ops) has its model made again from the build's own files - the model builder's, as a build makes it - never from
    its old Robot lines. None when neither is there.
    """

    parts_file = Path(folder) / f"{suite}.parts.json"
    if not parts_file.exists():
        return None
    model = json.loads(parts_file.read_text(encoding="utf-8"))
    if all("ops" in keyword for keyword in model.get("keywords") or []):
        return model
    inputs = [Path(folder) / n for n in ("capability_plan.json", "step_plan.json", "merged_elements.json")]
    cases = [Path(folder) / n for n in ("test_case.data.json", "test_case.expanded.json", "test_case.partial.json")]
    if not all(p.exists() for p in inputs):
        return None
    import model_builder
    case = next((json.loads(p.read_text(encoding="utf-8")) for p in cases if p.exists()), {})
    names = Path(folder) / "group_names.json"
    data, _, model = model_builder.build_model(
        case, *[json.loads(p.read_text(encoding="utf-8")) for p in inputs],
        json.loads(names.read_text(encoding="utf-8")) if names.exists() else {})
    return {**model, "data": data}


# ============================================================
# The library: every test's pages, methods and flows merged
# ============================================================

def body_key(params, ops):
    """What a method does, whatever its parameters are named: its ops with each parameter as its position."""

    position = {name: f"${index}" for index, name in enumerate(params)}

    def same(value):
        if isinstance(value, dict):
            if "var" in value and set(value) <= {"var", "quote"} and value["var"] in position:
                return {**value, "var": position[value["var"]]}
            return {k: same(v) for k, v in value.items()}
        if isinstance(value, list):
            return [same(v) for v in value]
        return value

    return json.dumps([len(params), same(ops)], sort_keys=True)


def snake(text):
    return "_".join(w.lower() for w in "".join(c if c.isalnum() else " " for c in str(text)).split())


def page_key(name):
    """The key of a page's class: names that make one page class are one page (Library.canonical)."""

    import framework_publisher as fp
    name = name or "Application"
    return fp.pascal(name).lower() or name.lower()


def renamed_key(key, renames):
    """A method's body key (body_key) with its locators renamed ({old name: new name})."""

    try:
        count, ops = json.loads(key)
    except (TypeError, ValueError):
        return key
    return json.dumps([count, m.renamed(ops, renames)], sort_keys=True) if renames else key


class Page:
    def __init__(self, name, record=None, kept=(), words=None, bodies=None):
        self.name = name
        # The names this page's locators and methods were published under last (NAMES_RECORD, BUG-08): a selector,
        # a method's body keeps its name, and a name stays reserved for its own - whatever order the tests come in.
        record = record or {}
        # A selector's word name where a name given to it holds a counter (word_names, NEW-291), and the published
        # names that gave way to a word name: those of earlier publishes (record) and this one's.
        self.words = dict(words or {})
        self.earlier_renamed = dict(record.get("renamed") or {})
        self.renamed = {}
        # The same for a method's body (method_words, NEW-295): its word name, the method names that gave way to one.
        self.bodies = dict(bodies or {})
        self.earlier_renamed_methods = dict(record.get(RENAMED_METHODS) or {})
        self.renamed_methods = {}
        self.given = {}             # body key -> the names the record and the tests give it (method_words)
        self.known_locators = dict(record.get("locators") or {})        # selector -> name
        self.known_methods = dict(record.get("methods") or {})          # body key -> name
        self.reserved_locators = {n: s for s, n in self.known_locators.items()}
        self.reserved_methods = {n: k for k, n in self.known_methods.items()}
        # The flows as published last ({name: {"params", "flags", "tests"}}) and the tests whose files are kept as
        # edited by hand (kept): such a file calls its flows as they were then (BUG-109).
        self.known_flows = dict(record.get("flows") or {})
        self.kept = set(kept)
        self.separated = []         # (flow, test): a test kept out of a flow a kept file calls
        self.locators = {}          # name -> {"selector", "fallbacks", "kind"}
        self.by_selector = {}
        self.methods = {}           # name -> {"params", "ops", "notes", "tests"}
        self.flows = {}             # name -> {"params", "flags", "calls", "variants": {test: [flags on]}, "tests"}
        self.tests = set()
        self.numbered = []          # (kind, name): a clash no word told apart, so a number did (clash_words)

    # ---------------------------------------------------- level 0: the elements
    def add_locator(self, locator):
        selector = locator["selector"]
        if selector in self.by_selector:
            return self.by_selector[selector]
        clash = self.locators.get(locator["name"]) or {}
        hints = [w for w in clash_words.selector_words(selector) if w not in clash_words.selector_words(
            clash.get("selector"))]
        hints = [[w] for w in hints] + ([[locator["kind"]]] if locator.get("kind") and
                                        locator.get("kind") != clash.get("kind") else [])
        for fallback in locator.get("fallbacks") or []:
            hints += [[w] for w in clash_words.selector_words(fallback)]
        known = self.known_locators.get(selector)
        # A name holding a counter gives way to the element's word name, whichever test names it first (NEW-291).
        word = self.words.get(selector)
        own = word if word and clash_words.counted(locator["name"], word) else locator["name"]
        if known and known not in self.locators and not clash_words.counted(known, own):
            name, numbered = known, False
        else:
            name, numbered = clash_words.distinct(
                own, lambda n: n in self.locators or self.reserved_locators.get(n, selector) != selector,
                hints, style="upper")
        if known and name != known and clash_words.counted(known, name):
            # The published name gives way: the methods published with it keep their names (their bodies' keys
            # are read with the new name), and the rename is recorded, so it is never undone.
            self.renamed[known] = name
            self.known_methods = {renamed_key(k, {known: name}): n for k, n in self.known_methods.items()}
            self.reserved_methods = {n: k for k, n in self.known_methods.items()}
        if numbered:
            self.numbered.append(("locator", name))
        self.locators[name] = {"selector": selector, "fallbacks": list(locator.get("fallbacks") or []),
                               "kind": locator.get("kind")}
        self.by_selector[selector] = name
        return name

    # ---------------------------------------------------- level 1: methods
    def add_method(self, name, params, ops, notes, test):
        key = body_key(params, ops)
        self.given.setdefault(key, []).append(self.earlier_renamed_methods.get(name, name))
        for existing, method in self.methods.items():
            if body_key(method["params"], method["ops"]) == key:
                method["tests"].add(test)
                return existing                         # the same action under another name: that method
        # A name holding a counter gives way to the body's word name, whichever test names it first (NEW-295).
        word = self.bodies.get(key)
        name = word if word and clash_words.counted(name, word) else name
        clash = self.methods.get(name)
        selectors = {n: loc["selector"] for n, loc in self.locators.items()}
        if clash is not None:
            hints = clash_words.hint_phrases(ops, params, clash["ops"], clash["params"], selectors)
        else:                   # a flow's name: what the method acts on tells it apart
            hints = clash_words.hint_phrases(ops, params, (), (), selectors)
        known = self.known_methods.get(key)
        base = re.sub(r" \d+$", "", name)              # "Read Order 2": a name the model told apart by a number
        # A name a clash once made ("Read Signing Code Mono") gives way to the step's own name when no published
        # body holds that (NEW-126) - not for a test whose file is kept as edited by hand: it calls the old name.
        # The rename takes the one path a counter's does below (NEW-300): recorded, written through the callers.
        clash_gone = (known and known != name and known.startswith(base + " ") and name not in self.methods
                      and name not in self.flows and self.reserved_methods.get(name, key) == key
                      and test not in self.kept)
        if clash_gone:
            final, numbered = name, name != base
        elif (known and known not in self.methods and known not in self.flows
              and not clash_words.counted(known, name)):     # an older build's counter is not handed on (NEW-245)
            final, numbered = known, False
        else:
            final, numbered = clash_words.distinct(
                name, lambda n: n in self.methods or n in self.flows or self.reserved_methods.get(n, key) != key,
                hints)
        if known and final != known and (clash_gone or clash_words.counted(known, final)):
            # The published name gives way: recorded, so it is never undone, and its callers are written with the
            # new name (publish_callers.update_callers).
            self.renamed_methods[known] = final
        if numbered:
            self.numbered.append(("method", final))
        self.methods[final] = {"params": list(params), "ops": ops, "notes": list(notes or []), "tests": {test}}
        return final

    def former_methods(self):
        """{a published method or flow name that gave way to a word name in this build (NEW-295, NEW-302): its new
        name}."""

        return {old: new for old, new in self.renamed_methods.items()
                if (new in self.methods or new in self.flows) and old not in self.methods and old not in self.flows}

    # ---------------------------------------------------- level 2: flows
    def add_flow(self, name, params, calls, test):
        """The flow's final name for this test: a name holding a counter gives way to the word name the tests give its
        calls (method_words), and a published one's rename is recorded as a method's is (NEW-302)."""

        bodies = {n: body_key(method["params"], method["ops"]) for n, method in self.methods.items()}
        key = json.dumps(["flow", list(params), [[bodies.get(c["method"], c["method"]), c["args"]] for c in calls]])
        given = self.earlier_renamed_methods.get(name, name)        # a rename recorded is never undone
        self.given.setdefault(key, []).append(given)
        word = self.bodies.get(key)
        final = self.place_flow(word if word and clash_words.counted(given, word) else given, params, calls, test)
        if given in self.known_flows and final != given and clash_words.counted(given, final):
            self.renamed_methods[given] = final
        return final

    def place_flow(self, name, params, calls, test):
        """The flow's final name (see the module's docstring: merged, else told apart by a word)."""

        clash = self.flows.get(name) or {}
        hints = clash_words.call_hints(calls, clash.get("calls") or [], params, clash.get("params") or [])
        names = [name] + clash_words.candidates(name, hints, "title")
        # No hint word left: a clash word, never a counter (NEW-237: "<name> Copy", "<name> Copy Another" ...).
        spare = clash_words.spare_names(name)
        number = 1
        while True:
            if number <= len(names):
                final = names[number - 1]
            else:
                final = spare[number - len(names) - 1] if number - len(names) <= len(spare) else clash_words.distinct(
                    name, lambda n: n in self.flows or n in self.methods or not self.fits(n, test, params, [], True))[0]
                if final not in self.flows and final not in self.methods and self.fits(final, test, params, [], True):
                    self.numbered.append(("flow", final))
            flow = self.flows.get(final)
            if flow is None and final not in self.methods and self.fits(final, test, params, [], True):
                self.flows[final] = {"params": list(params), "flags": [], "tests": {test},
                                     "calls": [dict(call, when=None) for call in calls],
                                     "variants": {test: {"params": list(params), "flags": []}}}
                return final
            if flow is not None:
                numbered = []
                merged = merge_flow(flow, params, calls, test, numbered)
                if merged is not None and self.fits(final, test, merged["params"], merged["flags"]):
                    self.flows[final] = merged
                    self.numbered += [entry for entry in numbered if entry not in self.numbered]
                    return final
            number += 1

    def fits(self, flow, test, params, flags, new=False):
        """
        Whether the flow may take these arguments: a flow a test file kept as edited by hand calls (known_flows,
        kept) keeps the arguments it was published with, which that file passes - a test other than the kept ones
        that would add one, or that was not in it (new: it would make the flow), has a flow of its own (BUG-109).
        """

        known = self.known_flows.get(flow) or {}
        tests = set(known.get("tests") or [])
        if not tests & self.kept or test in self.kept:
            return True
        fits = set(params) <= set(known.get("params") or []) and set(flags) <= set(known.get("flags") or []) \
            and (test in tests or not new)
        if not fits and (flow, test) not in self.separated:
            self.separated.append((flow, test))
        return fits

    def changed_flows(self):
        """[(flow, kept tests, (params, flags) then, now or None)]: a flow a kept file calls whose arguments changed."""

        out, renamed = [], self.former_methods()
        for name, known in sorted(self.known_flows.items()):
            kept = sorted(set(known.get("tests") or []) & self.kept)
            then = (list(known.get("params") or []), list(known.get("flags") or []))
            name = renamed.get(name, name)      # a renamed flow (NEW-302): its callers are said by the rename's lines
            now = (list(self.flows[name]["params"]), list(self.flows[name]["flags"])) if name in self.flows else None
            if kept and now != then:
                out.append((name, kept, then, now))
        return out


def call_key(call):
    return json.dumps([call["method"], call["args"]])


def merge_flow(flow, params, calls, test, numbered=None):
    """
    The flow with this test's calls merged in (calls only one side makes run under a switch), or None when the
    merged flow would take more than MAX_FLOW_ARGS arguments. numbered: a list a switch only a number told apart
    is added to (("switch", name)) when the merge is kept.
    """

    old, new = [call_key(c) for c in flow["calls"]], [call_key(c) for c in calls]
    if old == new and all(not c.get("when") for c in flow["calls"]):
        merged = json.loads(json.dumps({k: v for k, v in flow.items() if k != "tests"}))
        merged["tests"] = set(flow["tests"]) | {test}
        merged["params"] = flow["params"] + [p for p in params if p not in flow["params"]]
        merged["variants"][test] = {"params": list(params), "flags": list(flow["flags"])}
        return merged
    result, flags = [], list(flow["flags"])
    on = []                                             # this test's switches
    by_number = []                                      # switches only a number told apart
    taken = set(flow["params"]) | set(params) | set(flags)

    def switch(call):
        hints = [clash_words.words(str(arg).replace("_", " ")) for arg in call.get("args") or []]
        name, numbered_name = clash_words.distinct(f"with_{snake(call['method'])}", taken, hints, style="snake")
        if numbered_name:
            by_number.append(("switch", name))
        taken.add(name)
        flags.append(name)
        return name

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag == "equal":
            for call in flow["calls"][i1:i2]:
                result.append(dict(call))
                if call.get("when"):
                    on.append(call["when"])
            continue
        for call in flow["calls"][i1:i2]:               # only the earlier tests' calls: switched, on for them
            when = call.get("when") or switch(call)
            if not call.get("when"):
                for variant in flow["variants"].values():
                    variant["flags"].append(when)
            result.append(dict(call, when=when))
        for call in calls[j1:j2]:                       # only this test's: switched, on for it
            when = switch(call)
            on.append(when)
            result.append(dict(call, when=when))
    merged_params = flow["params"] + [p for p in params if p not in flow["params"]]
    if len(merged_params) + len(flags) > MAX_FLOW_ARGS:
        return None
    variants = json.loads(json.dumps(flow["variants"]))
    variants[test] = {"params": list(params), "flags": sorted(set(on), key=flags.index)}
    if numbered is not None:
        numbered += [entry for entry in by_number if entry not in numbered]
    return {"params": merged_params, "flags": flags, "calls": result, "variants": variants,
            "tests": set(flow["tests"]) | {test}}


class Library:
    """Every test's models merged into pages (locators, methods, flows) and tests (see the module's docstring)."""

    def __init__(self, record=None, kept=(), words=None, bodies=None):
        self.record = record or {}  # NAMES_RECORD: {page: {"locators": {selector: name}, "methods": {body: name}}}
        self.kept = set(kept)       # the tests whose files are kept as edited by hand (Page.fits)
        self.words = words or {}    # word_names: {page's class key: {selector: its word name}}
        self.bodies = bodies or {}  # method_words: {page's class key: {body key: its word name}}
        self.pages = {}
        self.tests = []             # {"name", "model", "steps": [{"step", "comments", "calls": [...]}], "data"}
        self.warnings = []
        self.spellings = {}         # a page's class key -> the page name first seen

    def canonical(self, name):
        """
        The page's name in the library: names that make one page class ("Order Summary", "Order summary",
        "account-summary": one class, one file - on a file system that ignores capitals too) are one page, the
        first name seen; the build says so (BUG-53).
        """

        name = name or "Application"
        first = self.spellings.setdefault(page_key(name), name)
        if first != name:
            note = f"pages '{first}' and '{name}' make one page class: published as one page, '{first}'"
            if note not in self.warnings:
                self.warnings.append(note)
        return first

    def page(self, name):
        name = self.canonical(name)
        if name not in self.pages:
            self.pages[name] = Page(name, self.record.get(name), self.kept, self.words.get(page_key(name)),
                                    self.bodies.get(page_key(name)))
        return self.pages[name]

    def names_record(self):
        """The names this library publishes, per page (NAMES_RECORD): the next build keeps them."""

        return {name: {"locators": {loc["selector"]: n for n, loc in page.locators.items()},
                       "methods": {body_key(meth["params"], meth["ops"]): n for n, meth in page.methods.items()},
                       "flows": {n: {"params": f["params"], "flags": f["flags"], "tests": sorted(f["tests"]),
                                     "signature": list(f.get("order") or f["params"] + f["flags"])}
                                 for n, f in page.flows.items()},
                       **({"renamed": {**page.earlier_renamed, **page.renamed}}
                          if page.earlier_renamed or page.renamed else {}),
                       **({RENAMED_METHODS: {**page.earlier_renamed_methods, **page.renamed_methods}}
                          if page.earlier_renamed_methods or page.renamed_methods else {})}
                for name, page in sorted(self.pages.items())}

    def add_test(self, test, model):
        renames = {}                                    # page -> {locator name in the test: on the page}
        for locator in model.get("locators") or []:
            for page in locator.get("pages") or ["Application"]:
                page = self.canonical(page)
                final = self.page(page).add_locator(locator)
                renames.setdefault(page, {})[locator["name"]] = final

        def ops_on(page, ops):
            return m.renamed(ops, renames.get(page, {}))

        names = {}                                      # (page, keyword name in the test) -> its name on the page
        keywords = model.get("keywords") or []
        for keyword in keywords:
            if any(op["op"] == "call" for op in keyword.get("ops") or []):
                continue
            page = self.canonical(keyword.get("page"))
            names[(page, keyword["name"])] = self.page(page).add_method(
                keyword["name"], keyword.get("params") or [], ops_on(page, keyword.get("ops") or []),
                keyword.get("notes"), test)
            self.page(page).tests.add(test)
        spread = {}         # (page, flow name) -> [(page, method, args)]: a flow that calls another page's method
        for keyword in keywords:
            if not any(op["op"] == "call" for op in keyword.get("ops") or []):
                continue
            page = self.canonical(keyword.get("page"))
            calls = []
            for op in keyword["ops"]:
                if op["op"] != "call":
                    continue
                called = op["args"][0]["text"]
                method = names.get((page, called))
                on = page
                if method is None:              # another page's method: (page, its name there)
                    on, method = next(((p, n) for (p, k), n in names.items() if k == called and p != page),
                                      (None, None))
                if method is None:
                    self.warnings.append(f"{test}: flow '{keyword['name']}' calls '{called}', a method of no page "
                                         f"of the test: left out - the test does not do it")
                    continue
                calls.append({"page": on, "method": method, "args": [a.get("var") for a in op["args"][1:]]})
            if any(call["page"] != page for call in calls):
                # A flow stays on one page: this one's methods are called from the test step, each on its page,
                # in the flow's order - none left out (BUG-108).
                spread[(page, keyword["name"])] = (keyword.get("params") or [], calls)
                self.warnings.append(f"{test}: flow '{keyword['name']}' calls methods of pages "
                                     f"{', '.join(dict.fromkeys(c['page'] for c in calls))}: the test step calls "
                                     f"them one by one (a flow stays on one page)")
                continue
            calls = [{"method": call["method"], "args": call["args"]} for call in calls]
            names[(page, keyword["name"])] = self.page(page).add_flow(keyword["name"], keyword.get("params") or [],
                                                                      calls, test)
            self.page(page).tests.add(test)

        steps = []
        for step in model.get("steps") or []:
            page = self.canonical(step.get("page"))
            # One comment line per step (RUL-11): a model's further comments (one built before) are notes.
            comments = [op["args"][0]["text"] for op in step.get("ops") or [] if op["op"] == "comment"][:1]
            actions = [op for op in step.get("ops") or [] if op["op"] != "comment"]
            calls = []
            if actions and step.get("keyword"):
                reveal = self.page(page).add_method(REVEAL.format(step["keyword"]), [], ops_on(page, actions), [],
                                                    test)
                calls.append({"page": page, "name": reveal, "args": [], "flow": False})
            if (page, step.get("keyword")) in spread:
                params, flow_calls = spread[(page, step["keyword"])]
                given = dict(zip(params, step.get("args") or []))
                calls += [{"page": call["page"], "name": call["method"], "flow": False, "soft": step.get("soft"),
                           "args": [given.get(a, a) for a in call["args"]], "own": handed_on.label(step)}
                          for call in flow_calls]
                for call in flow_calls:
                    self.page(call["page"]).tests.add(test)
            elif step.get("keyword"):
                name = names.get((page, step["keyword"]), step["keyword"])
                calls.append({"page": page, "name": name, "args": list(step.get("args") or []),
                              "flow": name in self.page(page).flows, "soft": step.get("soft"),
                              "assign": step.get("assign"), "own": handed_on.label(step)})
            steps.append({"step": step["step"], "keyword": step.get("keyword"), "comments": comments, "calls": calls,
                          "check": bool(step.get("check"))})
        self.tests.append({"name": test, "model": model, "steps": steps, "data": model.get("data") or {}})

    def call_args(self, test, call):
        """A test's values for a call: a flow's as the merged flow takes them (switches on for this test's calls)."""

        if not call.get("flow"):
            return [("var", a) for a in call["args"]]
        flow = self.pages[call["page"]].flows[call["name"]]
        variant = flow["variants"].get(test, {"params": [], "flags": []})
        given = dict(zip([p.lower() for p in variant["params"]], call["args"]))
        return [("bool", entry in variant["flags"]) if entry in flow["flags"] else
                ("var", given[entry.lower()]) if entry.lower() in given else ("empty", None)
                for entry in flow.get("order") or flow["params"] + flow["flags"]]

    def call_minimum(self, test, call):
        """How few of call_args a call may pass and do the same: the flow's arguments without a default, and every
        one up to the last that is not its default (empty, off); None: all of them (a method)."""

        if not call.get("flow"):
            return None
        flow = self.pages[call["page"]].flows[call["name"]]
        args = self.call_args(test, call)
        given = [i + 1 for i, (kind, value) in enumerate(args) if kind == "var" or (kind == "bool" and value)]
        return max([flow.get("required", len(args))] + given)


def word_names(models, record=None):
    """
    {page's class key: {selector: its word name}} (NEW-291): where the names the record and the models read give a
    selector differ only by a counter (TRANSFER_MONEY_LINK_5 and TRANSFER_MONEY_LINK), the name without it - the
    element's word name, whichever test names it first, also when other tests' older models carry the counter
    themselves. A name the record renamed reads as its new name, so a rename is never undone. A selector whose
    names all hold the same number, or differ by words, has none: its name is decided as before.
    """

    given, renamed = {}, {}
    for page, entry in (record or {}).items():
        if isinstance(entry, dict):
            renamed.setdefault(page_key(page), {}).update(entry.get("renamed") or {})
            for selector, name in (entry.get("locators") or {}).items():
                given.setdefault(page_key(page), {}).setdefault(selector, []).append(name)
    for _, model in models:
        for locator in model.get("locators") or []:
            for page in locator.get("pages") or ["Application"]:
                name = (renamed.get(page_key(page)) or {}).get(locator["name"], locator["name"])
                given.setdefault(page_key(page), {}).setdefault(locator["selector"], []).append(name)
    out = {}
    for key, selectors in given.items():
        for selector, names in selectors.items():
            word = word_of(names)
            if word:
                out.setdefault(key, {})[selector] = word
    return out


def word_of(names):
    """The word name among the names given to one element or one method's body (word_names, method_words): the one
    without the counter where they differ only by one (TRANSFER_MONEY_LINK_5 and TRANSFER_MONEY_LINK), else None -
    all holding the same number, or differing by words, decide as before."""

    names = list(dict.fromkeys(names))
    word = next((n for n in names if not any(clash_words.counted(n, o) for o in names)), None)
    return word if word and any(clash_words.counted(n, word) for n in names) else None


def method_words(trial):
    """
    {page's class key: {body key: its word name}} (NEW-295): word_names' rule for methods - the names the record and
    every model give one body (a library of them all, trial: Page.given), a name the record renamed read as its new
    name. A method name published with a counter gives way to the body's word name whichever test names it first;
    a flow's name the same, its body the bodies of the methods it calls (Page.add_flow, NEW-302).
    """

    out = {}
    for name, page in trial.pages.items():
        for key, names in page.given.items():
            known = page.known_methods.get(key)
            word = word_of(([page.earlier_renamed_methods.get(known, known)] if known else []) + names)
            if word:
                out.setdefault(page_key(name), {})[key] = word
    return out


def trial_library(models, record, kept=(), words=None):
    """Every model added to a library of the published names (record) as they are: what released and method_words
    read."""

    trial = Library(record, kept, words)
    for test, model in models:
        trial.add_test(test, model)
    return trial


def released(models, record, kept=(), words=None, trial=None):
    """
    The names record without the reservations of bodies no test publishes now (NEW-126): a method's name stays
    reserved for its body only while a test still publishes that body. A body a later build no longer has (a step
    published failing with no element, its element found since) gives its name back, so the step's new body keeps
    the step's name instead of being told apart from its own earlier version. A locator's name the same way
    (NEW-245): a selector no test publishes now (a record value's exact locator, rebuilt as its stable part) gives
    its name back to the element's new selector. A page no test publishes keeps its record (save_names_record keeps
    it too).
    """

    if not record:
        return record
    trial = trial or trial_library(models, record, kept, words)
    out = dict(record)
    for name, page in trial.pages.items():
        entry = record.get(name)
        if isinstance(entry, dict):
            bodies = {body_key(method["params"], method["ops"]) for method in page.methods.values()}
            selectors = {locator["selector"] for locator in page.locators.values()}
            out[name] = {**entry, "methods": {key: n for key, n in (entry.get("methods") or {}).items()
                                              if renamed_key(key, page.renamed) in bodies},
                         "locators": {s: n for s, n in (entry.get("locators") or {}).items() if s in selectors}}
    return out


def build_library(models, record=None, kept=(), built=None):
    """
    Every test's model merged (Library), the tests taken in name order whatever order they are given in; record:
    the names published last (NAMES_RECORD) - a locator and a method keep theirs, so a new test never takes the
    name of one already published (BUG-08). kept: the tests whose files are kept as edited by hand - a flow one
    of them calls keeps its tests, so its arguments stay as that file passes them (BUG-109). built: one test's
    publish (NEW-279) - a flow it does not call is not written, so its arguments are said only for its flows. A
    locator's or a method's name holding a counter gives way to its word name whichever test comes first
    (word_names, method_words: one rule, word_of).
    """

    models = sorted(models, key=lambda item: str(item[0]))
    words = word_names(models, record)
    trial = trial_library(models, record, kept, words)
    library = Library(released(models, record, kept, words, trial), kept, words, method_words(trial))
    for test, model in models:
        library.add_test(test, model)
    for page in library.pages.values():     # a renamed flow, or a switch a renamed method names, keeps its place
        back, renamed = {n: o for o, n in page.former_methods().items()}, page.former_methods().items()
        for name, flow in page.flows.items():
            flow_signature(flow, page.known_flows.get(name) or page.known_flows.get(back.get(name)),
                           {f"with_{snake(old)}": f"with_{snake(new)}" for old, new in renamed})
    for page in library.pages.values():
        for flow, test in page.separated:
            library.warnings.append(f"{test}: flow '{flow}' of page {page.name} is called by a test file kept as "
                                    f"edited by hand: its arguments stay, '{test}' has a flow of its own")
        for flow, tests, then, now in page.changed_flows():
            if built is not None and built not in (page.flows.get(flow) or {}).get("tests", ()):
                continue
            library.warnings.append(
                f"{', '.join(tests)}: kept as edited by hand, calls flow '{flow}' of page {page.name} whose "
                f"arguments changed ({', '.join(then[0] + then[1]) or 'none'} -> "
                f"{', '.join(now[0] + now[1]) if now else 'no such flow'}): update its calls, or build with "
                f"discard edits")
        library.warnings += [f"page {page.name}: {kind} '{name}' is told apart from another by a clash word: no "
                             f"word of what differs (element, field, action) does" for kind, name in page.numbered]
    return library


# ============================================================
# Files of one page and one test, per language
# ============================================================

def flow_ops(flow):
    """A flow as call ops (test_model.py): each method with its values, a switched one under its switch."""

    ops = []
    for call in flow["calls"]:
        op = m.op("call", m.text(call["method"]), *[m.var(a.lower()) for a in call["args"]])
        if call.get("when"):
            op["when"] = call["when"]
        ops.append(op)
    return ops


class RobotWriter:
    """The framework's Robot application: its Web layer keywords on the locator files (framework_maps/robot-web.json)."""

    def __init__(self, app, name, amap=None, files=None):
        self.app, self.name = app, name
        self.amap = amap or action_map.load("robot-web")
        self.files = files or action_map.load("robot")["files"]     # where its files go (its map's "files")
        self.layout = {**action_map.load("robot-web")["layout"], **(self.amap.get("layout") or {})}     # its Web layer's keywords; a key the map leaves out is the default's
        self.resource = name                # the application resource's name, set when it is known

    def page_path(self, page_class):
        return self.files["page"].format(**{"class": page_class})

    def test_path(self, test):
        return self.files["test"].format(test=test)

    def page_file(self, page_class, page, entries):
        from framework_publisher import locator_entry  # noqa: F401  (the entries come from it)
        kinds = {n: loc.get("kind") for n, loc in page.locators.items()}
        context = {"page": page_class, "app": self.app, "resource": self.resource,
                   "entries": {n: (key, params) for n, (key, params) in entries.items()}}
        out = [self.layout["header_settings"],
               f"Documentation    {MARKER} - do not edit by hand.",
               f"...              Page: {page.name}. Elements: ../locators/{page_class}.locators.json. "
               f"Tests: {', '.join(sorted(page.tests)) or '-'}",
               "", f"Resource         {self.layout['resource']}", "", "", self.layout["header_keywords"]]
        unmapped = []
        for name, method in page.methods.items():
            lines, missing = plugin_robot.emit_keyword(method["params"], method["ops"], kinds, self.amap,
                                                       method["notes"], context)
            unmapped += missing
            out += [name] + lines + [""]
        for name, flow in page.flows.items():
            cells = [f"${{{e}}}=${{False}}" if e in flow["flags"] else
                     f"${{{e.lower()}}}=${{EMPTY}}" if index >= flow.get("required", len(flow["params"])) else
                     f"${{{e.lower()}}}" for index, e in enumerate(flow.get("order") or flow["params"] + flow["flags"])]
            lines, _ = plugin_robot.emit_keyword([], flow_ops(flow), kinds, self.amap, (), context)
            head = ["    [Documentation]    A flow: " + ", then ".join(c["method"] for c in flow["calls"]) + "."]
            out += [name] + head + ([f"    [Arguments]    {'    '.join(cells)}"] if cells else []) + lines + [""]
        return "\n".join(out).rstrip() + "\n", unmapped

    def test_file(self, test, library, page_classes, data_columns, login_path, app_resource, data_sets=None):
        from framework_publisher import local_variable, robot_path
        from script_publisher import open_path
        model = test["model"]
        # Data-driven (several data sets): a test per data set, each the test template with its row's number.
        driven = self.amap.get("data_sets") if data_sets and len(data_sets) > 1 else None
        title = model.get("test_name") or test["name"]
        # The template keyword is named by the title's words alone: '${..}' in a keyword's name is an argument, '#'
        # a comment, two spaces a new cell (BUG-103); the title itself is the test's name, escaped.
        keyword_title = " ".join(re.findall(r"\w+", title)) or " ".join(re.findall(r"\w+", test["name"])) or "Test"
        template = script_language.fill(driven["keyword"], {"test": keyword_title}) if driven else None
        setup = (script_language.fill(self.layout["saved_session"], {"app": self.app, "path": robot_path(model["session"])})
                 if model.get("session") else script_language.fill(self.layout["session"], {"app": self.app}))
        out = [self.layout["header_settings"], f"Documentation     {MARKER} - do not edit by hand.",
               f"...               Test case: {model.get('test_case', '')}",
               f"...               Data: Apps/{self.app}/Data/{test['name']}.xlsx "
               f"({', '.join(data_columns.values()) or '-'}).",
               "", f"Resource          ../../{app_resource}", "",
               f"Suite Setup       {self.layout['suite_setup']}", f"Suite Teardown    {self.layout['suite_teardown']}",
               f"Test Setup        {setup}", f"Test Teardown     {self.layout['test_teardown']}"]
        out += [f"Test Template     {template}"] if driven else []
        tags = "".join(f"    {tag}" for tag in tag_names(model.get("tags"), (self.amap.get("tags") or {}).get("names")))
        out += ["", f"Test Tags         generated{tags}", "", "", self.layout["header_test_cases"]]
        if driven:
            out += [f"{plugin_robot.escape(name)}    {index}" for index, name in test_names(title, data_sets)]
            out += ["", "", self.layout["header_keywords"], template, f"    [Arguments]    {driven['argument']}"]
        else:
            out.append(plugin_robot.escape(title))
        if model.get("documentation"):
            out.append(f"    [Documentation]    {plugin_robot.escape(model['documentation'])}")
        out += [f"    {line}" for line in (driven or {}).get("select") or ()]
        # A secret (a password) is read with logging off: Robot logs every assigned value in log.html.
        secrets = secret_columns(data_columns)
        for variable, column in data_columns.items():
            if (variable, column) not in secrets:
                out.append(f"    {local_variable(variable)}=    {self.layout['get_data']}    {column}")
        # The environment's credential or test data for a column wins when the run's environment sets one (the
        # framework map's environment read line; a map without one reads the data file only).
        read = (self.amap.get("environment") or {}).get("read")
        def variable_key(v, c):
            # The variable's own name, unless that is a reserved name (row, file): then the column's, as the run does.
            own = environment_values.key(v) or environment_values.key(c)
            return environment_values.key(c) if "QE_DATA_" + own in environment_values.RESERVED else own
        read_secret = (self.amap.get("environment") or {}).get("read_secret")
        def reserved(c):
            return "QE_DATA_" + environment_values.key(c) in environment_values.RESERVED
        from_env = [script_language.fill(read, {"variable": local_variable(v), "key": environment_values.key(c),
                                                "variable_key": variable_key(v, c)})
                    for v, c in data_columns.items() if read and environment_values.key(c) and not reserved(c)]
        # GAP-61: only the QE_DATA_ names are reserved; a credential named row or file is still read from QE_SECRET_
        # NEW-17: the test case's own value first; a credential of the environment fills a column that is still empty.
        read_credential = (self.amap.get("environment") or {}).get("read_credential")
        from_env += [script_language.fill(read_credential, {"variable": local_variable(v), "bare": local_variable(v)[2:-1],
                                                            "key": environment_values.key(c),
                                                            "variable_key": variable_key(v, c)})
                     for v, c in data_columns.items()
                     if read_credential and environment_values.key(c) and not reserved(c)]
        from_env += [script_language.fill(read_secret, {"variable": local_variable(v), "bare": local_variable(v)[2:-1],
                                                        "key": environment_values.key(c)})
                     for v, c in secrets if read_secret and environment_values.key(c) and reserved(c)]
        # NEW-320: a secret column the data file leaves empty gets the test case's own value (the git-ignored secret
        # data file beside it, the run's row), else the environment's; with none the test stops with a plain message.
        read_withheld = (self.amap.get("environment") or {}).get("read_withheld")

        def given_by(v, c):
            names = [f"QE_DATA_{variable_key(v, c)}"] if environment_values.key(c) and not reserved(c) else []
            names += [f"QE_DATA_{environment_values.key(c)}"] if environment_values.key(c) and not reserved(c) else []
            names += [f"QE_SECRET_{k}" for k in (environment_values.key(c), variable_key(v, c)) if k]
            return "    ".join(dict.fromkeys(names))
        withheld_lines = [script_language.fill(read_withheld, {
            "variable": local_variable(v), "test": plugin_robot.escape(test["name"]), "column": plugin_robot.escape(c),
            "get_data": self.layout["get_data"],
            "key": environment_values.key(c) or environment_values.key(v), "names": given_by(v, c)})
            for v, c in secrets if read_withheld]
        if secrets or from_env:
            out.append("    ${log_level}=    Set Log Level    NONE")
            out += [f"    {local_variable(v)}=    {self.layout['get_data']}    {c}" for v, c in secrets]
            out += [f"    {line}" for line in withheld_lines + from_env]
            out.append("    Set Log Level    ${log_level}")
        self.calls = []
        for step in test["steps"]:
            out += [f"    # {c}" for c in step["comments"]]
            for call in step["calls"]:
                line, values = self.call_line(test, call, library, page_classes, data_columns, model, login_path)
                least = library.call_minimum(test["name"], call)
                forms = [line] + [self.call_line(test, call, library, page_classes, data_columns, model, login_path,
                                                 keep)[0]
                                  for keep in range(least, len(library.call_args(test["name"], call)))] \
                    if least is not None else [line]
                self.calls.append({"page": call["page"], "name": call["name"], "line": line, "forms": forms,
                                   "values": values})
                out.append(line)
        return "\n".join(out) + "\n"

    def call_line(self, test, call, library, page_classes, data_columns, model, login_path, keep=None):
        """(a test step's line calling a page keyword or flow, the variables it passes); keep: only the first keep
        of its arguments (the rest their defaults)."""

        from framework_publisher import local_variable
        from script_publisher import open_path
        cells, values = [], []
        method = library.pages[call["page"]].methods.get(call["name"]) or {}
        opens = any(op["op"] == "open" for op in method.get("ops") or [])
        for kind, value in library.call_args(test["name"], call)[:keep]:
            if kind == "bool":
                cells.append("${True}" if value else "${False}")
            elif kind == "empty":
                cells.append("${EMPTY}")
            elif value == APP_URL and opens:
                continue                        # the opening keyword opens app.json's address itself
            else:
                cells.append(local_variable(value) if value in data_columns else f"${{{value}}}")
                values.append(cells[-1])
        if opens and open_path(model, login_path):
            cells.append(plugin_robot.escape(open_path(model, login_path)))
        head = ([f"${{{call['assign']}}}="] if call.get("assign") else []) + \
            ([plugin_robot.SOFT_CHECK] if call.get("soft") else [])
        return "    " + "    ".join(head + [self.callee(page_classes[call["page"]], call["name"])] + cells), values

    def member_name(self, page_class, name):
        """A page keyword's name in its file (the keyword's own)."""
        return name

    def former_members(self, page_class, page):
        """{a method name the page gave way to (Page.former_methods): the keyword it was in the file}."""
        return {old: old for old in page.former_methods()}

    def callee(self, page_class, member):
        """How a test's line names a page keyword: Class.Keyword."""
        return f"{page_class}.{member}"

    def callee_pattern(self, page_class, member):
        """A line calling the keyword (not one whose name only starts the same): the next cell or the line's end."""
        return re.compile(re.escape(self.callee(page_class, member)) + r"(?=\s{2,}|\s*$)")


class ScriptWriter:
    """
    A script framework of the Playwright family - TypeScript, JavaScript, Python - written from the library with its
    framework's map alone (framework_maps/<framework>.json: "actions", "language", "files", "runtime";
    script_language.py): the page classes (methods and flows) and the tests. Nothing here names a language.
    """

    def __init__(self, amap):
        self.amap = amap
        self.framework = amap["framework"]
        self.lang = script_language.language(amap)
        self.files = amap["files"]
        self.methods = {}           # page class -> {keyword name: method}
        self.file_names = {}        # test -> the name its file is made from (name_test_files)

    # ---------------------------------------------------- where the files go
    @property
    def folder(self):
        return self.files["folder"]

    def page_path(self, page_class):
        from script_publisher import module_name
        return script_language.fill(self.files["page"], {"class": page_class, "module": module_name(page_class)})

    def test_path(self, test, name=None):
        """The test's file below the framework folder, the map's pattern filled with the name its file is made from
        (file_names: the one this publish gave it; name: another)."""
        from script_publisher import snake as s_snake
        name = self.file_names.get(test, test) if name is None else name
        return script_language.fill(self.files["test"], {"test": name, "test_snake": s_snake(name, any_letters=True)})

    def name_test_files(self, tests, recorded, warnings):
        """
        The name each test's file is made from (file_names): two tests whose names make one file name ('Login-1',
        'login 1' -> tests/test_login_1.py; on a file system that ignores capitals too) never share it - the later
        one in name order takes a word of the characters that tell its name apart, a number only when none does; the
        build says so (BUG-101). The name a test's file had before (recorded) stays. Returns {test: name} with the
        recorded ones of tests not published now (their files stay theirs).
        """
        import unicodedata
        tests = sorted(tests)
        names = {t: n for t, n in recorded.items() if t not in tests}
        owner = {self.test_path(t, n).casefold(): t for t, n in names.items()}
        for test in tests:                          # the names given before, first: a new test never takes their file
            name = recorded.get(test)
            if name and self.test_path(test, name).casefold() not in owner:
                names[test], owner[self.test_path(test, name).casefold()] = name, test
        for test in [t for t in tests if t not in names]:
            name = test
            if self.test_path(test, name).casefold() in owner:
                other = owner[self.test_path(test, name).casefold()]
                hints = [unicodedata.name(c, "") for c in dict.fromkeys(test)
                         if not c.isalnum() and c not in other and unicodedata.name(c, "")]
                # Names that differ by capitals only: the case its letters have ('SMALL', 'CAPITAL').
                hints += list(dict.fromkeys(unicodedata.name(a, " ").split()[1:2][0] for a, b in zip(test, other)
                                            if a != b and a.casefold() == b.casefold()
                                            and len(unicodedata.name(a, "").split()) > 2))
                name, numbered = clash_words.distinct(
                    test, lambda n: self.test_path(test, n).casefold() in owner, hints)
                warnings.append(f"{self.framework}: tests '{other}' and '{test}' make one file name: '{test}' is "
                                f"{self.test_path(test, name)}" + (" (no word tells them apart)" if numbered else ""))
            names[test], owner[self.test_path(test, name).casefold()] = name, test
        self.file_names = {t: names[t] for t in tests}
        return names

    def runtime(self):
        return script_language.runtime_files(self.amap, SCRIPT_MARKER)

    def member_name(self, page_class, name):
        """A page method's or flow's name in its page class (method_names)."""
        return self.methods[page_class][name]

    def former_members(self, page_class, page):
        """{a method name the page gave way to (Page.former_methods): the method it was in the class, each named in
        its new name's place (method_names)}."""
        back = {new: old for old, new in page.former_methods().items()}
        if not back:
            return {}
        shown = self.methods.get(page_class)
        names = self.method_names(page_class, types.SimpleNamespace(methods=[back.get(n, n) for n in page.methods],
                                                                    flows=[back.get(n, n) for n in page.flows]))
        if shown is not None:
            self.methods[page_class] = shown
        return {old: names[old] for old in back.values()}

    def callee(self, page_class, member):
        """How a test's line names a page method: the map's "call" up to the method's name."""
        text = script_language.fill(self.files["call"], {"object": self.lang.var(page_class), "method": member,
                                                         "args": "", "comma_args": ""})
        return text[:text.index(member) + len(member)]

    def callee_pattern(self, page_class, member):
        """A line calling the method (not one whose name only starts the same)."""
        return re.compile(re.escape(self.callee(page_class, member)) + r"(?![\w$])")

    def header(self, lines):
        block = self.files["comment_block"]
        out = [block["open"]]
        for line in lines:
            for old, new in block.get("replace") or ():
                line = line.replace(old, new)
            out.append(script_language.fill(block["line"], {"text": line}))
        return "\n".join(out + [block["close"]])

    # ---------------------------------------------------- page classes
    def method_names(self, page_class, page):
        from script_publisher import snake as s_snake
        lang = self.lang
        taken, names = set(lang.spec.get("reserved_members") or ()), {}
        # and every method of the base page the action map's expressions call: a keyword "Go Back" named goBack
        # would hide BasePage.goBack and its body, "await this.goBack()", would call itself for ever (BUG-07)
        for forms in self.amap["actions"].values():
            for expression in (forms or {}).values():
                taken.update(lang.members_called(expression))
        for name in list(page.methods) + list(page.flows):
            method = lang.method(s_snake(name))
            if method in taken:
                method = lang.method(s_snake(name) + "_page")
            while method in taken:
                method += "_"
            taken.add(method)
            names[name] = method
        self.methods[page_class] = names
        return names

    def member(self, doc, method, params, body):
        values = {"doc": doc, "doc_literal": json.dumps(doc), "method": method, "params": ", ".join(params),
                  "comma_params": "".join(", " + p for p in params)}
        indent = self.files.get("body_indent", "")
        return script_language.expand(self.files["member"], values, {"body": [indent + line for line in body]})

    def page_file(self, page_class, page, entries):
        names = self.method_names(page_class, page)
        kinds = {n: loc.get("kind") for n, loc in page.locators.items() if loc.get("kind")}
        header = self.header([SCRIPT_MARKER, PAGE_NOTE.format(page=page.name, page_class=page_class),
                              TESTS_NOTE.format(tests=", ".join(sorted(page.tests)) or "-")])
        members, unsupported = [], []
        for name, method in page.methods.items():
            body, params, missing = plugin_script.emit_keyword(method["params"], method["ops"], entries,
                                                               method["notes"], self.amap, kinds)
            unsupported += missing
            members += self.member(name, names[name], params, body)
        for name, flow in page.flows.items():
            order = flow.get("order") or flow["params"] + flow["flags"]
            required = flow.get("required", len(flow["params"]))
            params = [e if e in flow["flags"] else e.lower() for e in order]
            # From the first argument with a default on, each has one: off for a switch, empty for a value.
            defaults = {p: self.lang.specials["FALSE"] if e in flow["flags"] else self.lang.specials["EMPTY"]
                        for index, (p, e) in enumerate(zip(params, order)) if index >= required}
            body, signature, _ = plugin_script.emit_keyword(
                params, flow_ops(flow), entries, (), self.amap, kinds, methods=names, defaults=defaults)
            doc = FLOW_DOC.format(name=name, calls=", then ".join(c["method"] for c in flow["calls"]))
            members += self.member(doc, names[name], signature, body)
        lines = script_language.expand(self.files["page_file"], {"class": page_class},
                                       {"header": [header], "members": members})
        return "\n".join(lines) + "\n", unsupported

    # ---------------------------------------------------- the project
    def fixtures_file(self, page_classes):
        """(path, text) of the project's fixtures - a page object fixture per page class (the map's "fixtures"),
        None when the map has none."""

        from script_publisher import module_name
        spec = self.files.get("fixtures")
        if not spec:
            return None
        classes = sorted(set(page_classes))

        def lines(key, page_class):
            form = spec.get(key)
            values = {"class": page_class, "object": self.lang.var(page_class), "module": module_name(page_class)}
            return [script_language.fill(line, values) for line in ([form] if isinstance(form, str) else form or [])]

        sections = {"header": [self.header([SCRIPT_MARKER, "A fixture per page object of the application."])]}
        for key, section in (("import", "imports"), ("type", "types"), ("entry", "entries")):
            sections[section] = [line for c in classes for line in lines(key, c)]
        return spec["file"], "\n".join(script_language.expand(spec["lines"], {}, sections)) + "\n"

    def ci_files(self, choices, folder, app):
        """{path: text} of the CI pipeline files config.json's CI_PIPELINE names (the map's "ci"); unknown names
        are returned as the second item."""

        spec, out, unknown = self.files.get("ci") or {}, {}, []
        for choice in choices:
            entry = spec.get(choice)
            if not isinstance(entry, dict):
                unknown.append(choice)
                continue
            values = {"folder": folder, "app": app, "title": self.amap.get("title") or self.framework,
                      "marker": SCRIPT_MARKER}
            out[entry["file"]] = "\n".join(script_language.fill(line, values) for line in entry["lines"]) + "\n"
        return out, unknown

    # ---------------------------------------------------- tests
    def test_file(self, test, library, page_classes, data_columns, login_path, session, data_sets=None):
        from script_publisher import local_var, module_name, open_path, snake as s_snake
        model, lang, files = test["model"], self.lang, self.files
        used = sorted({page_classes[c["page"]] for s in test["steps"] for c in s["calls"]})
        objects = {c: lang.var(c) for c in used}
        function = "test_" + s_snake(test["name"])
        named = self.file_names.get(test["name"], test["name"])
        run = script_language.fill(files["run"], {"test": named, "test_snake": s_snake(named, any_letters=True)})
        header = self.header([SCRIPT_MARKER, f"Test case: {model.get('test_case', '')}",
                              f"Data: Data/{test['name']}.xlsx ({', '.join(data_columns.values()) or '-'}).",
                              f"Run: {run}"])
        checks = any(s.get("check") for s in test["steps"])
        documentation = []
        if model.get("documentation"):
            documentation = [script_language.fill(files["documentation"], {
                "text": model["documentation"], "literal": json.dumps(str(model["documentation"]), ensure_ascii=False)})]
        names, data_lines = {}, []
        for variable, column in data_columns.items():
            names[variable] = local_var(variable, lang, set(names.values()) | set(objects.values()) | {function})
            data_lines.append(script_language.fill(files["data_line"], {"name": names[variable],
                                                                        "column": json.dumps(column)}))
        # A map whose test takes its page objects as fixtures ({fixtures}) declares none in the test.
        fixtures = any("{fixtures}" in line for line in files["test_file"])
        object_lines = [] if fixtures else [script_language.fill(files["object_line"], {"object": objects[c], "class": c})
                                            for c in used]
        indent, steps, declared, calls_written = files["step_indent"], [], set(), 0
        self.calls = []         # each call line written, with the shorter forms that do the same (update_calls)
        shot = None             # the check waiting for its screenshot: a task's check is shot after the task's call
        for step in test["steps"]:
            steps += [indent + lang.comment(c) for c in step["comments"]]
            if step.get("check"):
                shot = next((c for c in step["comments"] if c.startswith("Step ")), None) or f"Step {step['step']}"
            for call in step["calls"]:
                least = library.call_minimum(test["name"], call)
                forms = [indent + self.call_statement(test, step, call, library, page_classes, objects, dict(names),
                                                      set(declared), open_path(model, login_path), keep)
                         for keep in range(least, len(library.call_args(test["name"], call)))] \
                    if least is not None else []
                values = []
                steps.append(indent + self.call_statement(test, step, call, library, page_classes, objects, names,
                                                          declared, open_path(model, login_path), values=values))
                self.calls.append({"page": call["page"], "name": call["name"], "line": steps[-1],
                                   "forms": [steps[-1]] + forms, "values": values})
                calls_written += 1
            if shot and step["calls"]:
                # The page a check passed on, in the report under its step (the runtime's screenshot), where the
                # language's runtime takes one.
                if files.get("screenshot"):
                    steps.append(script_language.fill(files["screenshot"], {
                        "shot": json.dumps(shot, ensure_ascii=False)}))
                shot = None
        if not calls_written and lang.spec.get("empty_statement"):
            steps.append(indent + lang.spec["empty_statement"])     # a block of comments only is no block
        values = {"title": json.dumps(model.get("test_name") or test["name"], ensure_ascii=False),
                  "test_literal": json.dumps(test["name"]), "function": function,
                  "session": lang.specials["NONE"] if session is None else json.dumps(session),
                  "fixtures": ", ".join(["page"] + [objects[c] for c in used])}
        # The test case's tags (the map's "tags"): in the test's title line, or a line each before the test.
        spec = files.get("tags") or {}
        tags = tag_names(model.get("tags"), spec.get("names"))
        values["tags"] = script_language.fill(spec["form"], {"items": spec.get("separator", ", ").join(
            script_language.fill(spec["item"], {"tag": t}) for t in tags)}) if tags and spec.get("form") else ""
        tag_lines = [script_language.fill(spec["line"], {"tag": t}) for t in tags] if spec.get("line") else []
        # Hooks of the file's tests (the map's "hooks"): before - the test case's preconditions; after - its end.
        hooks = files.get("hooks") or {}
        preconditions = [script_language.fill(hooks["precondition"], {"text": json.dumps(str(p), ensure_ascii=False)})
                         for p in model.get("preconditions") or [] if hooks.get("precondition")]
        hook_lines = script_language.expand(hooks.get("before") or [], values, {"preconditions": preconditions}) \
            if preconditions else []
        hook_lines += hooks.get("after") or []
        template = files["test_file"]
        driven = files.get("data_sets") if data_sets and len(data_sets) > 1 else None
        items = []
        if driven:
            # Data-driven: the map's lines for a test per data set (a loop over the rows, parametrize) in place of
            # the single test's, and the data sets - each its row's number and its name.
            template = [new for line in template for new in driven["replace"].get(line, [line])]
            title = str(model.get("test_name") or test["name"])
            items = [script_language.fill(driven["item"], {
                "index": index, "name": json.dumps(name[len(title) + 3:], ensure_ascii=False)})
                for index, name in test_names(title, data_sets)]
        sections = {
            "data_sets": items, "tag_lines": tag_lines, "hooks": hook_lines,
            # what the tags and the data sets need imported (pytest), once
            "imports": list(dict.fromkeys((spec.get("imports") or [] if tags else [])
                                          + ((driven or {}).get("imports") or []))),
            "header": [header],
            "capture_import": files["capture_import_checks"] if checks else files["capture_import"],
            "page_imports": [script_language.fill(files["page_import"], {"class": c, "module": module_name(c)})
                             for c in used],
            "session_use": files["session_use"] if session else [],
            "documentation": documentation, "data": data_lines, "objects": object_lines, "steps": steps,
        }
        return "\n".join(script_language.expand(template, values, sections)) + "\n"

    def call_statement(self, test, step, call, library, page_classes, objects, names, declared, path, keep=None,
                       values=None):
        """A step's call of a page method or flow, as the test writes it: soft, named in the report, assigned. keep:
        only the first keep of its arguments (the rest their defaults); values: a list the variables it passes are
        added to."""

        from script_publisher import local_var
        lang, files = self.lang, self.files
        page_class = page_classes[call["page"]]
        method = self.methods[page_class][call["name"]]
        body = library.pages[call["page"]].methods.get(call["name"]) or {}
        opens = any(op["op"] == "open" for op in body.get("ops") or [])
        args = []
        for kind, value in library.call_args(test["name"], call)[:keep]:
            if kind == "bool":
                args.append(lang.specials["TRUE"] if value else lang.specials["FALSE"])
            elif kind == "empty":
                args.append(lang.specials["EMPTY"])
            elif value == APP_URL and opens:
                continue
            else:
                args.append(names.get(value) or (files["app_url"] if value == APP_URL else lang.var(value)))
                if values is not None and value != APP_URL:
                    values.append(args[-1])
        if opens and path:
            args.append(json.dumps(path))
        values = {"object": objects[page_class], "method": method, "args": ", ".join(args),
                  "comma_args": "".join(", " + a for a in args)}
        core = script_language.fill(files["call"], values)
        if call.get("soft"):
            core = script_language.fill(files["soft"], {**values, "core": core})
        # A step that hands on a value is named by its own keyword, whatever its page method is called: a scenario
        # takes the value by that name (e2e value_name), the same across rebuilds (NEW-126) - the name it was
        # handed on under before, when a rebuild would name it otherwise (handed_on, NEW-244).
        label = call.get("own") if call.get("assign") and call.get("own") else call["name"]
        core = script_language.fill(files["step_call"], {**values, "core": core, "step": json.dumps(str(step["step"])),
                                                         "keyword": json.dumps(label)})
        if call.get("assign"):
            variable = names.get(call["assign"]) or local_var(call["assign"], lang,
                                                               set(names.values()) | set(objects.values()))
            names[call["assign"]] = variable
            return lang.statement(variable, core, declared)
        return core + lang.end


# ============================================================
# Publishing
# ============================================================


def publish(app, name=None, generated=None, apps=None, suite=None, targets=None, test=None, reset_data=False,
            discard_edits=False):
    """
    Writes Apps/<app>/ from the generated tests (see the module's docstring). Returns (files written, warnings).
    test: the build's test - only its own files and methods are written; the tests the application holds already
    (held_tests) are read for their names (NEW-279).
    The whole publish holds the application's publish lock (publish_lock): a command-line build and a portal
    publishing the same application at once each read the manifest the other wrote, none loses the other's
    entries (BUG-85), and one waits while the other writes (NEW-274).
    """

    import framework_publisher as fp

    root = Path(apps or fp.APPS_DIR) / app
    with publish_lock(root):
        return _publish(app, name, generated, apps, suite, targets, test, reset_data, discard_edits)


def _publish(app, name, generated, apps, suite, targets, test, reset_data, discard_edits):
    import framework_publisher as fp
    import learning_store

    if not targets:
        raise ValueError(fp.NO_FRAMEWORK)
    asked = {script_language.canonical(t): str(t).strip() for t in targets}   # the name each was asked by
    targets = [script_language.canonical(t) for t in targets]
    problem = script_language.not_offered(targets, TARGETS)     # a withdrawn framework: said so, by name
    if problem:
        raise ValueError(f"the publish engine: {problem}")
    generated = Path(generated or fp.GENERATED_DIR)
    apps = Path(apps or fp.APPS_DIR)
    suite = suite or fp.SUITE
    name = name or fp.pascal(app)
    root = apps / app
    from script_publisher import test_site
    warnings = []
    found, unread = read_models(generated, suite, test, warnings)
    # The generated folder holds every application's tests: with the build's test, only it and the tests this
    # application holds already - chosen by the application they were published to, not by their address (BUG-106).
    site = test_site(dict(found).get(test) or {}) if test else ""
    held = held_tests(root) if test else set()
    models = [(name, model) for name, model in found if not test or name == test or name in held]
    models, handed = keep_handed_on(root, generated, suite, models, test, targets, asked)
    warnings += [handed_on.change_line(change) for change in handed["changes"]]
    kept = set() if discard_edits else edited_tests(root, [n for n, _ in models], targets, asked)
    library = build_library(models, load_names_record(root), kept, test)
    warnings += library.warnings

    # never two pages in one class (BUG-09); a page keeps the class it was published under (NEW-291)
    published_as = fp.published_classes(root, name, load_names_record(root))
    page_classes = fp.page_classes(name, library.pages, published_as)
    texts, workbooks = {}, {}
    try:
        settings = json.loads((root / "app.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = None
    # One test's publish writes its own methods, flows and locators only (NEW-279); None: everything. A publish that
    # writes the application's settings anew (app.json missing) publishes every test: each one's opening path is
    # judged against those settings (its own path, or the login path), so a held test is written again with them.
    own = own_members(library, test) if test and isinstance(settings, dict) else None
    if test and own is None and len(library.tests) > 1:
        warnings.append("app.json was written anew, so every test of the application is published again "
                        "(each test's opening path is set against it)")
    for page, page_obj in library.pages.items():
        if own is not None and page_obj.renamed:     # a renamed locator: the methods that use it are written (NEW-291)
            users = locator_users(page_obj, page_obj.renamed.values())
            if users:
                own.setdefault(page, set()).update(users)
        renamed = page_obj.former_methods()
        why = {True: "a counter an older build gave", False: "a clash word no clash needs now"}
        warnings += [f"{'Flow' if new in page_obj.flows else 'Method'} name changed: {page_classes[page]}: {old} -> "
                     f"{new} ({why[clash_words.counted(old, new)]}; the "
                     f"{'tests' if new in page_obj.flows else 'flows and tests'} that call it are written with the new "
                     f"name)" for old, new in sorted(renamed.items())]
        if own is not None and renamed:             # a renamed method: it and the flows that call it (NEW-295)
            own.setdefault(page, set()).update(set(renamed.values()) | locator_users(page_obj, renamed.values()))
    # What only the built test's earlier build used and no test uses now is withdrawn by its one-test publish
    # (NEW-287): known only while every test the application holds has its model read.
    last_built, gone_members, gone_pages, gone_classes, withdraw = None, {}, set(), {}, {}
    if own is not None and not held - {n for n, _ in models} - {test}:
        try:
            last = hide_secret_text(json.loads((generated / test / PUBLISHED_MODEL.format(suite=suite)).read_text(
                encoding="utf-8")))
        except (OSError, ValueError):
            last = None
        if isinstance(last, dict):
            last_built = build_library([(n, md) for n, md in models if n != test] + [(test, last)],
                                    load_names_record(root), kept, test)
            gone_members, gone_pages = earlier_only(library, last_built, test)
            gone_classes = {p: c for p, c in fp.page_classes(name, last_built.pages, published_as).items()
                            if p in gone_pages}
            for page in gone_members:
                own.setdefault(page, set())
    only = {}                       # page file -> the names of the methods written in it (write_files)
    # The pages published before that no model read now has (another test's newer files): still named by the files
    # that name every page, while their files are there.
    published_pages = [] if own is None else [
        published_as.get(p) or fp.page_classes(name, [p])[p] for p, entry in load_names_record(root).items()
        if p not in library.pages and p not in gone_pages and isinstance(entry, dict) and "methods" in entry
        and "locators" in entry]
    for page_class in gone_classes.values():
        withdraw[learning_store.locator_file(root, page_class)] = None
    entries_of = {}
    for page, page_class in page_classes.items():
        page_obj = library.pages[page]
        entries, locator_file = {}, {"$page": {}}
        for variable, locator in page_obj.locators.items():
            entry = fp.locator_entry(variable, locator["selector"], locator["fallbacks"])
            key = fp.camel(variable)
            locator_file[key] = entry
            entries[variable] = (key, entry.get("params", []))
        entries_of[page_class] = entries
        # An existing project keeps its file where it is (the older Pages/<Page>.locators.json), else Pages/locators/.
        path = learning_store.locator_file(root, page_class)
        if own is not None:
            if page not in own:
                continue                        # a page the test does not use: as it is
            used = {fp.camel(v) for n in own[page] if n in page_obj.methods
                    for v in m.locators_in(page_obj.methods[n]["ops"])}
            locator_file = own_locators(path, locator_file, used)
        # The entries no method of this build uses: a name that gave way to a word name (NEW-291), one only the test's
        # earlier build used (NEW-287), and in a file written whole any this build does not write (NEW-296).
        gone = {v: None for v in (last_built.pages[page].locators if page in getattr(last_built, "pages", {}) else ())
                if v not in page_obj.locators and v not in page_obj.renamed}
        if page_obj.renamed or gone or own is None:
            warnings += withdrawn_entries(root, page_class, {**gone, **page_obj.renamed}, locator_file, path,
                                          whole=own is None)
        texts[path] = json.dumps(locator_file, indent=2, ensure_ascii=False) + "\n"

    overlays = fp.collect_overlays(generated, [t for t, _ in models])
    texts[root / fp.POPUPS_FILE] = json.dumps({"//": f"{MARKER}: controls the crawl closed popups with",
                                               "controls": overlays}, indent=2, ensure_ascii=False) + "\n"
    first_data = next((t["data"] for t in library.tests if t["name"] == test),
                      library.tests[0]["data"] if library.tests else {})
    if not isinstance(settings, dict):
        texts[root / "app.json"] = json.dumps(fp.app_json(name, first_data), indent=2) + "\n"
        settings = fp.app_json(name, first_data)
    login_path = settings.get("loginPath") or "/"
    data_columns_of = {t["name"]: test_columns(t["model"], t["data"], skip=(APP_URL,)) for t in library.tests}
    # The tests' data in the framework's own format (its config.json TEST_DATA_FORMAT: excel, else json); the
    # Playwright tests read either (support/webCommon.ts dataFile).
    extension = ".json" if data_format(apps.resolve().parent) == "json" else ".xlsx"
    record = load_data_record(root)
    data_sets_of = {}           # a test's data sets (their names): several make it a data-driven test
    for t in library.tests:
        path = root / "Data" / f"{t['name']}{extension}"
        said = warnings if own is None or t["name"] == test else []     # another test's data: read, not reported
        sets, notes = model_data_sets(t["model"], t["data"], data_columns_of[t["name"]])
        said += [f"{t['name']}: {note}" for note in notes]
        data_sets_of[t["name"]] = [name for name, _ in sets]
        present = ()                # the columns of a kept data file (NEW-320: a value is only left out of a new one)
        kept_rows = None            # a kept data file's rows (NEW-320: each told whether a secret value is its own)
        if path.exists() and not reset_data:
            # The file stays the testers': the test reads its columns (a field renamed by this build keeps its column).
            try:
                table = read_data_table(path)
            except Exception:                   # an unreadable file is reported when it is written (write_files)
                table = None
            if table:
                relative = path.relative_to(root).as_posix()
                earlier, moves = record.get(relative) or {}, []
                # each column tied to the field it feeds (NEW-256): a name this build gives to another field is
                # never that field's values
                data_columns_of[t["name"]] = stable_columns(
                    data_columns_of[t["name"]], t["data"], *table, earlier.get("written") or {},
                    fields=earlier.get("fields"), model=t["model"], moved=moves)
                said += [moved_column_line(relative, move) for move in moves]
                # The testers' rows are the data sets: a test each, so a row they add is a test of its own.
                data_sets_of[t["name"]] = file_data_sets(table[1])
                present, kept_rows = table[0], table[1]
                # A file written before NEW-320 (or a tester's value): its plain secret stays, said once per publish.
                plain = [c for _, c in secret_columns(data_columns_of[t["name"]])
                         if any(str(row.get(c) or "") for row in table[1])]
                if plain:
                    said.append(f"{relative}: {', '.join(plain)} holds a secret value in plain text and the file is "
                                f"kept in git: clear the cell (a run then reads the test case's value from "
                                f"{secret_data_file(relative).as_posix()}, which git ignores)")
                if len(sets) > 1 and len(table[1]) != len(sets):
                    said.append(f"{path.relative_to(root).as_posix()}: kept with its {len(table[1])} row(s); "
                                    f"the test case has {len(sets)} data sets - add or remove rows there")
        if own is not None and t["name"] != test:
            continue                # another test's data file: the testers', as it is (read for its columns only)
        # NEW-320: a secret's value never goes into the data file (the framework is kept in git): each row's own
        # value goes to the git-ignored secret data file beside it (publish_data.withheld, secret_rows).
        columns = data_columns_of[t["name"]]
        relative = path.relative_to(root).as_posix()
        said += withheld_lines(relative, columns, t["data"], sets, present)
        secrets = secret_rows(columns, t["data"], sets)
        # A kept file's row is matched to its secret value by its own name (its Data Set), never by its place.
        said += unmatched_secret_lines(relative, kept_rows, secrets) if kept_rows and secrets else []
        workbooks[path] = (columns, withheld(columns, t["data"]),
                           [(set_name, withheld(columns, values)) for set_name, values in sets],
                           t["model"].get("varies") or [], data_fields(t["model"], columns), secrets)

    test_paths = {}                 # test -> its test files (every framework): another test written is reported
    for target in [t for t in targets if writer_of(t) == "RobotWriter"]:
        writer = RobotWriter(app, name, files=action_map.load(target)["files"])
        app_resource = writer.files["app"].format(name=name)
        existing = root / app_resource
        if existing.exists() and fp.MARKER not in existing.read_text(encoding="utf-8") \
                and MARKER not in existing.read_text(encoding="utf-8"):
            app_resource = writer.files["app_own"].format(name=name)
        writer.resource = app_resource.rsplit(".", 1)[0]
        texts[root / app_resource] = None        # its place in the files; written once its pages and tests are
        withdraw.update({root / writer.page_path(c): None for c in gone_classes.values()})
        robot_texts = []
        for page, page_class in page_classes.items():
            text, unmapped = writer.page_file(page_class, library.pages[page], entries_of[page_class])
            robot_texts.append(text)
            if own is not None and page not in own:
                continue
            texts[root / writer.page_path(page_class)] = text
            if own is not None:
                only[root / writer.page_path(page_class)] = set(own[page])
                if page in gone_members:
                    withdraw[root / writer.page_path(page_class)] = dict.fromkeys(gone_members[page], False)
                former = set(writer.former_members(page_class, library.pages[page]).values())
                if former:                      # a renamed method's old name (NEW-295): True, said as a rename
                    withdraw[root / writer.page_path(page_class)] = {**(withdraw.get(
                        root / writer.page_path(page_class)) or {}), **dict.fromkeys(former, True)}
            warnings += [f"robot: {page_class}: no Robot keyword for '{u}' in the framework map" for u in unmapped]
        for t in library.tests:
            test_paths.setdefault(t["name"], []).append(root / writer.test_path(t["name"]))
            if own is not None and t["name"] != test:
                continue                        # another test's script: as it is
            texts[root / writer.test_path(t["name"])] = text = writer.test_file(
                t, library, page_classes, data_columns_of[t["name"]], login_path, app_resource,
                data_sets_of[t["name"]])
            robot_texts.append(text)
            if len(data_sets_of[t["name"]]) > 1 and not writer.amap.get("data_sets"):
                warnings.append(f"robot: {t['name']}: no data-driven form in the framework map: one test, data set 1")
        if own is not None or any(p.former_methods() for p in library.pages.values()):
            warnings += update_callers(root, root, writer, library, test, own, page_classes, texts, target,
                                       lambda t: writer.test_file(t, library, page_classes, data_columns_of[t["name"]],
                                                                  login_path, app_resource, data_sets_of[t["name"]]))
        # The upload keywords and their data folders only when a page or a test uploads a file.
        import robot_runtime
        texts[root / app_resource] = fp.render_app_resource(
            name, [f"Resources/{c}" for c in sorted(present_classes(page_classes, own, root, writer.page_path,
                                                                    published_pages))],
            overlays,
            any(robot_runtime.calls_upload(text) for text in robot_texts)).replace(fp.MARKER, MARKER)

    test_files = {}                 # per framework folder: the name each test's file is made from (BUG-101)
    for target in [t for t in targets if writer_of(t) == "ScriptWriter"]:
        # A script framework: written from its map alone (ScriptWriter) - its page classes, tests and runtime.
        writer = ScriptWriter(action_map.load(target))
        key = script_language.folder(asked[target], writer.amap)
        base = root / key
        from script_publisher import recorded_test_files
        test_files[key] = writer.name_test_files([t["name"] for t in library.tests], recorded_test_files(root, key),
                                                 warnings)
        texts.update({base / relative: text for relative, text in writer.runtime().items()})
        withdraw.update({base / writer.page_path(c): None for c in gone_classes.values()})
        for page, page_class in page_classes.items():
            text, unsupported = writer.page_file(page_class, library.pages[page], entries_of[page_class])
            if own is not None and page not in own:
                continue
            texts[base / writer.page_path(page_class)] = text
            if own is not None:
                only[base / writer.page_path(page_class)] = {writer.methods[page_class][n] for n in own[page]}
                if page in gone_members:        # their names in the class as the earlier build published them
                    shown = writer.methods[page_class]
                    names = writer.method_names(page_class, last_built.pages[page])
                    writer.methods[page_class] = shown
                    withdraw[base / writer.page_path(page_class)] = {names[n]: False for n in gone_members[page]}
                former = set(writer.former_members(page_class, library.pages[page]).values())
                if former:                      # a renamed method's old name (NEW-295): True, said as a rename
                    withdraw[base / writer.page_path(page_class)] = {**(withdraw.get(
                        base / writer.page_path(page_class)) or {}), **dict.fromkeys(former, True)}
            warnings += [f"{target}: {page_class}: no {writer.lang.title} form for '{u}'" for u in unsupported]
        project_root = apps.resolve().parent
        fixtures = writer.fixtures_file(present_classes(page_classes, own, base, writer.page_path, published_pages))
        if fixtures:
            texts[base / fixtures[0]] = fixtures[1]
        folder = base.resolve().relative_to(project_root).as_posix() if inside(project_root, base.resolve()) \
            else base.as_posix()
        ci, unknown = writer.ci_files(ci_choices(project_root), folder, app)
        texts.update({base / relative: text for relative, text in ci.items()})
        warnings += [f"{target}: config.json CI_PIPELINE '{u}': no such pipeline file (github, azure)" for u in unknown]
        for t in library.tests:
            session = session_of(t["model"], project_root)
            test_paths.setdefault(t["name"], []).append(base / writer.test_path(t["name"]))
            if own is not None and t["name"] != test:
                continue                        # another test's script: as it is
            texts[base / writer.test_path(t["name"])] = writer.test_file(
                t, library, page_classes, data_columns_of[t["name"]], login_path, session, data_sets_of[t["name"]])
            if len(data_sets_of[t["name"]]) > 1 and not writer.files.get("data_sets"):
                warnings.append(f"{target}: {t['name']}: no data-driven form in the framework map: one test, "
                                f"data set 1")
        if own is not None or any(p.former_methods() for p in library.pages.values()):
            warnings += update_callers(
                root, base, writer, library, test, own, page_classes, texts, target,
                lambda t: writer.test_file(t, library, page_classes, data_columns_of[t["name"]], login_path,
                                           session_of(t["model"], project_root), data_sets_of[t["name"]]))

    if site and isinstance(settings, dict):
        sites = fp.app_sites(settings)
        if sites and site not in sites:
            warnings.append(f"app.json: baseUrl is not {site}, the site the tests were built on "
                            f"(it has {', '.join(sorted(sites))}): the tests open the wrong site")

    adopt_older_manifest(root, texts)
    # A test whose model could not be read is not published again: every file listed before stays (BUG-105).
    # One test's publish leaves every file it does not write listed and as it is; only the test's own earlier files
    # (a script name it no longer has) can go.
    if not unread:          # a locator file no longer written keeps what a method edited by hand uses (NEW-296)
        warnings += unwritten_locator_files(root, texts, withdraw, own)
    mine = own_files(root, test) if own is not None else set()
    mine |= {p.relative_to(root).as_posix() for p, names in withdraw.items() if names is None}
    written, warnings = write_files(root, texts, workbooks, warnings, reset_data, discard_edits,
                                    keep=withdrawn_files(root) + (listed_files(root) if unread else []) + (
                                        [r for r in listed_files(root) if r not in mine] if own is not None else []),
                                    learn=hand_edit_learner(targets, test, app), only=only, withdraw=withdraw)
    for name, model in models:                  # the model each test is published from now (read_models)
        if not test or name == test:
            write_text(generated / name / PUBLISHED_MODEL.format(suite=suite),
                       json.dumps(model, ensure_ascii=False) + "\n")
    record = library.names_record()
    for page, page_class in page_classes.items():
        record[page]["class"] = page_class
    record[handed_on.HANDED_ON] = handed["record"]
    record[handed_on.FILES] = {**(load_names_record(root).get(handed_on.FILES) or {}),
                               **{Path(path).relative_to(root).as_posix(): t for t, paths in test_paths.items()
                                  for path in paths}}
    if test_files:
        record[TEST_FILES] = {**(load_names_record(root).get(TEST_FILES) or {}), **test_files}
    save_names_record(root, record)
    return written, warnings


def session_of(model, project_root):
    """A test's saved browser session, as its test file names it (None: none)."""

    if not model.get("session"):
        return None
    from script_publisher import repository_path
    return repository_path(model["session"], project_root)


def keep_handed_on(root, generated, suite, models, test, targets, asked):
    """
    The models with the names their tests handed values on under when published last (handed_on.keep, NEW-244):
    a rebuild, of this test or of another, never renames a value a scenario takes. Returns (models, {"changes": the
    names that still change - a step's words changed, a value gone -, "record": the names record's HANDED_ON}).
    What a test handed on: the names record, else - published before it kept one - its published test file's step
    labels (a script framework's, by its map) and the model it was published from.
    """

    recorded = load_names_record(root).get(handed_on.HANDED_ON)
    recorded = dict(recorded) if isinstance(recorded, dict) else {}
    out, changes = [], []
    for name, model in models:
        published = model
        if name == test or not test:
            try:
                published = json.loads((Path(generated) / name / PUBLISHED_MODEL.format(suite=suite)).read_text(
                    encoding="utf-8"))
            except (OSError, ValueError):
                published = None
        before = handed_on.previous(recorded.get(name), published,
                                    None if recorded.get(name) else published_labels(root, targets, asked, name))
        model, changed = handed_on.keep(name, model, before, step_evidence(Path(generated) / name),
                                        handed_on.asked(Path(generated) / name))     # a person's Rename
        changes += changed
        recorded[name] = handed_on.entries(model, before, changed)
        out.append((name, model))
    return out, {"changes": changes, "record": recorded}


def step_evidence(folder):
    """{step id: the texts of its element (its attributes, key, selectors)} from the test's step plan: what tells a
    name made from letters of a record ID (handed_on.id_letters). {} when there is none."""

    try:
        plan = json.loads((Path(folder) / "step_plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for step in plan.get("steps") or [] if isinstance(plan, dict) else []:
        element = step.get("element") if isinstance(step, dict) else None
        if isinstance(element, dict):
            attributes = element.get("attributes") if isinstance(element.get("attributes"), dict) else {}
            out[str(step.get("step"))] = [str(v) for v in attributes.values()] + [
                str(element.get(k) or "") for k in ("key", "href", "id")] + [
                str(e.get("selector") if isinstance(e, dict) else e) for e in element.get("selectors") or []]
    return out


def published_labels(root, targets, asked, test):
    """{step id: label} of the test's file as a script framework published it last (its map's step_call); {}."""

    from script_publisher import recorded_test_files
    for target in [t for t in targets if writer_of(t) == "ScriptWriter"]:
        writer = ScriptWriter(action_map.load(target))
        key = script_language.folder(asked.get(target, target), writer.amap)
        path = Path(root) / key / writer.test_path(test, recorded_test_files(root, key).get(test, test))
        labels = handed_on.labels_in(text_or_none(path), writer.files.get("step_call"),
                                     (writer.amap.get("method") or {}).get("lex"))
        if labels:
            return labels
    return {}


def test_files(root, tests, targets, asked=None, recorded=None):
    """{test: the relative paths of its test file in each of the targets}."""

    from script_publisher import recorded_test_files
    files = {t: [] for t in tests}
    for target in targets:
        if writer_of(target) == "RobotWriter":
            writer = RobotWriter(None, None, files=action_map.load(target)["files"])
            files = {t: relatives + [writer.test_path(t)] for t, relatives in files.items()}
            continue
        writer = ScriptWriter(action_map.load(target))
        folder = script_language.folder((asked or {}).get(target, target), writer.amap)
        writer.file_names = recorded_test_files(root, folder)
        files = {t: relatives + [f"{folder}/{writer.test_path(t)}"] for t, relatives in files.items()}
    return files


def edited_tests(root, tests, targets, asked=None):
    """The tests whose test file (in any of the targets) was edited by hand since it was published (a method, or the
    lines outside the methods): its edited methods are kept, so the flows it calls keep their arguments."""

    recorded, methods = read_manifest(root)
    if not recorded:
        return set()
    files = test_files(Path(root), tests, targets, asked, recorded)
    return {t for t, relatives in files.items()
            if any(edited_methods(root, r, recorded, methods, outside=True) for r in relatives)}


def _name_key(name):
    return re.sub(r"[\W_]+", "", str(name or "")).lower()


def edited_step_checker(app, test, apps=None, targets=(), model=None):
    """
    A function of a step's label: whether a method a person edited implements that step (DEC-25, NEW-73 per step) -
    the test's own file method that holds the step's comment line, or a method of any published file named as the
    method the step calls in the test's step plan (model: the test model the publish wrote; a step's "keyword"). So
    two tests that share an edited page method are both held on the steps that call it, and a step that calls
    another method is not. The manifest and the files are read once for all the labels asked.
    """

    import framework_publisher as fp
    import learning_store

    asked = {script_language.canonical(t): str(t).strip() for t in targets}
    root = Path(apps or fp.APPS_DIR) / app
    recorded, methods = read_manifest(root)
    own = set(sum(test_files(root, [test], list(asked), asked, recorded).values(), [])) if recorded else set()
    comments = {c.strip() for c in (step_comment(t) for t in asked) if c} or {"#", "//"}
    steps = {str((s.get("label") or s.get("step"))): s for s in (model or {}).get("steps") or [] if isinstance(s, dict)}
    held = []                                                   # (relative, name or None, the method's lines or the file)
    for relative in recorded:
        edited = edited_methods(root, relative, recorded, methods)
        if not edited:
            continue
        text = (root / relative).read_text(encoding="utf-8")
        spec = method_merge.spec_for(relative)
        parsed = method_merge.parse(text, spec) if spec else None
        if None in edited or parsed is None:
            held.append((relative, None, text.split("\n"), [n for n in (parsed or {}).get("order", [])]))
        else:
            held += [(relative, n, parsed["methods"][n], []) for n in edited]

    def check(label):
        keyword = _name_key((steps.get(str(label)) or {}).get("keyword"))
        for relative, name, lines, names in held:
            if keyword and (_name_key(name) == keyword or keyword in {_name_key(n) for n in names}):
                return True
            if relative in own:
                for line in lines:
                    said = line.strip()
                    if any(said.startswith(c) and learning_store.step_label(
                            model, said[len(c):].strip()) == str(label) for c in comments):
                        return True
        return False
    return check


def edited_by_hand(app, test, apps=None, targets=(), step=None, model=None):
    """
    Whether the test's published file (in any of the targets) was edited by hand and is kept by this build's
    publish - the same check publish makes (edited_tests). A build that discards edits wrote it again: not edited.
    step: a step's label (with model, the test model the publish wrote): the question per method, as
    edited_step_checker answers it.
    """

    import framework_publisher as fp

    if step is None:
        asked = {script_language.canonical(t): str(t).strip() for t in targets}
        return test in edited_tests(Path(apps or fp.APPS_DIR) / app, [test], list(asked), asked)
    return edited_step_checker(app, test, apps, targets, model)(step)


def read_models(generated, suite, test=None, warnings=None):
    """
    ([(test, model)], [tests whose model could not be read]) of the generated folder. The build's test (test; every
    test when None) from its build's model; another test from the model it was last published from
    (PUBLISHED_MODEL), so one test's publish never publishes another's model its own build has not published (and
    run) yet - from its build's model when it has none. A model that cannot be read (being written, broken) is left
    out and named in warnings, never a reason to stop the publish (BUG-105).
    """

    found, unread = [], []
    for folder in sorted(p for p in Path(generated).iterdir() if p.is_dir()):
        model = None
        published = folder / PUBLISHED_MODEL.format(suite=suite)
        if test and folder.name != test and published.exists():
            try:
                model = json.loads(published.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                model = None
        if not isinstance(model, dict):
            try:
                model = model_of(folder, suite)
            except (OSError, ValueError) as error:
                unread.append(folder.name)
                if warnings is not None:
                    warnings.append(f"{folder.name}: its model could not be read ({error}): not published again, "
                                    f"its files kept as they are")
                continue
        if model is not None:            # NEW-320: the test case's words with its secret values hidden
            found.append((folder.name, hide_secret_text(model)))
    return found, unread


def hand_edit_learner(targets, test=None, app=None):
    """
    What write_files calls for a file kept as edited by hand: records the person's change in the learning store
    (learning_store.record_hand_edits - the one store the pipeline learns from) with the comment of the framework
    whose file it is (by the file's extension in the map's "files") and its "declaration" (how a method or keyword
    is declared: a rename is told from it). The build's test: test, else the learning
    test of the process; none: nothing is recorded. app: the application the file is published for (Apps/<app>/), the
    application the edit is learned in.
    """

    import learning_store
    import secret_values
    from publish_paths import framework_map
    test = test or os.environ.get(learning_store.TEST_ENV) or ""
    suffixes = {}
    for target in targets:
        for key in ("page", "test"):
            suffixes.setdefault(Path(str((framework_map(target).get("files") or {}).get(key) or "")).suffix,
                                (step_comment(target), framework_map(target).get("declaration") or ""))

    def learn(relative, generated, current):
        comment, declaration = suffixes.get(Path(relative).suffix, ("", ""))
        learning_store.record_hand_edits(test, relative, generated, current, comment=comment,
                                         declaration=declaration, app=app,
                                         secrets=secret_values.data_secret_values())
    return learn

