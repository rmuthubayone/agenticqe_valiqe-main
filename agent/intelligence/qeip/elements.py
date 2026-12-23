"""
Elements: what the crawl recorded and what the tests use (4.3.4 element
catalog, 4.4.4 locator health and self-healing). Both screens read this one
service, so an element in the catalog and a locator in the health list are
the same thing seen from two sides.

    test_locators()        every locator of the built tests (generated_test.parts.json),
                           with the steps that use it, the element the crawl
                           bound it to, its run results and the page-type
                           check of the build (run_report.json "template_check")
    health()               the locators with their issues (failing at run time,
                           ambiguous on pages of their type, not located, fragile)
    page_elements(...)     the elements of one crawled page (all its states), and
                           which test locators use them: "here" when a test step
                           was bound to this page, else only the same selector
                           (a locator of another page)
    site_elements(...)     the elements of every crawled page of a crawl, the same
                           element (role, name, best selector) once with the pages
                           that have it (a header, a footer, a menu)
    proposals(key)         other selectors of the same element (recorded by the
                           crawl), each counted on every crawled page of the
                           locator's page type (template_check.check_locators)
    check_selector(key, s) a selector typed by a person, counted the same way
    approve / revert       write a selector (a proposed one, or a person's own with manual=True) where the
                           framework keeps the locator, through the one locator editor (selfheal's locator store editor; where a
                           framework keeps its locators is selfheal's locator_stores.json); kept in
                           data/by_project/<project>/locator_fixes.json (the older data/locator_fixes.json is
                           moved there once, each record to the project that owns its application) and written
                           again after every build (reapply)

The value the screen shows and assesses is the one the framework runs, read from the published file; a value a
person wrote there by hand is marked, and Approve asks before it replaces it (Revert puts it back).

Nothing here changes a test case or the crawl. An approved selector replaces the locator's value in the published
file only; a later build that chooses a different selector itself supersedes the fix.
"""

import json
import re
import statistics

from qeip import job_result
import threading
import time
from pathlib import Path

from qeip.commands import load_pipeline_module
from qeip.config import read_json, write_json
from qeip.db import not_null, qualified
from qeip.element_types import element_type
from qeip.projects import BY_PROJECT, DEFAULT, AppRecords, job_project
from qeip.requests_first import Way

PARTS_FILE = "generated_test.parts.json"
FIXES_FILE = "locator_fixes.json"
REPORT_FILE = "run_report.json"
FRAGILE = re.compile(r"^xpath=|^/")     # an XPath is fragile whole; positions: qe_common.POSITION_SELECTOR_PATTERNS
FRAGILE_KINDS = {"css-path", "xpath"}
# A run failure names the locator: Browser library "waiting for locator('...')".
LOCATOR_FAILURE = re.compile(r"locator|strict mode|element is not|not visible|not found|timeout", re.I)
NAMED_LOCATOR = re.compile(r"locator\('(.+?)'\)")
ROLE_SELECTOR = re.compile(r'^role=(\w+)\[name="(.*)"s?\]$')
ICON_CHARS = re.compile("[\ue000-\uf8ff]")   # an icon font's glyphs in an element's name (shown as boxes)
SHIFT_MIN_COMMON = 5    # elements a scrolled state shares with the unscrolled one to place its boxes
MAX_SITE_PAGES = 5      # page names listed with a site-wide element
MAX_CANDIDATES = 8
MAX_SELECTOR = 1000
SEVERITY = ["failing", "ambiguous", "not_located", "data_template", "fragile"]
LOCATOR_CATEGORY = "Locator broken"     # the triage category of a step that could not find or use its element
LEDGER_NARROW_MAX = 3000                # screens with more tests read the project's run steps unnarrowed
LEDGER_ROWS = 100000                    # run steps read once per screen
ISSUE_LABEL = {"failing": "Fails at run time", "ambiguous": "Not unique on its page type",
               "not_located": "Not located at build", "data_template": "Data template fits nothing",
               "fragile": "Fragile selector", "no_evidence": "No evidence"}


HISTORY_SHOWN = 3     # distinct jobs shown per locator
# Worst first: the one result a job is shown with when its steps differ (NOT BUILT and NOT RUN stay distinct).
RESULT_WORST = ["ERROR", "TIMEOUT", "FAIL", "NOT_BUILT", "NOT_RUN", "SKIP", "PASS"]


def collapse_history(rows, limit=20):
    """One entry per job (its worst result, the tests it ran), newest job first; the screen shows HISTORY_SHOWN."""
    jobs = {}
    for r in sorted(rows, key=lambda r: r["recorded_at"], reverse=True):
        result = str(r["result"]).strip().upper().replace(" ", "_")
        rank = RESULT_WORST.index(result) if result in RESULT_WORST else len(RESULT_WORST)
        cur = jobs.get(r["job_id"])
        if cur is None:
            jobs[r["job_id"]] = {"job": r["job_id"], "test": r["test"], "result": result, "at": r["recorded_at"], "tests": [r["test"]], "_rank": rank}
        else:
            if r["test"] not in cur["tests"]:
                cur["tests"].append(r["test"])
            if rank < cur["_rank"]:
                cur.update(result=result, test=r["test"], _rank=rank)
    out = sorted(jobs.values(), key=lambda j: j["at"], reverse=True)[:limit]
    for j in out:
        del j["_rank"]
    return out


class HandEdited(ValueError):
    """The published file holds a value a person wrote by hand: Approve asks before it replaces it."""

    def __init__(self, running):
        super().__init__({"selector": "the published file has a selector written by hand"})
        self.running = running


