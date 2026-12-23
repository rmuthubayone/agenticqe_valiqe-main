"""Missed-step validation of a scenario (ARC-26c): the checks the old Single-framework scripts screen made as
suggestions (qeip/scenario_checks.py), moved into the one Scenario Builder, so both editions have them. They run when
a scenario is saved (Studio.save) and in the check before a run (Studio.check). Every message names its evidence;
nothing is guessed and no model is asked.

    session     the framework's own tests of an application start with a call that names the application (a session
                or sign-in: their setup, or their first call). Each step of a scenario runs as a test of its own, so
                a step on that application (its first one, and each return to it) that does not start with that call
                (its setup, its first call) misses it
    data        a column a step reads has no value: no test data, no step data, no earlier step gives it (the plan)
                and a value a step gives under a column its test does not read (planner.unread_values, as the check
                before a run says it): with the column the test reads that is clearly the same, "Re-link" (relink);
                and a value a step takes from its data sheet default that the build found differs between runs
                (planner.varying_defaults)
    values      a scenario takes a value a step's test no longer hands on under that name because a build renamed it
                (its application's publish record, agent/src/handed_on.py: NEW-244) - by {{<step>.<value>}} or by
                the step's capture, as its family's map says (steps.handed_on): "Re-link" makes those references and
                captures take the value's name now - when the person asks, never on its own
    continuity  two calls of a keyword step on pages of one application with no move between those pages in the
                application's crawl: the crawl's route (through which page, by which control) and a keyword of the
                first page that uses that control. A page keyword file is matched to a crawl page by name (the
                application's name and the family's checks.page_suffix left out)
    check       a call moves to another page and nothing checks that page: the page's check keywords (a word of
                their name is one of the family's checks.check_words)
    reveal      an element a call uses was, in the crawl, added to its page by another action and is not acted on from
                the page's first state: the keyword of that action should come first
The crawl checks need the application's crawl (Studio.crawl: the platform's crawl graphs, qeip/crawl_graphs.py);
applications without one are not checked. What differs between frameworks (how a test's setup and calls and a
keyword's elements are read) is the family's adapter (evidence) and map ("checks"), never this module.

A message: {id, check, severity, step, title, evidence, fix, dismissed}. fix: {"step": index, "at": call index,
"call": {"keyword", "args"}}, a keyword call added to that keyword step ("Add the step"); or {"step": index,
"relink": {"from": column, "to": column}}, the step's value moved to the column its test reads ("Re-link", done by
the person: never on its own); or {"step": index, "relink": {"giver": step id, "names": {old: new},
"captures": {column: [old, new]}, "confirm": [moved_key]}}: every {{giver.old}} of the scenario becomes
{{giver.new}} and the giver step's captures take what they name now (a value its build renamed), and the names that
moved to another step of its test are confirmed (kept in the scenario's "relinked": the check before a run stops on
them until then, NEW-253); null when no known step fixes it. The ids of dismissed messages are kept in the scenario
("dismissed").

Usage:
    validate(content, frameworks, config, checked=None, crawl=None)  -> {"validation": [...], "checked": {...}}
    with_fix(content, fix)                                            -> the content with the call added
    renamed_messages(steps, frameworks, content)                      -> the "values" messages alone (the portal's
                                                                         build report lists them, qeip/e2e_bridge.py)
"""
import copy
import hashlib
import threading
from collections import Counter, defaultdict, deque
from pathlib import Path

from e2e.catalog import norm
from e2e.config import fixture_calls
from e2e.planner import MISSING, unread_message, unread_values, varying_defaults, varying_message

MAX_HOPS = 3
SEVERITY = {"error": 0, "warn": 1, "info": 2}
SETUP_KEYS = ("suite_setup", "test_setup")     # a keyword step's fixtures that run before its calls

_EVIDENCE = {}
_LOCK = threading.Lock()


def sid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]


def same(a, b):
    """Two calls of one keyword: names compared as the framework compares them, a Resource. / object. prefix left
    out."""
    return norm(str(a).rsplit(".", 1)[-1]) == norm(str(b).rsplit(".", 1)[-1])


# ============================================================
# What the framework's own tests show
# ============================================================