class Elements:
    def __init__(self, paths, commands, store=None, app_data=None, triage=None):
        self.paths = paths
        self.triage = triage          # classifies a failed run step (the triage rules); built on first use when not given
        self.commands = commands
        self.store = store
        self.app_data = app_data      # finds an application's latest crawl wherever it lives
        self.records = AppRecords(paths.data)     # the platform files them by project (SEC-50)
        self._scan_cache = {}
        self._page_cache = {}
        self._model_locks = {}
        self._locks_guard = threading.Lock()
        self._fix_lock = threading.RLock()
        self.framework_row = None    # the platform sets it: the project's framework (Platform.publish_target)
        from qeip.built_tests import BuiltTests
        self.built = BuiltTests(paths)   # the platform's shared one: where the project's framework is (NEW-151)
        self.unwritten = {}      # the last reapply's fixes that could not be written: {key: why}

    # ---------------- pipeline modules ----------------

    def _qe(self):
        return load_pipeline_module(self.paths.src / "qe_common.py")

    def _fragile(self, selector):
        """An XPath, or a selector by position (nth=, :nth-child, XPath [n]): shared with the build (qe_common)."""
        return bool(FRAGILE.search(selector or "")) or self._qe().is_position_selector(selector)

    def _visibility(self):
        return load_pipeline_module(self.paths.src / "element_visibility.py")

    def _template_check(self):
        return load_pipeline_module(self.paths.src / "template_check.py")

    def _scan(self, path):
        path = Path(path)
        if not path.is_absolute():
            path = self.paths.agent / path if not (self.paths.repo / path).exists() else self.paths.repo / path
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return {}
        cached = self._scan_cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        data = read_json(path, {}) or {}
        if len(self._scan_cache) > 64:
            self._scan_cache.clear()
        self._scan_cache[path] = (stamp, data)
        return data

    # ---------------- test locators ----------------

    def test_locators(self):
        """{key: locator} - key "<page>::<NAME>", the published resource and its variable."""
        out = {}
        for t in self.commands.test_cases():
            folder = self.paths.generated / t["name"]
            parts = read_json(folder / PARTS_FILE, None)
            if not isinstance(parts, dict):
                continue
            report = read_json(folder / REPORT_FILE, {}) or {}
            at = (folder / REPORT_FILE).stat().st_mtime if (folder / REPORT_FILE).exists() else 0
            keywords = parts.get("keywords") or []
            report_steps = {s.get("step"): s for s in report.get("steps") or [] if isinstance(s, dict)}
            # The crawl route numbers steps as written (the report's "label"); the report and the
            # suite count expected-result checks too.
            states = {str(s.get("step")): s for s in report.get("step_states") or [] if isinstance(s, dict)}
            bindings = {str(b.get("step")): b for b in report.get("crawl_bindings") or [] if isinstance(b, dict)}
            checks = report.get("template_check") or {}
            for loc in parts.get("locators") or []:
                name, selector = loc.get("name"), loc.get("selector") or ""
                variable = "${%s}" % name
                using = [k for k in keywords if any(variable in line for line in k.get("lines") or [])]
                page = using[0].get("page") if using else (loc.get("pages") or [""])[0]
                key = f"{page}::{name}"
                rec = out.get(key)
                if rec is None or at > rec["_at"]:
                    # The latest build of any test sharing the page decides the selector.
                    rec = out[key] = {"key": key, "page": page, "name": name, "selector": selector,
                                      "fallbacks": loc.get("fallbacks") or [], "pages": loc.get("pages") or [],
                                      "template": selector and "${" in selector, "check": checks.get(name),
                                      "tests": [], "uses": [], "_at": at,
                                      **({"uses": rec["uses"], "tests": rec["tests"]} if rec else {})}
                kw_names = {k["name"] for k in using}
                if t["name"] not in rec["tests"]:
                    rec["tests"].append(t["name"])
                for step in parts.get("steps") or []:
                    if step.get("keyword") not in kw_names:
                        continue
                    n = step.get("step")
                    rs = report_steps.get(n) or {}
                    label = str(rs.get("label") or n)
                    st, bound = states.get(label) or {}, bindings.get(label) or {}
                    rec["uses"].append({"test": t["name"], "step": n, "label": rs.get("label") or n,
                                        "keyword": step.get("keyword"), "element": rs.get("element"),
                                        "crawl_page": rs.get("page") or st.get("label"),
                                        "locate": rs.get("status"), "run": rs.get("run"),
                                        "message": rs.get("run_message") or "",
                                        "scan": bound.get("scan") or st.get("element_scan") or st.get("scan"),
                                        "at": at})
        for rec in out.values():
            rec.pop("_at", None)
        return out

    def _element_kind(self):
        """agent/src/element_kind.py: the crawler's own name for what an element is (button, link, textbox ...)."""
        return load_pipeline_module(self.paths.src / "element_kind.py").element_kind

    def _stable(self):
        """agent/src/stable_selectors.py: stable selectors derived from a scan for an element with only fragile ones."""
        return load_pipeline_module(self.paths.src / "stable_selectors.py")

    def _bound_element(self, rec):
        """(element entry, scan path) the locator was chosen from: a scan of a step using it
        holding the selector (else the step's bound element key)."""
        for use in rec["uses"]:
            if not use.get("scan"):
                continue
            scan = self._scan(use["scan"])
            fallback = None
            role, name = _role_name(rec["selector"])
            for entry in scan.get("elements") or []:
                el = entry.get("element") or {}
                if any(isinstance(s, dict) and s.get("selector") == rec["selector"] for s in el.get("selectors") or []):
                    return entry, use["scan"]
                if use.get("element") and entry.get("key") == use["element"]:
                    fallback = entry
                elif (fallback is None and role and el.get("role") == role
                      and " ".join(str(el.get("accessibleName") or "").lower().split()) == name):
                    fallback = entry
            if fallback is not None:
                return fallback, use["scan"]
        return None, None

    def _kind(self, rec, entry):
        if entry is None:
            return None
        for s in (entry.get("element") or {}).get("selectors") or []:
            if isinstance(s, dict) and s.get("selector") == rec["selector"]:
                return s.get("kind")
        return None

    # ---------------- health (4.4.4) ----------------

    def _ledger(self, tests=None, app=None):
        """{(test case, step name): rows} of the recorded run steps (every run kind and framework) of the tests given,
        newest first: one query for the whole screen (the history column and the failing check read it). A framework
        run's test id resolves to its test case (run_history.case_of), a step is known by its keyword and by its text.
        The request's project's jobs only; with none chosen, the project that owns the application, else Default."""
        out = {}
        if self.store is None:
            return out
        from qeip.playwright_results import SEPARATOR
        from qeip.projects import request_project
        from qeip.run_history import case_of
        project = request_project(getattr(self.records, "projects", None), app)
        names = sorted({t for t in tests or ()})
        where = {"result": not_null()}
        if names and len(names) <= LEDGER_NARROW_MAX:
            where["test"] = qualified(names, ["::", SEPARATOR])
        for r in self.store.job_rows("step_outcomes", project, where, order="recorded_at desc", limit=LEDGER_ROWS):
            case = case_of(r["test"])
            for name in {r["keyword"], r.get("step_text")} - {None, ""}:
                out.setdefault((case, name), []).append(r)
        return out

    def _locator_failure(self, row):
        """True when a failed step row is about the element not being found or used (the triage rules' category)."""
        if self.triage is None:
            from qeip.triage import Triage
            self.triage = Triage(self.paths)
        try:
            items = self.triage.items_from_steps([row])
            return bool(items) and (self.triage.classify(items) or [{}])[0].get("category") == LOCATOR_CATEGORY
        except re.error:         # a rules file edited by hand with a bad pattern: the step is not blamed on its element
            return False

    def _job_kind(self, job_id):
        found = self.store.get_job(job_id) if self.store is not None and job_id else None
        return (found or {}).get("kind")

    def _latest_runs(self, rec, ledger):
        """{(test, keyword): (at, failed, message, job, label)}: the latest run of each step using the locator -
        the build's own run and every later run in the ledger, by recorded time. A failure counts when it is about
        the element (not another locator of the step)."""
        latest = {}

        def note(key, at, failed, message, job, label):
            old = latest.get(key)
            if old is None or (at, failed) >= (old[0], old[1]):
                latest[key] = (at, failed, message, job, label)

        def label_of(key, row):
            """The label of the occurrence the row ran (a keyword used twice in a test), else the first."""
            mine = [u for u in rec["uses"] if (u["test"], u["keyword"]) == key]
            at = str(row.get("step_no")), str((row.get("detail") or {}).get("label"))
            return next((u["label"] for u in mine if str(u["step"]) == at[0] or str(u["label"]) == at[1]), mine[0]["label"])

        for use in rec["uses"]:
            key = (use["test"], use["keyword"])
            named = NAMED_LOCATOR.findall(use["message"])
            about = not named or rec["selector"] in named
            if use.get("run") in ("PASS", "FAIL"):
                note(key, use["at"], use["run"] == "FAIL" and about and bool(named or LOCATOR_FAILURE.search(use["message"])),
                     use["message"], None, use["label"])
            for row in ledger.get(key, ()):
                result = str(row["result"]).strip().upper()
                if result == "PASS":
                    note(key, row["recorded_at"], False, "", row["job_id"], label_of(key, row))
                elif result in job_result.FAILED_RUNS:
                    message = row.get("message") or ""
                    named = NAMED_LOCATOR.findall(message)
                    failed = (not named or rec["selector"] in named) and self._locator_failure(row)
                    note(key, row["recorded_at"], failed, message, row["job_id"], label_of(key, row))
        return latest

    @staticmethod
    def _tests_of(rec):
        """The tests whose runs tell about a locator: its tests, else those of the steps using it."""
        return rec.get("tests") or list(dict.fromkeys(u["test"] for u in rec.get("uses") or []))

    def assess(self, rec, ledger=None, app=None):
        issues = []
        ledger = self._ledger(self._tests_of(rec), app) if ledger is None else ledger
        for (test, keyword), (at, failed, message, job, label) in self._latest_runs(rec, ledger).items():
            if not failed:
                continue
            issue = {"kind": "failing", "detail": f"{test} step {label}: {message[:300]}"}
            if job:       # a run after the build: which run and when
                issue.update(job=job, job_kind=self._job_kind(job), detail=issue["detail"] + f" (run {job}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(at))})")
            issues.append(issue)
        check = rec.get("check") or {}
        if check.get("ambiguous"):
            issues.append({"kind": "ambiguous", "detail": f"matches several elements on {len(check['ambiguous'])} of "
                                                          f"{check['scans']} scans of page type {check.get('type')!r} "
                                                          f"(e.g. {check['ambiguous'][0]})"})
        if rec["template"] and check and check.get("scans") and not check.get("values"):
            issues.append({"kind": "data_template", "detail": f"fits no element on the {check['scans']} scans of its page type"})
        for use in rec["uses"]:
            if use.get("locate") == "NO_MATCH":
                issues.append({"kind": "not_located", "detail": f"{use['test']} step {use['label']}: NO_MATCH at build"})
        entry, _ = self._bound_element(rec)
        kind = self._kind(rec, entry)
        rec["kind"] = kind
        # what the crawled element is, in plain words (the catalog's Kind column); None: no crawl recorded the element
        rec["element_type"] = element_type((entry or {}).get("element"), self._element_kind())
        if kind in FRAGILE_KINDS or self._fragile(rec["selector"]):
            issues.append({"kind": "fragile", "detail": f"{kind or 'position-based'} selector: breaks when the page layout changes"})
        rec["issues"] = issues
        rec["status"] = (min((i["kind"] for i in issues), key=SEVERITY.index) if issues
                         else "healthy" if rec.get("evidence") else "no_evidence")
        return rec

    def latest_crawl(self, app):
        """{id, folder, at} of the application's latest crawl, wherever its output lives; None for none."""
        if not app or self.app_data is None:
            return None
        try:
            src = self.app_data.source(app)
        except KeyError:
            return None
        return {"id": src["id"], "folder": src["folder"], "at": src["at"]} if src else None

    def apply_evidence(self, recs, crawl=None):
        """What each locator was checked against: the application's latest crawl (its page-type check is
        recomputed there), else the build's own check, else a run result; none: no evidence (not healthy)."""
        checks = {}
        if crawl and recs:
            try:
                checks, _ = self._template_check().check_locators(
                    [{"name": r["key"], "selector": r["selector"], "pages": r["pages"]} for r in recs], crawl["folder"])
            except (OSError, ValueError):
                checks = {}
        for rec in recs:
            found = checks.get(rec["key"])
            if found and found.get("scans"):
                rec["check"] = found
                rec["evidence"] = {"source": "crawl", "crawl": crawl["id"], "at": crawl["at"]}
            elif (rec.get("check") or {}).get("scans"):
                rec["evidence"] = {"source": "build", "crawl": None, "at": None}
            elif any(u.get("run") for u in rec["uses"]):
                rec["evidence"] = {"source": "run", "crawl": None, "at": None}
            else:
                rec["evidence"] = None

    def health(self, names=None, app=None):
        """names: the locators the selected application's tests use; None: every test's. app: its latest
        crawl is the evidence (named in "crawl")."""
        recs = [rec for rec in self.test_locators().values() if names is None or set(rec["tests"]) & set(names)]
        fixes = self._fixes()
        listed = {}
        for rec in recs:
            self.show_running(rec, fixes.get(rec["key"]), listed)
        crawl = self.latest_crawl(app)
        self.apply_evidence(recs, crawl)
        ledger = self._ledger({t for rec in recs for t in rec["tests"]}, app)   # one query for every locator's runs
        locators = [self.assess(rec, ledger) for rec in recs]
        for rec in locators:
            rec["fix"] = fixes.get(rec["key"])
            rec["history"] = self.history(rec, ledger)
        counts = {}
        for rec in locators:
            counts[rec["status"]] = counts.get(rec["status"], 0) + 1
        order = SEVERITY + ["no_evidence", "healthy"]
        locators.sort(key=lambda r: (order.index(r["status"]), r["page"], r["name"]))
        return {"locators": locators, "counts": counts, "labels": ISSUE_LABEL, "fixes": [fixes[r["key"]] for r in locators if r["key"] in fixes],
                "crawl": {"id": crawl["id"], "at": crawl["at"]} if crawl else None}

    def show_running(self, rec, fix=None, listed=None):
        """Make the record the locator the framework runs: its selector is the value in the published file (the
        build's own in build_selector); hand_edited when a person wrote it there (not the build's, not an approved
        fix). A file that cannot be read leaves the build's value and says why in running_error."""
        rec["build_selector"] = rec["selector"]
        rec["hand_edited"], rec["running_error"] = False, None
        if rec["template"]:
            return rec
        try:
            running = self._edit().read(self._place(rec, listed))
        except ValueError as exc:
            rec["running_error"] = _reason(exc)
            return rec
        if running != rec["selector"]:
            rec["selector"] = running
            rec["hand_edited"] = not fix or running != fix["selector"]
        return rec

    def history(self, rec, ledger=None, app=None):
        """Run results of the steps using the locator in the request's project's jobs, newest first (outcome
        ledger; SEC-46). ledger: _ledger(), read once for the screen."""
        ledger = self._ledger(self._tests_of(rec), app) if ledger is None else ledger
        rows = []
        for key in {(u["test"], u["keyword"]) for u in rec["uses"]}:
            rows += ledger.get(key, [])[:200]
        return collapse_history(rows)

    # ---------------- proposals ----------------

    def proposals(self, key, app=None):
        rec = self.test_locators().get(key)
        if rec is None:
            raise KeyError(key)
        crawl = self.latest_crawl(app)
        self.show_running(rec, self._fixes().get(key))
        self.apply_evidence([rec], crawl)
        self.assess(rec, app=app)
        folder = crawl["folder"] if crawl else self.commands.scans_dir()
        entry, scan = self._bound_element(rec)
        result = {"locator": rec, "element": _describe(entry), "scan": scan, "candidates": [], "note": None}
        if rec["template"]:
            result["note"] = ("A data template (its value comes from the test data when the test runs): it has no "
                              "fixed selector to set here.")
            return result
        if entry is None:
            result["note"] = "The element this locator was chosen from is not in the crawl any more: re-crawl its page."
            return result
        qe = self._qe()
        seen = {rec["selector"]}
        candidates = []
        for s in (entry.get("element") or {}).get("selectors") or []:
            if not isinstance(s, dict) or s.get("selector") in seen:
                continue
            rank = qe.selector_kind_rank(s)
            if rank is None:
                continue
            seen.add(s["selector"])
            candidates.append({"selector": s["selector"], "kind": s.get("kind"), "rank": rank, "source": "element"})
        scan_elements = (self._scan(scan) or {}).get("elements") or [] if scan else []
        for s in self._stable().derived_for(entry, scan_elements):
            if s["selector"] not in seen:
                seen.add(s["selector"])
                candidates.append({"selector": s["selector"], "kind": s["kind"], "rank": qe.selector_kind_rank(s),
                                   "source": "checked on the page" if s.get("live") else "derived from the scan"})
        for f in rec["fallbacks"]:
            if f not in seen:
                seen.add(f)
                candidates.append({"selector": f, "kind": "fallback", "rank": len(qe.SELECTOR_KIND_PRIORITY),
                                   "source": "build fallback"})
        candidates.sort(key=lambda c: c["rank"])
        candidates = candidates[:MAX_CANDIDATES]
        checks, _ = self._template_check().check_locators(
            [{"name": "current", "selector": rec["selector"], "pages": rec["pages"]}] +
            [{"name": f"c{i}", "selector": c["selector"], "pages": rec["pages"]} for i, c in enumerate(candidates)],
            folder)
        result["current"] = _counts(checks.get("current"))
        for i, c in enumerate(candidates):
            c.update(_counts(checks.get(f"c{i}")))
        cur = result["current"]
        for c in candidates:
            c["fragile"] = c["kind"] in FRAGILE_KINDS or bool(self._fragile(c["selector"]))
            c["better"] = (c["ambiguous"] == 0 and not c["fragile"]
                           and (c["unique"] > cur["unique"] or cur["ambiguous"] > 0
                                or (c["unique"] == cur["unique"] and rec["status"] not in ("healthy", "no_evidence"))))
        candidates.sort(key=lambda c: (c["ambiguous"], c["fragile"], -c["unique"], c["rank"]))
        result["candidates"] = candidates
        result["recommended"] = next((c["selector"] for c in candidates if c["better"]), None)
        if cur["scans"] > 1 and cur["unique"] <= 1 and not result["recommended"]:
            result["note"] = (f"The element is on {cur['unique']} of {cur['scans']} crawled pages of its type: an item "
                              f"that differs per page (a product, a size), not a fixed control. No selector heals that: "
                              f"mark the value as data in the test step (||value||) so the build makes a template.")
        return result

    def _manual_locator(self, key, selector):
        """(locator, selector) of a selector typed by a person, or KeyError / ValueError."""
        rec = self.test_locators().get(key)
        if rec is None:
            raise KeyError(key)
        if rec["template"]:
            raise ValueError({"selector": "data templates are not changed here"})
        selector = selector.strip() if isinstance(selector, str) else ""
        if not selector or len(selector) > MAX_SELECTOR or len(selector.splitlines()) > 1:
            raise ValueError({"selector": f"one line, 1 to {MAX_SELECTOR} characters"})
        return rec, selector

    def check_selector(self, key, selector):
        """A person's selector counted on every crawled page of the locator's page type, like a proposal."""
        rec, selector = self._manual_locator(key, selector)
        checks, _ = self._template_check().check_locators(
            [{"name": "manual", "selector": selector, "pages": rec["pages"]}], self.commands.scans_dir())
        counts = _counts(checks.get("manual"))
        counts.update(selector=selector, fragile=bool(self._fragile(selector)))
        return counts

    # ---------------- a step's element, chosen in a build review (ARC-54) ----------------

    def step_elements(self, test):
        """The steps of the test's latest build that act on an element: [{"step", "keyword", "element", "key",
        "name", "selector", "template"}], in step order - the locator each step uses (test_locators)."""
        found = []
        for rec in self.test_locators().values():
            for use in rec["uses"]:
                if use["test"] == test:
                    found.append({"step": str(use["label"]), "keyword": use.get("keyword"), "element": use.get("element"),
                                  "key": rec["key"], "name": rec["name"], "selector": rec["selector"],
                                  "template": bool(rec["template"])})
        found.sort(key=lambda s: (len(s["step"]), s["step"], s["name"]))
        return found

    def _step_locator(self, test, step, key=None):
        """(locator, the use of it by that step) or KeyError: the step does not exist or acts on no element. key: the
        locator, when the step uses several."""
        step = str(step)
        found = [(rec, use) for rec in self.test_locators().values() for use in rec["uses"]
                 if use["test"] == test and str(use["label"]) == step and (key is None or rec["key"] == key)]
        if len(found) != 1:
            if len(found) > 1:
                raise ValueError({"key": "the step acts on several elements: which one"})
            raise KeyError(step)
        return found[0]

    def step_choices(self, test, step, key=None, app=None):
        """What a person can choose for the step's element: {"step", "key", "name", "current", "candidates",
        "note"} - the candidates are the locator's proposals (proposals: the selectors the build found for the
        element, those derived from its scan, its fallbacks), each counted on the crawled pages."""
        rec, _ = self._step_locator(test, step, key)
        found = self.proposals(rec["key"], app)
        return {"step": str(step), "key": rec["key"], "name": rec["name"], "current": rec["selector"],
                "candidates": found.get("candidates") or [], "note": found.get("note"),
                "recommended": found.get("recommended")}

    def _model_lock(self, test):
        """One lock per test: two choices for the same build's output are made one after the other."""
        with self._locks_guard:
            return self._model_locks.setdefault(test, threading.Lock())

    @staticmethod
    def _put_back(model, name, chosen, was):
        """Only this locator's selector goes back (the file is read again: another choice made since stays)."""
        parts = read_json(model, None)
        locator = next((loc for loc in (parts or {}).get("locators") or [] if loc.get("name") == name), None)
        if locator is not None and locator.get("selector") == chosen:
            locator["selector"] = was
            write_json(model, parts)

    def choose_for_step(self, test, step, selector, key=None, app=None, build=None, publish=None, expect=None,
                        learn_app=None, learn_project=None):
        """
        A person chose another element for a step of a build: a selector from its candidates or typed. The selector
        is written into the build's test model (its locators), which the shared publish engine writes the framework's
        files from, under the test's lock; expect: the selector the person saw - another one there now (someone chose
        meanwhile) refuses the choice. publish(choice) then publishes it: it returns true when the publish waits for
        an approval (the choice is learned when it starts, learn_choice) and raises when it cannot start (only this
        locator's selector is put back, nothing is learned). The choice is kept as a provisional "locate"
        correction for that step only (learning_store.record_chosen_element, via "build review"), in learn_app: the
        application the build was given (commands.job_app; else the rule over app) of learn_project, the build's
        project (projects.job_project; else the request's). Returns {"step",
        "key", "name", "was", "now", "manual", "waiting"}: manual - the selector was typed, not one of the candidates.
        KeyError: no such step or locator; ValueError: not a selector, a data template, or changed meanwhile.
        """
        rec, use = self._step_locator(test, step, key)
        rec, selector = self._manual_locator(rec["key"], selector)
        offered = {c["selector"] for c in self.proposals(rec["key"], app).get("candidates") or []}
        model = self.paths.generated / test / PARTS_FILE
        with self._model_lock(test):
            parts = read_json(model, None)
            locator = next((loc for loc in (parts or {}).get("locators") or [] if loc.get("name") == rec["name"]), None)
            if locator is None:
                raise KeyError(rec["name"])
            was = locator.get("selector") or ""
            if expect is not None and expect != was:
                raise ValueError({"selector": f"this element was changed while you were choosing (it is now {was}): "
                                              f"look again and choose once more"})
            locator["selector"] = selector
            write_json(model, parts)
            label = str(use.get("label") or use.get("step"))
            choice = {"test": test, "label": label, "keyword": use.get("keyword") or rec["name"], "was": was,
                      "now": selector, "build": build,
                      "app": learn_app if learn_app is not None else self._framework_app(app),
                      "project": learn_project if learn_project is not None else self._request_project(),
                      "place": {"kind": "locator", "key": rec["key"], "name": rec["name"], "step": label}}
            try:
                waiting = bool(publish(choice)) if publish is not None else False
            except Exception:
                self._put_back(model, rec["name"], selector, was)
                raise
            if not waiting:
                self.learn_choice(choice)
        return {"step": label, "key": rec["key"], "name": rec["name"], "was": was, "now": selector,
                "manual": selector not in offered, "waiting": waiting}

    def learn_choice(self, choice):
        """The choice kept as a provisional correction: when its publish started (or, for one that waited for an
        approval, when it was approved and started). Never fails a review edit."""
        try:
            self._learning().record_chosen_element(
                choice["test"], choice["label"], choice["keyword"], choice["was"], choice["now"], "build review",
                reason="a person chose another element for the step in the build review", build=choice.get("build"),
                place=choice["place"], app=choice.get("app") or "", project=job_project(choice))
        except Exception:      # noqa: BLE001 - learning never stops a review edit
            pass

    # ---------------- fixes ----------------

    @property
    def fixes_file(self):
        """The request's project's approved selectors: its own file, else the older one when it is its own."""
        return self.records.file("", FIXES_FILE, None)

    def _fixes_out(self):
        return self.records.folder("", None) / FIXES_FILE

    def _app_of(self, fix, by_app):
        """The application a fix's tests belong to ("" when none is known)."""
        tests = set(fix.get("tests") or [])
        return next((app for app, names in by_app.items() if app and tests & set(names)), "")

    def move_older_fixes(self):
        """Once: the fixes of the older data/locator_fixes.json (every project's, kept together) go to each project
        by the application their tests belong to (records of an unknown application stay in the Default project),
        never over a fix the project already has; the older file is kept as locator_fixes.json.moved. Nothing to do
        without projects, and while no project is chosen (sign-in off: the older file is the one in use)."""
        older = self.paths.data / FIXES_FILE
        if self.records.projects is None or self.records.project() is None or not older.is_file():
            return
        with self._fix_lock:
            raw = read_json(older, {}) or {}
            if not older.is_file() or not isinstance(raw, dict):
                return
            try:
                by_app = self.app_data.tests_by_app() if self.app_data is not None else {}
            except Exception:      # noqa: BLE001 - an unknown application is the Default project's
                by_app = {}
            by_app = by_app if isinstance(by_app, dict) else {}
            owners = {}
            for key, fix in raw.items():
                if isinstance(fix, dict):
                    owner = self.records.projects.legacy_owner(self._app_of(fix, by_app)) or DEFAULT
                    owners.setdefault(owner, {})[key] = fix
            for owner, items in owners.items():
                target = self.records.data / BY_PROJECT / owner / FIXES_FILE
                have = read_json(target, {}) or {}
                write_json(target, {**items, **(have if isinstance(have, dict) else {})})
            older.replace(older.with_name(FIXES_FILE + ".moved"))

    def _fixes(self):
        self.move_older_fixes()
        raw = read_json(self.fixes_file, {}) or {}
        return raw if isinstance(raw, dict) else {}

    def resource_file(self, page):
        """The page's resource file in the request's project's framework (built_tests, NEW-182: never the
        installation's publish folder): the publish engine's own name for the page, so a page named with '&', '.' or
        '/' has one too. None: no framework chosen, or one that keeps no page resources."""
        place = self._framework_place()
        return place.page_resource(page) if place is not None else None

    def _framework_place(self):
        """The Place (built_tests) of the framework the project is registered with - the same record _target reads."""
        return self.built.framework_place(self.framework_row() if self.framework_row else None)

    def _edit(self):
        """selfheal's locator store editor (selfheal.editors.locator_store): the one editor of a locator's value,
        whatever the framework (selfheal's locator_stores.json says where the framework keeps it). Required on the
        server: ValueError {"selfheal": why} when it is not installed (NEW-83)."""
        return self.commands.selfheal_editor()

    def _place(self, rec, listed=None):
        """Where the locator is written in the published files (ValueError {"locator": why} when not found)."""
        target = self._target()            # no framework chosen: the plain message, before any folder is looked at
        camel = load_pipeline_module(self.paths.src / "framework_publisher.py").camel      # the publisher's own key
        return self._edit().find(self._root(), self.resource_file(rec["page"]) or "", rec["name"], target,
                                 camel(rec["name"]), rec["page"], rec.get("build_selector", rec["selector"]), listed)

    def _root(self):
        """The request's project's framework folder (built_tests, NEW-151); None without one (never the installation's
        publish folder, NEW-182)."""
        place = self._framework_place()
        return place.root if place is not None else None

    def _target(self):
        """The map of the framework the project is registered with (its framework row's target; a Robot
        framework's is the Robot map), as a build's request carries it. None chosen: the plain message - there
        is no default framework."""
        from qeip.commands import NO_FRAMEWORK
        row = (self.framework_row() if self.framework_row else None) or {}
        from qeip.built_tests import framework_target
        target = framework_target(row.get("kind"), row.get("target"))
        if not row.get("kind") or not target:
            raise ValueError({"locator": NO_FRAMEWORK})
        return target

    def _write(self, place, value):
        """The one write of a locator's value, automatic (no backup: VALIQE's own Approve, Save and Revert): a file the
        publish engine wrote stays its own (record_edit), a file a person edited does not."""
        record_edit = load_pipeline_module(self.paths.src / "publish_engine.py").record_edit
        guarded = load_pipeline_module(self.paths.src / "framework_writes.py").guarded     # NEW-283: whole or put back
        root = self._root()
        return self._edit().write(place, value, None,
                                  lambda path, change: record_edit(root, path, lambda: guarded([path], change)))["was"]

    def approve(self, key, selector, manual=False, replace_hand_edit=False):
        """Write a selector for a locator: one of its proposals, or (manual) any selector a person typed. A value a
        person wrote by hand in the published file is replaced only with replace_hand_edit (HandEdited otherwise)."""
        if manual:
            rec, selector = self._manual_locator(key, selector)
        else:
            if not isinstance(selector, str) or not selector.strip():
                raise ValueError({"selector": "a selector"})
            rec = self.test_locators().get(key)
            if rec is None:
                raise KeyError(key)
            if rec["template"]:
                raise ValueError({"selector": "data templates are not changed here"})
            allowed = {c["selector"] for c in self.proposals(key)["candidates"]}
            if selector not in allowed:
                raise ValueError({"selector": "not one of the proposed selectors"})
        with self._fix_lock:
            fixes = self._fixes()
            before = fixes.get(key)
            place = self._place(rec)
            running = self._edit().read(place)
            hand = running not in (rec["selector"], before["selector"] if before else None)
            if hand and not replace_hand_edit:
                raise HandEdited(running)
            self._write(place, selector)
            fixes[key] = {"key": key, "page": rec["page"], "name": rec["name"], "selector": selector,
                          "was": rec["selector"] if not before else before["was"], "tests": rec["tests"],
                          "before": running if hand or not before else before.get("before", before["was"]),
                          "hand_edit_replaced": hand or bool(before and before.get("hand_edit_replaced")),
                          "manual": bool(manual), "approved_at": time.time()}
            write_json(self._fixes_out(), fixes)
        self._learn_choice(rec, running, selector, manual)
        return before, fixes[key]

    def _learning(self):
        """agent/src/learning_store.py: the corrections people make, kept to be verified by a passing step (ARC-54)."""
        return load_pipeline_module(self.paths.src / "learning_store.py")

    def _learn_choice(self, rec, was, selector, manual):
        """A person chose another selector for a locator: each step that uses it keeps a provisional correction
        (learning_store.record_chosen_element), verified when that step passes in a later run with it in place.
        Never fails the approval."""
        try:
            learning = self._learning()
            for use in rec.get("uses") or []:
                label = str(use.get("label") or use.get("step"))
                learning.record_chosen_element(
                    use["test"], label, use.get("keyword") or rec["name"], was, selector, "locator health",
                    reason="a person " + ("typed" if manual else "chose") + " another selector in the locator health list",
                    place={"kind": "locator", "key": rec["key"], "name": rec["name"], "step": label},
                    app=self._test_app(use["test"]), project=self._request_project())
        except Exception:      # noqa: BLE001 - learning never stops an approval
            pass

    @staticmethod
    def _request_project():
        """The project a person's choice made in this request is learned in (projects.job_project over the request's
        project: none chosen - Default, as a job started then)."""
        from qeip.projects import current
        return job_project({"project": current()})

    def _framework_app(self, app):
        """The application a build of app is given (commands.framework_app); "" when app is not known."""
        return self.commands.framework_app_of(app) if app and self.commands is not None else ""

    def _test_app(self, test):
        """The application a test's learning records are kept under: the one its builds are given for the application
        the test belongs to (app_data.tests_by_app); "" when that is not known - the record is then shown to none."""
        try:
            by_app = self.app_data.tests_by_app() if self.app_data is not None else {}
        except Exception:      # noqa: BLE001 - an unknown application: the record is shown to none
            by_app = {}
        return self._framework_app(self._app_of({"tests": [test]}, by_app if isinstance(by_app, dict) else {}))

    def revert(self, key):
        """Put back what the fix replaced: the build's value, or the person's own that Approve replaced. It never
        reports success when nothing changed: a file rebuilt or edited since the fix, or one that cannot be written,
        is a plain failure (ValueError {"locator": why}) and the fix record is kept."""
        with self._fix_lock:
            fixes = self._fixes()
            fix = fixes.get(key)
            if fix is None:
                raise KeyError(key)
            rec = self.test_locators().get(key) or {"page": fix["page"], "name": fix["name"], "selector": fix["was"]}
            try:
                place = self._place(rec)
                running = self._edit().read(place)
                if running != fix["selector"]:
                    raise ValueError({"locator": "the published file has changed since the fix (it holds "
                                                 f"'{running}'): nothing was reverted, change it by hand if needed"})
                self._write(place, fix.get("before", fix["was"]))
            except ValueError as exc:
                raise ValueError({"locator": _reason(exc) or "nothing was reverted"})
            fixes.pop(key)
            write_json(self._fixes_out(), fixes)
        try:        # a person undid the choice: it is never shown and never verified (learning_store.reject)
            learning = self._learning()
            project, by_app = self._request_project(), {}
            for rid, r in learning.records().items():   # this list's choice: the scope _learn_choice wrote it in
                if (r.get("place") or {}).get("key") == key and r.get("by") == "person":
                    by_app.setdefault(self._test_app(r.get("test")), []).append(rid)
            for app, ids in by_app.items():             # reject acts only on that scope's records, never another's
                learning.reject(ids, "the locator fix was reverted in the locator health list", app=app,
                                project=project)
        except Exception:      # noqa: BLE001
            pass
        return fix

    def reapply(self):
        """After a build: approved selectors back into the rebuilt files. (applied, superseded, unwritten): a build
        that chose another selector than the one the fix replaced supersedes the fix (dropped); a fix whose file
        could not be written, or that a person has edited since, stays and is listed in unwritten with why
        (self.unwritten)."""
        applied, dropped, unwritten, self.unwritten = [], [], [], {}
        with self._fix_lock:
            fixes = self._fixes()
            if not fixes:
                return applied, dropped, unwritten
            current = self.test_locators()
            for key, fix in list(fixes.items()):
                rec = current.get(key)
                if rec is None or rec["selector"] not in (fix["was"], fix["selector"]):
                    dropped.append(key)
                    fixes.pop(key)
                    continue
                try:
                    place = self._place(rec)
                    running = self._edit().read(place)
                    if running == fix["selector"]:
                        applied.append(key)
                    elif running == rec["selector"]:
                        self._write(place, fix["selector"])
                        applied.append(key)
                    else:
                        unwritten.append(key)
                        self.unwritten[key] = "edited by hand since the build: kept as it is"
                except (OSError, ValueError) as exc:
                    unwritten.append(key)
                    self.unwritten[key] = _reason(exc)
            if dropped:
                write_json(self._fixes_out(), fixes)
        return applied, dropped, unwritten

    # ---------------- element catalog (4.3.4) ----------------

    def _in_folder(self, scan, folder):
        """Whether a step's bound scan (a path as the build wrote it) is one of this page folder's."""
        if not scan:
            return False
        path = Path(scan)
        if not path.is_absolute():
            path = self.paths.repo / path if (self.paths.repo / path).exists() else self.paths.agent / path
        try:
            return Path(folder).resolve() in path.resolve().parents
        except OSError:
            return False

    def _page_items(self, folder):
        """
        (report, scans, items) of one crawled page folder: its elements of
        every state merged by the recorder's element key, without test use.
        Each item has its selectors, its visibility (the most visible class the
        crawler measured over the states, scans/<n>.visibility.json; a crawl
        without them: element_visibility.guess from its largest size and what
        the crawler's actions on it did) and a box on a state's full-page screenshot: the scan's rect is the window's at
        scan time, so a scrolled state's rects are moved by the scroll, found
        from the elements it shares with the page's unscrolled state. Cached
        until the folder's states, report, transitions or a scan file changes.
        """
        stamp = tuple(path.stat().st_mtime for path in
                      [folder / "states.json", folder / "crawl_report.json", folder / "transitions.json",
                       *(folder / "scans").glob("*.scan.json"), *(folder / "scans").glob("*.visibility.json")]
                      if path.exists())
        cached = self._page_cache.get(folder)
        if cached and cached[0] == stamp:
            return cached[1]
        states = read_json(folder / "states.json", []) or []
        states = [st for st in states if isinstance(st, dict)] if isinstance(states, list) else []
        report = read_json(folder / "crawl_report.json", {}) or {}
        acted = {}
        for t in read_json(folder / "transitions.json", []) or []:
            key = isinstance(t, dict) and (t.get("action") or {}).get("element_key")
            if key:
                acted.setdefault(key, set()).add(t.get("status"))
        qe = self._qe()
        vis = self._visibility()
        scans = [(st.get("n"), folder / st["scan"], st.get("screenshot")) for st in states if st.get("scan")]
        if not scans:
            scans = [(None, path, None) for path in sorted((folder / "scans").glob("*.scan.json"))]
        merged, base = {}, None
        for n, path, shot in scans:
            entries = [e for e in (read_json(path, {}) or {}).get("elements") or [] if isinstance(e, dict)]
            measured = (read_json(path.with_name(path.name.replace(".scan.json", ".visibility.json")), {})
                        or {}).get("elements") or {}
            rects = {}
            for entry in entries:
                r = (entry.get("element") or {}).get("rect") or {}
                if entry.get("key") and r.get("width") and r.get("height"):
                    rects[entry["key"]] = r
            shift = None
            if rects and base is None and min(r.get("y", 0) for r in rects.values()) >= -1:
                base, shift = rects, 0
            elif base is not None:
                diffs = [base[k].get("y", 0) - r.get("y", 0) for k, r in rects.items()
                         if k in base and base[k].get("x") == r.get("x")]
                if len(diffs) >= SHIFT_MIN_COMMON:
                    shift = statistics.median(diffs)
            for entry in entries:
                el = entry.get("element") or {}
                key = entry.get("key") or el.get("cssPath")
                if not key:
                    continue
                item = merged.get(key)
                selectors = [x for x in el.get("selectors") or [] if isinstance(x, dict)]
                if item is None:
                    best = qe.choose_stable_selector(selectors)
                    best_kind = next((x.get("kind") for x in selectors if x.get("selector") == best), None)
                    role, tag = el.get("role"), el.get("tag")
                    item = merged[key] = {
                        "key": key, "role": role, "tag": tag,
                        "name": " ".join(ICON_CHARS.sub("", str(el.get("accessibleName") or el.get("text")
                                                                  or el.get("title") or "")).split()),
                        "best": best, "best_kind": best_kind,
                        "fragile": not best or best_kind in FRAGILE_KINDS or bool(self._fragile(best or "")),
                        "control": vis.is_control(el),
                        "unique_selectors": sum(1 for x in selectors if x.get("unique") is not False),
                        "selectors": len(selectors), "rendering": entry.get("renderingType") or el.get("renderingType"),
                        "reason": el.get("renderingReason"),
                        "section": (el.get("section") or {}).get("role"), "states": [],
                        "_selectors": set(), "_w": None, "_h": None, "_el": el, "_measured": [], "box": None}
                item["_selectors"].update(x.get("selector") for x in selectors if x.get("selector"))
                if isinstance(measured.get(key), dict):
                    item["_measured"].append(measured[key].get("class"))
                if n is not None and n not in item["states"]:
                    item["states"].append(n)
                r = el.get("rect")
                if isinstance(r, dict):
                    item["_w"] = max(item["_w"] or 0, r.get("width") or 0)
                    item["_h"] = max(item["_h"] or 0, r.get("height") or 0)
                    if (item["box"] is None and shot and shift is not None
                            and r.get("width") and r.get("height") and r.get("y", 0) + shift >= 0):
                        item["box"] = {"state": n, "shot": self.paths.rel(folder / shot).replace("\\", "/"),
                                       "x": round(r.get("x", 0)), "y": round(r.get("y", 0) + shift),
                                       "w": round(r["width"]), "h": round(r["height"])}
        for key, item in merged.items():
            item["visibility"] = (vis.most_visible(item["_measured"])
                                  or vis.guess(item.pop("_el"), item["_w"], item["_h"], acted.get(key, ())))
            item.pop("_el", None)               # the scan's whole element: not kept in the cache
            item["measured"] = bool(item["_measured"])
            item["unseen"] = item["visibility"] in vis.HIDDEN
        result = (report, scans, list(merged.values()))
        if len(self._page_cache) > 400:
            self._page_cache.clear()
        self._page_cache[folder] = (stamp, result)
        return result

    @staticmethod
    def _public(item, **extra):
        return dict({k: v for k, v in item.items() if not k.startswith("_")}, **extra)

    def _by_selector(self):
        by_selector = {}
        for rec in self.test_locators().values():
            by_selector.setdefault(rec["selector"], []).append(rec)
        return by_selector

    def page_elements(self, folder_path):
        """
        Elements of one crawled page (every state), merged by the recorder's
        element key. A test locator with one of an element's selectors uses
        it "here" when a step using the locator was bound to this page (its
        crawl label, now or before a rename, or a scan of this folder);
        otherwise it is a locator of another page that happens to have the
        same selector. An element no person sees (a helper, screen-reader
        text: element_visibility.HIDDEN) that no test uses is "hidden" (the
        screen leaves it out until asked).
        """
        folder = Path(folder_path)
        report, scans, raw = self._page_items(folder)
        label = report.get("label") or ""
        prefix = label[:-len(folder.name)] if label.endswith(folder.name) else ""
        labels = {x for x in (label, folder.name, report.get("crawl_name"),
                              prefix + str(report.get("crawl_name") or "")) if x}
        by_selector = self._by_selector()
        items = []
        for raw_item in raw:
            used_by = []
            for selector in sorted(raw_item["_selectors"]):
                for rec in by_selector.get(selector, []):
                    here = any(u.get("crawl_page") in labels or self._in_folder(u.get("scan"), folder)
                               for u in rec["uses"])
                    mark = {"key": rec["key"], "page": rec["page"], "name": rec["name"],
                            "tests": rec["tests"], "here": here}
                    if mark not in used_by:
                        used_by.append(mark)
            used_by.sort(key=lambda m: not m["here"])
            item = self._public(raw_item, used_by=used_by, used_here=any(m["here"] for m in used_by))
            item["hidden"] = item["unseen"] and not used_by
            items.append(item)
        items.sort(key=lambda i: (not i["used_here"], not i["used_by"], i["fragile"], i["role"] or "", i["name"]))
        shown = [i for i in items if not i["hidden"]]
        summary = {"elements": len(shown), "hidden": len(items) - len(shown),
                   "used": sum(1 for i in items if i["used_here"]),
                   "same_selector_elsewhere": sum(1 for i in items if i["used_by"] and not i["used_here"]),
                   "fragile": sum(1 for i in shown if i["fragile"]),
                   "fragile_controls": sum(1 for i in shown if i["fragile"] and i["control"]),
                   "fragile_content": sum(1 for i in shown if i["fragile"] and not i["control"]),
                   "no_unique_selector": sum(1 for i in shown if not i["unique_selectors"]),
                   "states": len(scans)}
        tests = sorted({t for i in items for m in i["used_by"] for t in m["tests"]})
        return {"summary": summary, "elements": items, "tests": tests,
                "display_name": report.get("display_name") or None,
                "roles": sorted({i["role"] or i["tag"] or "" for i in items} - {""})}

    def warm(self, roots):
        """Read the crawls' page scans ahead (site_elements), so the first Across pages view is quick."""
        for root in roots:
            try:
                self.site_elements(root)
            except Exception as exc:              # a broken crawl folder must not stop the others
                if self.store is not None:
                    self.store.event("catalog_failed", f"element catalog of {Path(root).name}: {exc}", severity="warn")

    def site_elements(self, root):
        """
        Every crawled page folder under root (a crawl's output folder), its
        elements grouped by (role, name, best selector): an element shared by
        several pages (a header link, a footer, a menu) is listed once with
        its pages. Tiny elements are left out; test locators are matched by
        any selector the element has on any of its pages.
        """
        root = Path(root)
        groups = {}
        pages = 0
        way = Way()
        for folder in sorted(x for x in root.iterdir() if x.is_dir() and (x / "states.json").exists()):
            way()                      # a request being answered goes first (NEW-198: the warm-up after a start)
            report, _, raw = self._page_items(folder)
            pages += bool(raw)              # a failed page (no scan) is not one an element could be on
            page = {"folder": folder.name, "name": report.get("display_name") or folder.name}
            for item in raw:
                if item["unseen"] or not item["best"]:
                    continue
                mark = (item["role"] or item["tag"] or "", item["name"], item["best"])
                group = groups.get(mark)
                if group is None:
                    group = groups[mark] = self._public(item, pages=[], _selectors=set())
                    for drop in ("key", "states", "box", "section", "rendering", "reason", "visibility", "unseen"):
                        group.pop(drop, None)
                group["_selectors"] |= item["_selectors"]
                if page not in group["pages"]:
                    group["pages"].append(page)
        by_selector = self._by_selector()
        items = []
        for group in groups.values():
            used_by = []
            for selector in sorted(group.pop("_selectors")):
                for rec in by_selector.get(selector, []):
                    mark = {"key": rec["key"], "page": rec["page"], "name": rec["name"], "tests": rec["tests"]}
                    if mark not in used_by:
                        used_by.append(mark)
            group["used_by"] = used_by
            group["page_count"] = len(group["pages"])
            group["pages"] = group["pages"][:MAX_SITE_PAGES]
            items.append(group)
        items.sort(key=lambda i: (-i["page_count"], not i["used_by"], i["role"] or "", i["name"]))
        shared = [i for i in items if i["page_count"] > 1]
        summary = {"pages": pages, "elements": len(items), "shared": len(shared),
                   "on_every_page": sum(1 for i in items if i["page_count"] == pages and pages > 1),
                   "used": sum(1 for i in items if i["used_by"]),
                   "fragile_controls": sum(1 for i in shared if i["fragile"] and i["control"])}
        tests = sorted({t for i in items for m in i["used_by"] for t in m["tests"]})
        return {"summary": summary, "elements": items, "tests": tests,
                "roles": sorted({i["role"] or i["tag"] or "" for i in items} - {""})}


def _role_name(selector):
    """(role, lower-case name) of an exact role selector role=link[name="X"s], else (None, None)."""
    match = ROLE_SELECTOR.match(selector or "")
    return (match.group(1), " ".join(match.group(2).lower().split())) if match else (None, None)


def _counts(check):
    check = check or {}
    return {"unique": check.get("unique", 0), "ambiguous": len(check.get("ambiguous") or []),
            "absent": check.get("absent", 0), "scans": check.get("scans", 0), "type": check.get("type")}


def _reason(exc):
    """The words of an editor's error: its error dict's "locator" reason, else the dict's single value (the editor's
    own {"selfheal": why} for a server without self-healing), else the text; never the word None."""
    why = exc.args[0] if exc.args else ""
    if isinstance(why, dict):
        value = why.get("locator") or next((v for v in why.values() if v), "")
        return str(value)
    return str(why) if why else str(exc)


def _describe(entry):
    if entry is None:
        return None
    el = entry.get("element") or {}
    return {"key": entry.get("key"), "role": el.get("role"), "tag": el.get("tag"),
            "name": el.get("accessibleName") or el.get("text") or "", "section": (el.get("section") or {}).get("role"),
            "nearby": el.get("nearbyText")}