def sessions(found):
    """{app: {name, args, count, of}}: the call most of an application's tests start with (their setup, else their
    first call), a session or a sign-in; found by where it stands, not by what its arguments say."""
    starts, of = defaultdict(Counter), Counter()
    for test in found["tests"]:
        if not test["app"]:
            continue
        of[test["app"]] += 1
        first = test["calls"][0] if test["calls"] else None
        if first:
            starts[test["app"]][(first["name"], tuple(first["args"]))] += 1
    out = {}
    for app, counts in starts.items():
        (name, args), count = counts.most_common(1)[0]
        out[app] = {"name": name, "args": list(args), "count": count, "of": of[app]}
    return out


def evidence(fw):
    """The framework's tests and keywords (its family adapter's evidence), with its sessions; kept while what its
    Library is read from is unchanged."""
    key = (fw.name, str(fw.root), fw.kind)
    stamp = fw.adapter.stamp(fw)
    with _LOCK:
        known = _EVIDENCE.get(key)
    if known and known[0] == stamp:
        return known[1]
    found = fw.adapter.evidence(fw) if fw.root.is_dir() else {"tests": [], "keywords": []}
    found["sessions"] = sessions(found)
    found["by_name"], found["by_file"] = {}, defaultdict(list)
    for kw in found["keywords"]:
        found["by_name"].setdefault(norm(kw["name"]), kw)
        found["by_file"][kw["file"]].append(kw)
    with _LOCK:
        _EVIDENCE[key] = (stamp, found)
    return found


def keyword_of(found, name):
    return found["by_name"].get(norm(name)) or found["by_name"].get(norm(str(name).rsplit(".", 1)[-1]))


def test_of(found, step):
    """The evidence of the first test a test step runs (its file named with or without its suffix)."""
    want = str(step.test).replace("\\", "/").casefold()
    for test in found["tests"]:
        file = test["file"].casefold()
        if want in (file, file.rsplit(".", 1)[0]) and (not step.tests or test["name"] == step.tests[0]):
            return test
    return None


def start_of(step, fw, found):
    """(application, the calls the step starts with: its setup, then its first call)."""
    if step.test:
        test = test_of(found, step)
        if not test:
            return None, []
        body = [c for c in test["calls"] if not c["setup"]]
        return test["app"], [c for c in test["calls"] if c["setup"]] + body[:1]
    setup = []
    for key in SETUP_KEYS:
        value = step.fixtures[key] if key in step.fixtures else fw.keyword_steps.get(key)
        setup += [{"name": c[0], "args": c[1:]} for c in fixture_calls(value) or []]
    calls = step.calls or []
    apps = [kw["app"] for kw in (keyword_of(found, c.keyword) for c in calls) if kw and kw["app"]]
    apps += [fw.application(fw.root / c.source) for c in calls if c.source]
    app = next((a for a in apps if a), None)
    return app, setup + [{"name": c.keyword, "args": list(c.args)} for c in calls[:1]]


# ============================================================
# The crawl's page graph
# ============================================================

def page_type(kw, g, rules):
    """The crawl page of a keyword's file, by name (the application's name and the family's page_suffix left out);
    None when there is no match."""
    if not g or not kw:
        return None
    name = Path(kw["file"]).stem
    if kw.get("app"):
        plain = "".join(ch for ch in kw["app"].lower() if ch.isalnum())
        if name.lower().startswith(plain):
            name = name[len(plain):]
    suffix = rules.get("page_suffix") or ""
    if suffix and name.endswith(suffix):
        name = name[:-len(suffix)]
    return {norm(n): k for k, n in g["names"].items()}.get(norm(name))


def route(g, a, b):
    """Shortest page path a -> b (at most MAX_HOPS moves) or None."""
    prev, queue = {a: None}, deque([a])
    while queue:
        cur = queue.popleft()
        if cur == b:
            path = []
            while cur is not None:
                path.append(cur)
                cur = prev[cur]
            return path[::-1]
        depth, x = 0, cur
        while prev[x] is not None:
            depth, x = depth + 1, prev[x]
        if depth >= MAX_HOPS:
            continue
        for nxt in (g["edges"].get(cur) or {}):
            if nxt not in prev:
                prev[nxt] = cur
                queue.append(nxt)
    return None


# ============================================================
# The checks
# ============================================================

def validate(content, frameworks, config, checked=None, crawl=None, wait=False):
    """The scenario's validation messages. checked: wb.checked(content, ...) when the caller has it already; crawl:
    the crawl graphs ({graph(app, wait), graph_state(app)}), None for none."""
    from e2e import workbook as wb
    if not content.get("steps"):
        return {"validation": [], "checked": {}}
    scenario, _, plans = checked or wb.checked(content, frameworks, config)
    if scenario is None:
        return {"validation": [], "checked": {}}
    steps = scenario.steps
    index = {s.id: i for i, s in enumerate(steps)}
    out = []

    def add(check, severity, i, title, why, fix=None, key=""):
        out.append({"id": sid(check, key or title), "check": check, "severity": severity, "step": i + 1,
                    "title": title, "evidence": why, "fix": fix})

    def fix(i, at, kw):
        return {"step": i, "at": at, "call": {"keyword": kw["name"], "args": []}}

    # ---------------- session ----------------
    last, seen = None, set()
    for i, step in enumerate(steps):
        fw = frameworks.get(step.framework)
        if step.disabled or fw is None:
            continue
        found = evidence(fw)
        app, start = start_of(step, fw, found)
        if not app:
            continue
        learned = found["sessions"].get(app)
        if learned and not any(same(c["name"], learned["name"]) for c in start):
            came = "" if last is None or last[1] == app else \
                f" (the scenario {'comes back' if (fw.name, app) in seen else 'moves'} to {app} from {last[1]})"
            add("session", "warn", i, f"Start a session on {app} in step {i + 1}",
                f"{learned['count']} of {learned['of']} test(s) of {app} in {fw.name} start with "
                f"{'    '.join([learned['name']] + learned['args'])}; each step runs as a test of its own and step "
                f"{i + 1} does not start with it{came}",
                {"step": i, "at": 0, "call": {"keyword": learned["name"], "args": learned["args"]}}
                if step.kind == "keyword" else None, key=f"{fw.name}|{app}|{step.id}")
        last = (fw.name, app)
        seen.add(last)

    # ---------------- data ----------------
    for plan in plans:
        i = index.get(plan.step.id)
        if i is None or steps[i].disabled:
            continue
        for column, source in plan.sources.items():
            if source == MISSING:
                where = plan.usage.reads.get(column)
                add("data", "error", i, f"No value for {column}",
                    f"step {i + 1} reads {column}{f' ({where})' if where else ''} and nothing gives it a value (the "
                    f"scenario's test data, the step's data, an earlier step): fill it in Test data",
                    key=f"{steps[i].id}|{column}")

    same_fields = None
    for plan in plans:
        i = index.get(plan.step.id)
        from e2e import step_kinds
        if i is None or steps[i].disabled or step_kinds.of_step(steps[i]) is not None:     # a framework's step only
            continue
        if same_fields is None:
            from e2e import config as settings
            same_fields = settings.parsed_same_fields(frameworks)
        for item in unread_values(plan, same_fields):
            to = item["nearest"]
            add("data", "error", i, f"{item['column']} is not read by the test", unread_message(i + 1, steps[i], item),
                {"step": i, "relink": {"from": item["column"], "to": to}} if to else None,
                key=f"{steps[i].id}|unread|{item['column']}|{sorted(item['reads'])}")     # a person's dismissal
            # holds for the columns the test read then: when they change, the message comes back (NEW-254)
        for column in varying_defaults(plan):                               # NEW-254
            add("data", "error", i, f"{column} differs between runs", varying_message(i + 1, steps[i], column),
                key=f"{steps[i].id}|varies|{column}")

    # ---------------- values a build renamed (NEW-244) ----------------
    out += renamed_messages(steps, frameworks, content)

    # ---------------- continuity, check, reveal (the crawl) ----------------
    graphs = {}
    for i, step in enumerate(steps):
        fw = frameworks.get(step.framework)
        if step.disabled or fw is None or step.kind != "keyword":
            continue
        found = evidence(fw)
        rules = fw.family.get("checks") or {}
        words = {w.casefold() for w in rules.get("check_words") or []}
        is_check = lambda kw: any(w.casefold() in words for w in kw["name"].split())     # noqa: E731
        units = [(c, kw, call) for c, call in enumerate(step.calls or [])
                 for kw in [keyword_of(found, call.keyword)] if kw]
        for n, (c, kw, call) in enumerate(units):
            app = kw["app"]
            if app and app not in graphs:
                graphs[app] = crawl.graph(app, wait) if crawl else None
            g = graphs.get(app) if app else None
            ptype = page_type(kw, g, rules)
            if g and ptype:                                              # reveal
                for el in kw["elements"]:
                    revealers = (g["added"].get(ptype) or {}).get(el)
                    if not revealers or el in (g["initial"].get(ptype) or set()):
                        continue
                    (rkey, rname), count = max(revealers.items(), key=lambda kv: kv[1])
                    if rkey in {e for _, k2, _ in units[:n] for e in k2["elements"]}:
                        continue
                    cands = [k2 for k2 in found["by_file"][kw["file"]] if rkey in k2["elements"]]
                    add("reveal", "info", i, f"Step {i + 1} uses {el}, which appears after “{rname}”",
                        f"In the crawl of {app}, {el} was added to the {g['names'].get(ptype, ptype)} page by "
                        f"“{rname}” ({count} time(s)) and is not acted on from the page's first state"
                        + (f"; {cands[0]['name']} uses that control" if cands else
                           "; no keyword of this page uses that control yet"),
                        fix(i, c, cands[0]) if cands else None, key=f"{step.id}|{call.keyword}|{el}")
            if n + 1 >= len(units):
                continue
            c2, nxt, call2 = units[n + 1]
            if nxt["app"] != app or nxt["file"] == kw["file"]:
                continue
            ptype2 = page_type(nxt, g, rules)
            names = g["names"] if g else {}
            if g and ptype and ptype2 and ptype != ptype2 and ptype2 not in (g["edges"].get(ptype) or {}):
                path = route(g, ptype, ptype2)                           # continuity
                a, b = names.get(ptype, ptype), names.get(ptype2, ptype2)
                if path and len(path) > 2:
                    controls = g["edges"][ptype][path[1]]
                    keys = {ctl[0] for ctl in controls}
                    cands = [k2 for k2 in found["by_file"][kw["file"]] if keys & set(k2["elements"])]
                    add("continuity", "warn", i, f"No move from {a} to {b} in the crawl",
                        f"The crawl of {app} reaches {b} through " + " → ".join(names.get(p, p) for p in path[1:-1])
                        + f" (from {a} by “{controls[0][1]}”)" + (f"; {cands[0]['name']} uses that control" if cands else ""),
                        fix(i, c2, cands[0]) if cands else None, key=f"{step.id}|{call.keyword}|{call2.keyword}")
                elif not path:
                    add("continuity", "warn", i, f"No route from {a} to {b} in the crawl",
                        f"The crawl of {app} has no move from {a} to {b} within {MAX_HOPS} pages: a call may be "
                        f"missing between {call.keyword} and {call2.keyword}", key=f"{step.id}|{call.keyword}|{call2.keyword}")
            if not is_check(nxt) and \
                    not any(is_check(u[1]) for u in units[n + 1:] if u[1]["file"] == nxt["file"]):   # check
                checks = [k2 for k2 in found["by_file"][nxt["file"]] if is_check(k2)]
                if checks:
                    add("check", "info", i, f"Nothing checks the {names.get(ptype2) or Path(nxt['file']).stem} page",
                        f"In step {i + 1}, {call2.keyword} works on another page than {call.keyword}; the page has "
                        f"check keywords ({', '.join(k2['name'] for k2 in checks[:3])}) and none is used",
                        fix(i, c2, checks[0]), key=f"{step.id}|{call2.keyword}|check")

    dismissed = set(content.get("dismissed") or [])
    for message in out:
        message["dismissed"] = message["id"] in dismissed
    out.sort(key=lambda m: (m["dismissed"], m["step"] or 0, SEVERITY[m["severity"]]))
    preparing = sorted(a for a, g in graphs.items() if not g and crawl and crawl.graph_state(a))
    return {"validation": out,
            "checked": {"apps_with_crawl": sorted(a for a, g in graphs.items() if g), "apps_preparing": preparing,
                        "apps_without_crawl": sorted(a for a, g in graphs.items() if not g and a not in preparing)}}


def step_refs(content, ids):
    """{(step id, column): [indexes of the steps that take {{step id.column}}]}: every such reference in the
    scenario's steps (their data, arguments, variables, fixtures, conditions - any text)."""
    from e2e.refs import REF, parse
    out = defaultdict(list)
    for i, raw in enumerate(content.get("steps") or []):
        for text in _texts(raw):
            for match in REF.finditer(text):
                ref = parse(match.group(1), ids)
                if ref.kind == "step":
                    out[(ref.step, ref.column)].append(i)
    return out


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def renamed_messages(steps, frameworks, content):
    """
    The "values" messages: for each step whose test a build has renamed values of since (its application's publish
    record: handed_on.renames_of), the references and captures of the scenario that take one by its old name. How a
    scenario takes a value a built test hands on is its family's map (steps.handed_on): a {{step.column}} reference
    (column: the adapter's function giving the column of a label) and the step's own captures (capture: what a
    capture names, {keyword} or {variable}) - the same for every family that hands values on.
    A name that moved to another step of the test (NEW-253: renames_of's "moved") still resolves, to the other
    step's value: each reference and capture that takes it is in the message's "moved" ([{"name", "steps": [indexes],
    "from", "to"}]: the check before a run stops on each, an error) until a person confirms its Re-link, which takes
    every value of the step by its name now at once (a swap of two names never reads the wrong one in between) and
    keeps every move of the step's test confirmed in the scenario ("relinked": confirm keys, moved_key).
    """
    refs = step_refs(content, [s.id for s in steps])
    confirmed = set(content.get("relinked") or [])
    out = []
    for g, step in enumerate(steps):
        fw = frameworks.get(step.framework)
        rule = (fw.family.get("steps") or {}).get("handed_on") if fw is not None else None
        if step.disabled or not rule or not step.test:
            continue
        renames = _renames(fw, step.test)
        done = {kind: {n for n, m in renames["moved"][kind].items()
                       if moved_key(step, kind, n, m) in confirmed} for kind in renames["moved"]}
        renames = {"keyword": {o: n for o, n in renames["keyword"].items() if o not in done["keyword"]},
                   "variable": {o: n for o, n in renames["variable"].items() if o not in done["variable"]},
                   "moved": {kind: {n: m for n, m in found.items() if n not in done[kind]}
                             for kind, found in renames["moved"].items()}}
        names, takers, moved = {}, set(), []
        column = getattr(fw.adapter, rule["column"]) if rule.get("column") else None
        for old, new in renames["keyword"].items() if column else ():
            a, b = column(fw, old), column(fw, new)
            if a != b and refs.get((step.id, a)):
                names[a] = b
                takers |= set(refs[(step.id, a)])
        for name, move in renames["moved"]["keyword"].items() if column else ():
            a = column(fw, name)
            if refs.get((step.id, a)):
                takers |= set(refs[(step.id, a)])
                moved.append({"name": a, "steps": sorted(refs[(step.id, a)]), **move})
        captures = {c: [e, _recaptured(e, rule, renames)] for c, e in (step.capture or {}).items()
                    if isinstance(e, str) and _recaptured(e, rule, renames) != e}
        kind = "variable" if "{variable}" in rule["capture"] else "keyword"
        for name, move in renames["moved"][kind].items():
            taking = sorted(c for c, e in (step.capture or {}).items()
                            if isinstance(e, str) and _takes(e, rule, kind, name))
            if taking:
                takers.add(g)
                moved.append({"name": name, "steps": [g], "captures": taking, **move})
        if not names and not captures and not moved:
            continue
        # a Re-link settles every name of the step's test as it is now: its moves too (a value re-linked to a moved
        # name is the step's that has it now - never re-linked again to the step that had it)
        confirm = [moved_key(step, k, n, m) for k, found in renames["moved"].items() for n, m in found.items()]
        took = [f"{{{{{step.id}.{a}}}}} in step(s) {', '.join(str(t + 1) for t in sorted(refs[(step.id, a)]))}"
                for a in names] + [f"its capture {c} as {e[0]}" for c, e in captures.items()]
        now = [f"{a} is {b}" for a, b in names.items()] + [f"{e[0]} is {e[1]}" for e in captures.values()]
        went = [f"'{m['name']}' was the name of the value of the test's step {m['from']} and is step {m['to']}'s now "
                f"(taken in step(s) {', '.join(str(t + 1) for t in m['steps'])})" for m in moved]
        at = min(takers) if takers else g
        fix = {"giver": step.id, "names": names, "captures": captures, **({"confirm": confirm} if confirm else {})}
        message = {"id": sid("values", f"{step.id}|renamed|{sorted(names.items())}|{sorted(captures)}"
                                       + (f"|moved|{sorted(confirm)}" if confirm else "")),
                   "check": "values", "severity": "error", "step": at + 1,
                   "title": (f"Step {g + 1}'s test hands a value's name on from another of its steps now" if moved
                             else f"Step {g + 1}'s test hands its value(s) on under another name now"),
                   "evidence": " ".join(
                       ([f"the test of step {g + 1} ({Path(str(step.test)).name}) was built again and its value(s) "
                         f"have new names ({'; '.join(now)}); the scenario takes them by the old name: "
                         f"{'; '.join(took)}."] if now else []) +
                       ([f"A name moved between the steps of the test of step {g + 1}: {'; '.join(went)} - the run "
                         f"stops on it until you confirm the Re-link."] if moved else []) +
                       ["Re-link takes the names they have now"]),
                   "fix": {"step": g, "relink": fix}}
        if moved:
            message["moved"] = moved
        out.append(message)
    return out


def moved_key(step, kind, name, move):
    """What a confirmed Re-link of a moved name keeps in the scenario ("relinked"): the step, its test, the name and
    the steps it moved between - a later move of the name is asked about again."""
    return f"{step.id}|{step.test}|{kind}|{name}|{move.get('from')}>{move.get('to')}"


def _takes(expression, rule, kind, name):
    """True when a capture's expression takes the value by name (rule: the family's steps.handed_on)."""
    was = rule["capture"].replace("{" + kind + "}", name)
    return was in expression if rule.get("within") else expression.strip() == was


def _renames(fw, test):
    """The values a step's test file handed on under another name before ({"keyword": {old: now}, "variable": ...},
    handed_on.renames_of); empty when the file is outside its framework or has no publish record."""
    empty = {"keyword": {}, "variable": {}, "moved": {"keyword": {}, "variable": {}}}
    root = Path(fw.root).resolve()
    path = (root / str(test)).resolve()
    if root not in path.parents:
        return empty
    try:
        from qeip.frameworks import agent_module
        return agent_module("handed_on").renames_of(path, root)
    except (ImportError, OSError, ValueError):
        return empty


def _recaptured(expression, rule, renames):
    """A capture's expression with the name it takes a renamed value by written as the value's name now (rule: the
    family's steps.handed_on; "within": the name may be part of the expression, else it is the whole)."""
    kind = "variable" if "{variable}" in rule["capture"] else "keyword"
    for old, new in renames[kind].items():
        if _takes(expression, rule, kind, old):
            was, now = rule["capture"].replace("{" + kind + "}", old), rule["capture"].replace("{" + kind + "}", new)
            return expression.replace(was, now) if rule.get("within") else now
    return expression


def _renamed(value, giver, names, ids):
    """value with every {{giver.old}} in its texts written {{giver.new}} (names: {old: new})."""
    from e2e.refs import REF, parse
    if isinstance(value, str):
        def one(match):
            ref = parse(match.group(1), ids)
            if ref.kind == "step" and ref.step == giver and ref.column in names:
                return "{{" + f"{giver}.{names[ref.column]}" + "}}"
            return match.group(0)
        return REF.sub(one, value)
    if isinstance(value, dict):
        return {k: _renamed(v, giver, names, ids) for k, v in value.items()}
    if isinstance(value, list):
        return [_renamed(v, giver, names, ids) for v in value]
    return value


def with_fix(content, fix):
    """A copy of the scenario content with the fix's keyword call added to its keyword step, or (relink) the step's
    value moved from the column its test does not read to the one it reads, in the same place - with a giver (a value
    its build renamed, NEW-244), every {{giver.old}} of the scenario's steps written {{giver.new}} and the giver
    step's captures written as they name the value now, and the moved names it confirms kept ("relinked", NEW-253),
    nothing else."""
    content = copy.deepcopy(content)
    if (fix.get("relink") or {}).get("giver"):
        relink = fix["relink"]
        content["steps"] = _renamed(content.get("steps") or [], relink["giver"], relink.get("names") or {},
                                    [relink["giver"]])
        capture = content["steps"][fix["step"]].get("capture")
        for column, (old, new) in (relink.get("captures") or {}).items():
            if isinstance(capture, dict) and capture.get(column) == old:
                capture[column] = new
        if relink.get("confirm"):           # the moved names it took: confirmed by the person (NEW-253)
            content["relinked"] = sorted(set(content.get("relinked") or []) | set(relink["confirm"]))
        return content
    step = content["steps"][fix["step"]]
    if fix.get("relink"):
        old, new = fix["relink"]["from"], fix["relink"]["to"]
        data = step.get("data") or {}
        if old in data and new not in data:
            step["data"] = {(new if k == old else k): v for k, v in data.items()}
        return content
    if "keywords" not in step:
        first = {k: step.pop(k) for k in ("keyword", "args", "assign", "from") if k in step}
        step["keywords"] = [first] if first else []
    step["keywords"].insert(fix["at"], {"keyword": fix["call"]["keyword"], "args": list(fix["call"]["args"])})
    return content
