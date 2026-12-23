"""
Element catalog (4.3.4), locator health and self-healing (4.4.4) and the
upload column mapping (4.4.9), on a throwaway mini repository with the real
pipeline code (agent/src, read only) copied in and a three-page fake crawl.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import base64
import json
import shutil
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock
from pathlib import Path

import helpers
from qeip.agent_config import AgentConfig
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.config import Settings
from qeip.elements import Elements
from qeip.testcases import TestCases

REAL_AGENT = Path(__file__).resolve().parents[2]


def element(fragile_unique=True):
    return {"key": "save", "element": {"tag": "button", "role": "button", "accessibleName": "Save", "selectors": [
        {"selector": "div > button", "kind": "css-path", "unique": fragile_unique},
        {"selector": "role=button[name=\"Save\"s]", "kind": "role", "unique": True},
        {"selector": "#save", "kind": "id", "unique": True}]}}


def use_framework(elements, paths, kind="robot", target=None):
    """The framework the project is registered with, as its framework row (Platform.publish_target) says."""
    elements.framework_row = lambda: {"name": "fw", "root": str(paths.output), "active": True, "kind": kind,
                                      "target": target}


def make_repo(paths):
    shutil.copytree(REAL_AGENT / "src", paths.src, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("reference_reader.py", "reference_pages.py"):
        target = paths.agent / "reference" / "reader" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL_AGENT / "reference" / "reader" / name, target)
    crawl = paths.agent / "input" / "pages" / "demo"
    helpers.write(crawl / "page_types.json", {"T1": {"name": "Shop"}})
    for page, unique in (("p1", True), ("p2", False), ("p3", True)):
        helpers.write(crawl / page / "crawl_report.json", {"page_type": "T1", "label": f"demo_{page}"})
        helpers.write(crawl / page / "scans" / "1.scan.json", {"elements": [element(unique), {
            "key": "logo", "element": {"tag": "img", "role": "img", "accessibleName": "Logo",
                                       "selectors": [{"selector": "img.logo", "kind": "class", "unique": True}]}}]})
        helpers.write(crawl / page / "states.json", [{"n": 1, "scan": "scans/1.scan.json"}])
    gen = paths.generated / "t1"
    helpers.write(gen / "generated_test.parts.json", {
        "locators": [{"name": "SAVE_BUTTON", "selector": "div > button", "pages": ["Shop"], "fallbacks": []}],
        "keywords": [{"name": "Click Save", "page": "Shop", "lines": ["    Click As User    ${SAVE_BUTTON}"]}],
        "steps": [{"step": 1, "keyword": "Click Save"}]})
    helpers.write(gen / "run_report.json", {
        "steps": [{"step": 1, "label": "1", "element": "save", "status": "MATCH", "run": "PASS"}],
        "step_states": [{"step": 1, "element_scan": "input/pages/demo/p1/scans/1.scan.json"}],
        "template_check": {"SAVE_BUTTON": {"type": "T1", "pages": 3, "scans": 3, "unique": 2,
                                           "ambiguous": ["p2/1.scan.json"], "absent": 0}}})
    helpers.write(paths.output / "pages" / "Shop.resource",
                  "*** Variables ***\n${SAVE_BUTTON}    div > button\n\n*** Keywords ***\nClick Save\n"
                  "    Click As User    ${SAVE_BUTTON}\n")
    cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
    el = Elements(paths, cb)
    use_framework(el, paths)
    return el, cb




def setUpModule():
    """Locators are read and written through self-healing's editor: with only the marker fixture (no real checkout
    of the self-healing repository found, helpers.py) there is nothing to test here."""
    if not helpers.real_selfheal():
        raise unittest.SkipTest("needs a real self-healing checkout with its locator store editor (SELFHEAL_REPO)")


class ApproveRevertKeepTheEvidenceTests(unittest.TestCase):
    """LOC-A: the health list an approve or a revert returns still names the application's latest crawl."""

    def test_approve_and_revert_redraw_with_the_crawl_evidence(self):
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        with helpers.temp_repo() as paths:
            make_repo(paths)
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            platform = Platform(paths, start_threads=False)
            use_framework(platform.elements, paths)
            router = Router()
            register_routes(router, platform)
            server = make_server(router, paths.ui, port=0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            crawl = paths.agent / "input" / "pages" / "demo"
            platform.elements.app_data = mock.Mock(source=lambda app, source_id=None: (
                {"id": "crawl/demo", "folder": crawl, "at": 1700000000.0} if app == "demo" else None))

            def post(path, body):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json", "X-Requested-With": "test"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read())

            try:
                with mock.patch.object(platform.app_data, "tests_by_app", return_value={"demo": ["t1"]}):
                    after = post("/api/elements/fixes?app=demo", {"key": "Shop::SAVE_BUTTON", "selector": "#save"})
                    self.assertEqual(after["crawl"], {"id": "crawl/demo", "at": 1700000000.0})
                    self.assertEqual(after["locators"][0]["evidence"]["source"], "crawl")
                    back = post("/api/elements/fixes/revert?app=demo", {"key": "Shop::SAVE_BUTTON"})
                    self.assertEqual(back["crawl"]["id"], "crawl/demo")
                    self.assertEqual(back["locators"][0]["evidence"]["source"], "crawl")
            finally:
                server.shutdown()
                server.server_close()
                platform.close()


class LocatorChoiceLearnedTests(unittest.TestCase):
    """ARC-54 (b): a selector a person chooses in the locator health list is kept as a provisional correction per step
    that uses the locator, verified by that step passing with it in place, rejected when the fix is reverted."""

    def test_a_chosen_selector_is_learned_verified_by_its_step_and_rejected_on_revert(self):
        import os
        import sys
        import tempfile
        sys.path.insert(0, str(REAL_AGENT / "src"))
        import supervisor
        with (helpers.temp_repo() as paths, tempfile.TemporaryDirectory() as store,
              mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store})):
            el, _ = make_repo(paths)
            from qeip.commands import load_pipeline_module     # learning_store from the real agent/src, not the copy
            el._learning = lambda: load_pipeline_module(REAL_AGENT / "src" / "learning_store.py")
            learning = el._learning()
            el.approve("Shop::SAVE_BUTTON", "#save")
            (rid, record), = learning.records().items()
            self.assertEqual((record["status"], record["by"], record["stage"], record["test"]),
                             ("provisional", "person", "locate", "t1"))
            self.assertEqual((record["answer"], record["corrected"]), ({"locator": "div > button"}, {"locator": "#save"}))
            self.assertEqual(record["place"], {"kind": "locator", "key": "Shop::SAVE_BUTTON", "name": "SAVE_BUTTON",
                                               "step": "1"})
            out = paths.generated / "t1"
            proof = {"build": "b", "run": "live"}
            # The test was not built again: the choice is not in its outputs, so the step's pass proves nothing.
            # The build's scope: the test's application is not known here (""), its job's project is Default.
            scope = {"app": "", "project": "default"}
            self.assertEqual(supervisor.verify_fixes(out, proof, step_results={"1": "PASS"}, folder=store, **scope), [])
            parts = json.loads((out / "generated_test.parts.json").read_text(encoding="utf-8"))
            parts["locators"][0]["selector"] = "#save"                     # the rebuild applied the fix
            helpers.write(out / "generated_test.parts.json", json.dumps(parts))
            self.assertEqual(supervisor.verify_fixes(out, proof, step_results={"1": "FAIL"}, folder=store, **scope), [])
            self.assertEqual(supervisor.verify_fixes(out, proof, step_results={"1": "PASS"}, folder=store,
                                                     app="", project="team"), [], "NEW-322: another project's run")
            self.assertEqual(supervisor.verify_fixes(out, proof, step_results={"1": "PASS"}, folder=store, **scope), [rid])
            self.assertEqual(learning.records()[rid]["status"], "verified")
            el.revert("Shop::SAVE_BUTTON")
            self.assertEqual(learning.records()[rid]["status"], "rejected")
            self.assertIsNone(record.get("app"), "NEW-322: the test's application is not known: kept, shown to none")

    def test_a_chosen_selector_is_learned_in_the_application_of_its_test(self):
        """NEW-322: the choice is kept under the application a build of the test's application is given (its
        --framework APP), and shown to that application's prompts only."""
        import os
        import tempfile
        with (helpers.temp_repo() as paths, tempfile.TemporaryDirectory() as store,
              mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store})):
            el, cb = make_repo(paths)
            from qeip.commands import load_pipeline_module
            learning = load_pipeline_module(REAL_AGENT / "src" / "learning_store.py")
            el._learning = lambda: learning
            el.app_data = mock.Mock(tests_by_app=lambda: {"demo": ["t1"], "other": ["t2"]},
                                    source=lambda app, source_id=None: None)
            el.approve("Shop::SAVE_BUTTON", "#save")
            (rid, record), = learning.records().items()
            self.assertEqual(record["app"], cb.framework_app_of("demo"))     # the settings' Framework application
            self.assertTrue(record["app"])
            self.assertEqual(record["project"], "default", "no project chosen: Default's, as a job started then")
            learning.verify([rid], {"build": "b"}, app=record["app"], project="default")
            with mock.patch.multiple(learning, LEARNING="on", MEANING="off"):
                self.assertEqual([r["id"] for r in learning.examples("locate", "Click Save", app=record["app"],
                                                                     project="default")], [rid])
                self.assertEqual(learning.examples("locate", "Click Save", app="other", project="default"), [])
                # review of NEW-322: another project with the same application name is not shown it
                self.assertEqual(learning.examples("locate", "Click Save", app=record["app"], project="team"), [])
                self.assertEqual(learning.examples("locate", "Click Save", app=record["app"], project=""), [])
            # a choice made in a project's request is learned in that project
            from qeip.auth import PROJECT
            mark = PROJECT.set("team")
            try:
                el.approve("Shop::SAVE_BUTTON", "css=.save-team", True)
            finally:
                PROJECT.reset(mark)
            (team,) = [r for r in learning.records().values() if r["corrected"] == {"locator": "css=.save-team"}]
            self.assertEqual((team["project"], team["app"]), ("team", record["app"]))
            # second review of NEW-322: a revert in one project rejects only that project's choice of the same place
            mark = PROJECT.set("team")
            try:
                el.revert("Shop::SAVE_BUTTON")
            finally:
                PROJECT.reset(mark)
            known = learning.records()
            self.assertEqual((known[team["id"]]["status"], known[rid]["status"]), ("rejected", "verified"))


class BuildReviewChoosesElementTests(unittest.TestCase):
    """ARC-54 (2a): in a build's review a person chooses another element for a step - one of the build's candidates or
    a selector typed - it is written into that build's output, the test is published again through the shared publish
    engine (a publish-only build of that test), the choice is learned for that step and audited."""

    def setUp(self):
        import os
        import tempfile
        from qeip.api import Platform, register_routes
        from qeip.commands import load_pipeline_module
        from qeip.web import Router, make_server
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        self._store = tempfile.TemporaryDirectory()
        self.addCleanup(self._store.cleanup)
        env = mock.patch.dict(os.environ, {"QE_LEARNING_DIR": self._store.name})
        env.start()
        self.addCleanup(env.stop)
        make_repo(self.paths)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.platform = Platform(self.paths, start_threads=False)
        use_framework(self.platform.elements, self.paths)
        self.addCleanup(self.platform.close)
        router = Router()
        register_routes(router, self.platform)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        crawl = self.paths.agent / "input" / "pages" / "demo"
        self.platform.elements.app_data = mock.Mock(source=lambda app, source_id=None: (
            {"id": "crawl/demo", "folder": crawl, "at": 1700000000.0} if app == "demo" else None))
        self.learning = load_pipeline_module(REAL_AGENT / "src" / "learning_store.py")
        self.platform.elements._learning = lambda: self.learning
        self.job = self.platform.store.create_job("build", app="demo", title="Build", params={"tests": ["t1"]})
        self.platform.store.update_job(self.job, status="DONE", summary={"tests": [{"test": "t1"}]})
        self.published = mock.patch.object(self.platform, "build_again", return_value=[77])
        self.again = self.published.start()
        self.addCleanup(self.published.stop)
        self.model = self.paths.generated / "t1" / "generated_test.parts.json"

    def call(self, path, body=None, job=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path.replace("JOB", str(job or self.job)), data=data,
                                     method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json", "X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")

    def selector(self):
        return json.loads(self.model.read_text(encoding="utf-8"))["locators"][0]["selector"]

    def choose(self, selector, **more):
        return self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "1", "selector": selector, **more})

    def test_the_steps_and_their_candidates_are_listed(self):
        status, steps = self.call("/api/build/JOB/elements?test=t1")
        self.assertEqual(status, 200)
        self.assertEqual([(s["step"], s["name"], s["selector"]) for s in steps["steps"]],
                         [("1", "SAVE_BUTTON", "div > button")])
        status, found = self.call("/api/build/JOB/elements?test=t1&step=1&key=Shop::SAVE_BUTTON")
        self.assertEqual(status, 200)
        self.assertIn("#save", [c["selector"] for c in found["candidates"]])

    def test_a_candidate_is_written_published_learned_and_audited(self):
        status, done = self.choose("#save")
        self.assertEqual(status, 200, done)
        self.assertEqual((done["was"], done["now"], done["manual"], done["jobs"]), ("div > button", "#save", False, [77]))
        self.assertEqual(self.selector(), "#save")
        self.again.assert_called_once_with(self.job, "publish", tests=["t1"], end_at="publish",
                                           learn_choice=mock.ANY)
        (record,) = self.learning.records().values()
        self.assertEqual((record["by"], record["stage"], record["test"], record["status"]),
                         ("person", "locate", "t1", "provisional"))
        self.assertEqual((record["answer"], record["corrected"]), ({"locator": "div > button"}, {"locator": "#save"}))
        self.assertEqual(record["place"]["step"], "1")
        self.assertEqual(record["build"], self.job)
        audit = self.platform.store.rows("audit", {"action": "build_element_chosen"})
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["after"]["selector"], "#save")
        # the interaction with the locator health list: it shows the chosen selector, and a fix there still works
        # (the publish is mocked: until it has written the file, the screen shows what the framework still runs)
        self.assertEqual(self.platform.elements.health(["t1"], "demo")["locators"][0]["selector"], "div > button")
        resource = self.paths.output / "pages" / "Shop.resource"
        resource.write_text(resource.read_text(encoding="utf-8").replace("div > button", "\\#save"), encoding="utf-8")
        health = self.platform.elements.health(["t1"], "demo")["locators"][0]
        self.assertEqual((health["selector"], health["hand_edited"]), ("#save", False))
        self.platform.elements.approve("Shop::SAVE_BUTTON", "css=.other", True)
        self.assertEqual(self.platform.elements.health(["t1"], "demo")["fixes"][0]["selector"], "css=.other")

    def test_a_typed_selector_is_learned_as_typed(self):
        status, done = self.choose("css=.my-save")
        self.assertEqual((status, done["manual"], self.selector()), (200, True, "css=.my-save"))

    def test_the_verified_choice_is_shown_to_the_locate_stage(self):
        self.choose("#save")
        (rid, record), = self.learning.records().items()
        self.assertTrue(self.learning.in_place(record, json.loads(self.model.read_text(encoding="utf-8"))))
        self.learning.verify([rid], {"build": "b", "run": "live"}, app=record["app"], project=record["project"])
        # NEW-322: learned in the application the build was given (its --framework APP), shown to it only
        from qeip.commands import job_app
        self.assertEqual(record["app"], job_app(self.platform.store.get_job(self.job)))
        self.assertEqual(record["app"], "demo")
        self.assertEqual(record["project"], "default", "the build's project (one started with none chosen: Default)")
        with mock.patch.multiple(self.learning, MEANING="off"):
            self.assertIn("#save", self.learning.prompt_block("locate", [{"description": "Click Save"}], app="demo",
                                                              project="default"))
            for app, project in (("other", "default"), ("", "default"), ("demo", "beta"), ("demo", "")):
                self.assertEqual(self.learning.prompt_block("locate", [{"description": "Click Save"}], app=app,
                                                            project=project), "", (app, project))

    def test_the_choice_is_learned_in_the_application_the_build_was_given(self):
        """NEW-322: a build given another framework application (the project's Framework application setting)
        learns the choice there, not under the project's application name."""
        job = self.platform.store.create_job("build", app="demo", title="Build",
                                             params={"tests": ["t1"], "framework_app": "Shop"})
        self.platform.store.update_job(job, status="DONE", summary={"tests": [{"test": "t1"}]})
        status, done = self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "1", "selector": "#save"},
                                 job=job)
        self.assertEqual(status, 200, done)
        (record,) = self.learning.records().values()
        self.assertEqual(record["app"], "Shop")

    def test_the_choice_is_learned_in_the_project_of_the_build(self):
        """Review of NEW-322: projects that share the agent's folders share one learning store, and the one
        installation-wide Framework application setting can give their builds the same application: the choice keeps
        the build's project beside it, and a job of every project is given its project to learn in and be shown."""
        from qeip.auth import PROJECT
        mark = PROJECT.set("beta")
        try:
            job = self.platform.store.create_job("build", app="demo", title="Build", params={"tests": ["t1"]})
            self.assertEqual(self.platform._project_env()["QE_LEARNING_PROJECT"], "beta")
        finally:
            PROJECT.reset(mark)
        self.assertEqual(self.platform._project_env()["QE_LEARNING_PROJECT"], "default", "none chosen: Default")
        self.assertEqual(self.learning.PROJECT_ENV, "QE_LEARNING_PROJECT")
        self.platform.store.update_job(job, status="DONE", summary={"tests": [{"test": "t1"}]})
        status, done = self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "1", "selector": "#save"},
                                 job=job)
        self.assertEqual(status, 200, done)
        (record,) = self.learning.records().values()
        self.assertEqual((record["project"], record["app"]), ("beta", "demo"))

    def test_a_publish_that_cannot_start_puts_the_build_back_and_learns_nothing(self):
        self.again.side_effect = ValueError({"job": "no framework chosen"})
        status, body = self.choose("#save")
        self.assertEqual(status, 400, body)
        self.assertEqual(self.selector(), "div > button")
        self.assertEqual(self.learning.records(), {})

    def test_a_selector_with_markup_is_text_and_nothing_else(self):
        markup = "css=<img src=x onerror=alert(1)>"
        status, done = self.choose(markup)
        self.assertEqual((status, done["now"], self.selector()), (200, markup, markup))
        audit = self.platform.store.rows("audit", {"action": "build_element_chosen"})
        self.assertEqual(audit[0]["after"]["selector"], markup)       # kept as text; the screen shows it escaped
        source = (REAL_AGENT / "intelligence" / "ui" / "js" / "views" / "buildreview.js").read_text(encoding="utf-8")
        for shown in ("<code>${esc(s.selector)}</code>", "<code>${esc(x.selector)}</code>", "<code>${esc(c.current)}</code>"):
            self.assertIn(shown, source)

    def test_a_selector_that_is_not_one_line_or_is_empty_or_too_long_is_refused(self):
        for bad in ("a" + chr(10) + "b", "", "   ", "x" * 1001, None, 7):
            with self.subTest(bad=bad):
                status, _ = self.choose(bad)
                self.assertEqual(status, 400)
        self.assertEqual(self.selector(), "div > button")
        self.assertEqual(self.learning.records(), {})
        self.again.assert_not_called()

    def test_a_step_that_does_not_exist_or_a_test_the_build_did_not_build_is_refused(self):
        refused = [{"test": "t1", "step": "9", "selector": "#a"},
                   {"test": "t1", "step": "1", "key": "Shop::NOPE", "selector": "#a"},
                   {"test": "t2", "step": "1", "selector": "#a"}, {"step": "1", "selector": "#a"}]
        for body in refused:
            with self.subTest(body=body):
                self.assertEqual(self.call("/api/build/JOB/choose-element", body)[0], 404)
        self.assertEqual(self.call("/api/build/999/choose-element", {"test": "t1", "step": "1", "selector": "#a"})[0], 404)
        run = self.platform.store.create_job("run", app="demo", title="Run", params={})
        self.assertEqual(self.call(f"/api/build/{run}/choose-element", {"test": "t1", "step": "1", "selector": "#a"})[0], 404)
        self.assertEqual(self.selector(), "div > button")
        self.assertEqual(self.learning.records(), {})
        self.assertEqual(self.call("/api/build/JOB/elements?test=t1&step=9")[0], 404)

    # ---------------- the review's points: running, older build, two at once, publish-only, approval ----------------

    def two_steps(self):
        """The test's model with a second locator and step (the name field), as a build writes it."""
        parts = json.loads(self.model.read_text(encoding="utf-8"))
        parts["locators"].append({"name": "NAME_FIELD", "selector": "#name", "pages": ["Shop"], "fallbacks": []})
        parts["keywords"].append({"name": "Type Name", "page": "Shop", "lines": ["    Fill Text    ${NAME_FIELD}    x"]})
        parts["steps"].append({"step": 2, "keyword": "Type Name"})
        helpers.write(self.model, json.dumps(parts))
        report_file = self.paths.generated / "t1" / "run_report.json"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        report["steps"].append({"step": 2, "label": "2", "element": "name", "status": "MATCH", "run": "PASS"})
        helpers.write(report_file, json.dumps(report))

    def selectors(self):
        return {loc["name"]: loc["selector"] for loc in json.loads(self.model.read_text(encoding="utf-8"))["locators"]}

    def test_a_build_that_is_still_running_is_refused_with_a_plain_message(self):
        self.platform.store.update_job(self.job, status="RUNNING")
        status, body = self.choose("#save")
        self.assertEqual(status, 409)
        self.assertIn("still running", body["error"] if "error" in body else json.dumps(body))
        self.assertEqual(self.selector(), "div > button")
        self.assertEqual(self.learning.records(), {})
        self.again.assert_not_called()
        self.assertFalse(self.call("/api/build/JOB/elements?test=t1")[1]["can_choose"])

    def test_an_older_build_of_the_test_cannot_change_the_newest_output(self):
        self.platform.store.update_job(self.job, created_at=time.time() - 100)
        newer = self.platform.store.create_job("build", app="demo", title="Newer", params={"tests": ["t1"]})
        self.platform.store.update_job(newer, status="DONE", summary={"tests": [{"test": "t1"}]})
        status, body = self.choose("#save")
        self.assertEqual(status, 409)
        self.assertIn("not the latest build", json.dumps(body))
        self.assertEqual((self.selector(), self.learning.records()), ("div > button", {}))
        shown = self.call("/api/build/JOB/elements?test=t1")[1]
        self.assertEqual((shown["can_choose"], "latest build" in shown["why"]), (False, True))
        self.assertEqual(self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "1", "selector": "#save"},
                                   job=newer)[0], 200)

    def test_a_choice_made_on_a_stale_view_is_refused_and_a_late_rollback_keeps_the_other_choice(self):
        self.two_steps()
        self.assertEqual(self.choose("#save", was="something else")[0], 400)
        self.assertEqual(self.selectors(), {"SAVE_BUTTON": "div > button", "NAME_FIELD": "#name"})

        def first_cannot_publish(*args, **kwargs):
            time.sleep(0.4)
            raise ValueError({"job": "no framework chosen"})
        results = {}
        first = threading.Thread(target=lambda: results.update(
            a=self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "1", "selector": "#save"})[0]))
        self.again.side_effect = first_cannot_publish
        first.start()
        time.sleep(0.15)
        self.again.side_effect = None
        second = threading.Thread(target=lambda: results.update(
            b=self.call("/api/build/JOB/choose-element", {"test": "t1", "step": "2", "selector": "css=.name"})[0]))
        second.start()
        first.join()
        second.join()
        self.assertEqual(results, {"a": 400, "b": 200})
        # the first was put back, the second's choice was not lost with it
        self.assertEqual(self.selectors(), {"SAVE_BUTTON": "div > button", "NAME_FIELD": "css=.name"})

    def test_two_choices_for_two_steps_are_both_kept(self):
        self.two_steps()
        done = []
        threads = [threading.Thread(target=lambda s=s, sel=sel: done.append(self.call(
            "/api/build/JOB/choose-element", {"test": "t1", "step": s, "selector": sel})[0]))
                   for s, sel in (("1", "#save"), ("2", "css=.name"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(done), [200, 200])
        self.assertEqual(self.selectors(), {"SAVE_BUTTON": "#save", "NAME_FIELD": "css=.name"})
        self.assertEqual(len(self.learning.records()), 2)

    def test_the_publish_only_build_is_never_fresh_and_never_discards_hand_edits(self):
        self.published.stop()
        build = self.platform.store.create_job("build", app="demo", title="B", params={
            "tests": ["t1"], "options": {"fresh": True, "discard_edits": True, "end_at": "run", "start_at": "plan"}})
        self.platform.store.update_job(build, status="DONE")
        with mock.patch.object(self.platform, "submit", return_value=[5]) as submit:
            self.platform.build_again(build, "publish", tests=["t1"], end_at="publish")
            sent = submit.call_args[0][1]
            self.assertEqual((sent["fresh"], sent["discard_edits"], sent["start_at"], sent["end_at"], sent["tests"]),
                             (False, False, "publish", "publish", ["t1"]))
            self.platform.build_again(build)            # a plain build again keeps what it was asked with
            sent = submit.call_args[0][1]
            self.assertEqual((sent["fresh"], sent["discard_edits"]), (True, True))

    def test_a_publish_that_waits_for_approval_learns_only_when_it_starts(self):
        from qeip.environments import ApprovalNeeded
        self.again.side_effect = ApprovalNeeded("a1", "prod")
        status, done = self.choose("#save")
        self.assertEqual((status, done["waiting"], done["approval"]), (200, True, "a1"))
        self.assertEqual((self.selector(), self.learning.records()), ("#save", {}))
        choice = self.again.call_args.kwargs["learn_choice"]
        with mock.patch.object(self.platform, "submit", return_value=[8]):
            self.assertEqual(self.platform.start_kept("build", {"learn_choice": choice}, "someone"), [8])
        (record,) = self.learning.records().values()
        self.assertEqual((record["by"], record["corrected"], record["place"]["step"]),
                         ("person", {"locator": "#save"}, "1"))


    def test_the_choice_needs_the_right_to_fix_locators(self):
        from qeip import permissions
        self.assertEqual(permissions.rule_for("POST", "/api/build/{job_id}/choose-element"), "build.assets")
        self.assertNotIn("build.assets", permissions.BUILTIN_ROLES["viewer"]["permissions"])
        self.assertNotIn("build.assets", permissions.BUILTIN_ROLES["executor"]["permissions"])


class LocatorHealthTests(unittest.TestCase):
    def test_health_proposals_and_fix_cycle(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            h = el.health()
            loc = h["locators"][0]
            self.assertEqual(loc["key"], "Shop::SAVE_BUTTON")
            self.assertEqual(loc["status"], "ambiguous")
            self.assertEqual({i["kind"] for i in loc["issues"]}, {"ambiguous", "fragile"})
            self.assertEqual(loc["kind"], "css-path")
            self.assertEqual(loc["element_type"], "Button", "the Kind column: the crawled element's type in plain words")

            p = el.proposals("Shop::SAVE_BUTTON")
            self.assertEqual(p["current"]["ambiguous"], 1)
            by_selector = {c["selector"]: c for c in p["candidates"]}
            self.assertEqual(by_selector["#save"]["unique"], 3)
            self.assertEqual(p["recommended"], "#save", "most stable kind among the unique ones")

            with self.assertRaises(ValueError):
                el.approve("Shop::SAVE_BUTTON", "body")          # not a proposed selector
            el.approve("Shop::SAVE_BUTTON", "#save")
            resource = paths.output / "pages" / "Shop.resource"
            self.assertIn("${SAVE_BUTTON}    \\#save", resource.read_text(encoding="utf-8"))

            # A rebuild writes the old selector again: the fix goes back in.
            resource.write_text(resource.read_text(encoding="utf-8").replace("\\#save", "div > button"),
                                encoding="utf-8")
            self.assertEqual(el.reapply(), (["Shop::SAVE_BUTTON"], [], []))
            self.assertIn("\\#save", resource.read_text(encoding="utf-8"))

            el.revert("Shop::SAVE_BUTTON")
            self.assertIn("${SAVE_BUTTON}    div > button", resource.read_text(encoding="utf-8"))
            self.assertEqual(el.health()["fixes"], [])

    def test_a_stable_selector_derived_from_the_scan_is_proposed(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            crawl = paths.agent / "input" / "pages" / "demo"
            for page in ("p1", "p2", "p3"):             # its name ends in an icon glyph: only the css path is usable
                helpers.write(crawl / page / "scans" / "1.scan.json", {"elements": [{"key": "save", "element": {
                    "tag": "button", "role": "button", "accessibleName": "Save ", "cssPath": "div > button",
                    "selectors": [{"selector": "div > button", "kind": "css-path", "unique": True},
                                  {"selector": 'role=button[name="Save "s]', "kind": "role", "unique": True}]}}]})
            p = el.proposals("Shop::SAVE_BUTTON")
            derived = next(c for c in p["candidates"] if c["source"] == "derived from the scan")
            self.assertEqual((derived["selector"], derived["unique"], derived["ambiguous"]),
                             ('role=button[name="Save"]', 3, 0), "counted on every page of the type")
            self.assertEqual(p["recommended"], 'role=button[name="Save"]')

    def test_a_selector_typed_by_hand(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            check = el.check_selector("Shop::SAVE_BUTTON", "  #save ")
            self.assertEqual((check["selector"], check["unique"], check["ambiguous"]), ("#save", 3, 0))
            self.assertEqual(el.check_selector("Shop::SAVE_BUTTON", "#nothing-like-it")["unique"], 0)
            for bad in ("", "a\nb", "x" * 1001):
                with self.assertRaises(ValueError):
                    el.check_selector("Shop::SAVE_BUTTON", bad)
            with self.assertRaises(KeyError):
                el.check_selector("Shop::NO_SUCH", "#save")

            _, fix = el.approve("Shop::SAVE_BUTTON", "text=Save", manual=True)   # not a proposal: allowed by hand
            self.assertTrue(fix["manual"])
            resource = paths.output / "pages" / "Shop.resource"
            self.assertIn("${SAVE_BUTTON}    text=Save", resource.read_text(encoding="utf-8"))
            self.assertEqual(el.reapply(), (["Shop::SAVE_BUTTON"], [], []))
            el.revert("Shop::SAVE_BUTTON")
            self.assertIn("${SAVE_BUTTON}    div > button", resource.read_text(encoding="utf-8"))

    def test_build_with_another_selector_supersedes_the_fix(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            parts = paths.generated / "t1" / "generated_test.parts.json"
            parts.write_text(parts.read_text(encoding="utf-8").replace("div > button", "img.other"), encoding="utf-8")
            self.assertEqual(el.reapply(), ([], ["Shop::SAVE_BUTTON"], []))

    def _without_evidence(self, paths):
        report = paths.generated / "t1" / "run_report.json"
        data = json.loads(report.read_text(encoding="utf-8"))
        data.pop("template_check")
        data["steps"][0].pop("run")
        report.write_text(json.dumps(data), encoding="utf-8")

    def test_a_locator_never_checked_is_no_evidence_not_healthy(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self._without_evidence(paths)
            parts = paths.generated / "t1" / "generated_test.parts.json"
            parts.write_text(parts.read_text(encoding="utf-8").replace("div > button", "#save"), encoding="utf-8")
            resource = paths.output / "pages" / "Shop.resource"        # the build wrote the same value there
            resource.write_text(resource.read_text(encoding="utf-8").replace("div > button", "\\#save"), encoding="utf-8")
            h = el.health()
            self.assertEqual(h["locators"][0]["status"], "no_evidence")
            self.assertIsNone(h["locators"][0]["evidence"])
            self.assertEqual(h["counts"], {"no_evidence": 1})
            self.assertIn("no_evidence", h["labels"])

    def test_evidence_comes_from_the_apps_latest_crawl_outside_the_scans_folder(self):
        class Source:
            def __init__(self, folder):
                self.folder = folder

            def source(self, app, source_id=None):
                if app != "demo":
                    return None
                return {"id": "crawl_out/demo_2", "folder": self.folder, "at": 1700000000.0}

        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self._without_evidence(paths)
            outside = paths.agent / "elsewhere" / "demo_2"
            outside.parent.mkdir(parents=True)
            shutil.move(str(paths.agent / "input" / "pages" / "demo"), str(outside))
            el.app_data = Source(outside)
            self.assertEqual(el.health()["locators"][0]["status"], "no_evidence", "no application: no crawl to read")
            h = el.health(app="demo")
            loc = h["locators"][0]
            self.assertEqual(loc["evidence"]["source"], "crawl")
            self.assertEqual(loc["evidence"]["crawl"], "crawl_out/demo_2")
            self.assertEqual(loc["check"]["scans"], 3)
            self.assertEqual(loc["status"], "ambiguous", "p2 of that crawl holds two matches")
            self.assertEqual(h["crawl"], {"id": "crawl_out/demo_2", "at": 1700000000.0})
            self.assertEqual(el.health(app="other")["locators"][0]["status"], "no_evidence")

    def test_a_newest_row_locator_is_not_fragile_on_the_health_screen(self):
        # NEW-241: the build's [data-x^="stable-"] plus the maps' pick names a row by its stable part, not a position.
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            # NEW-245: a record value's row picked by its own label or its position as recorded is that row too.
            for selector in ('[data-testid^="closing-"] >> nth=0', '[data-testid^="closing-"] >> nth=-1',
                             '[data-testid^="account-link-"] >> nth=2',
                             'tr:has(:text-is("Savings")):not(:has(tr :text-is("Savings"))) >> [data-testid^="account-link-"] >> nth=0'):
                self.assertFalse(el.check_selector("Shop::SAVE_BUTTON", selector)["fragile"], selector)
            for selector in ('[data-testid^="closing-"] li >> nth=0', 'li >> nth=0'):
                self.assertTrue(el.check_selector("Shop::SAVE_BUTTON", selector)["fragile"], selector)

    def test_position_indexed_chains_are_fragile_on_the_health_screen(self):
        for selector in ("iframe >> nth=4", "li >> nth=0", "tr:nth-of-type(2)", "xpath=//ul/li[2]"):
            with helpers.temp_repo() as paths:
                el, _ = make_repo(paths)
                self._without_evidence(paths)
                parts = paths.generated / "t1" / "generated_test.parts.json"
                parts.write_text(parts.read_text(encoding="utf-8").replace("div > button", selector), encoding="utf-8")
                loc = el.health()["locators"][0]
                self.assertEqual(loc["status"], "fragile", selector)
                self.assertTrue(el.check_selector("Shop::SAVE_BUTTON", selector)["fragile"])
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self.assertFalse(el.check_selector("Shop::SAVE_BUTTON", "#save")["fragile"])

    def test_run_failure_naming_another_locator_is_not_blamed(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            rec = el.test_locators()["Shop::SAVE_BUTTON"]
            rec["uses"][0].update(run="FAIL", message="TimeoutError: waiting for locator('#other') to be visible")
            self.assertNotIn("failing", {i["kind"] for i in el.assess(rec)["issues"]})
            rec["uses"][0].update(message="TimeoutError: waiting for locator('div > button') to be visible")
            self.assertEqual(el.assess(rec)["status"], "failing")


class ElementCatalogTests(unittest.TestCase):
    def test_page_elements_and_test_use(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            d = el.page_elements(paths.agent / "input" / "pages" / "demo" / "p1")
            self.assertEqual(d["summary"]["elements"], 2)
            self.assertEqual(d["summary"]["used"], 1)
            save = next(i for i in d["elements"] if i["key"] == "save")
            self.assertEqual(save["best"], "#save")
            self.assertEqual(save["used_by"][0]["key"], "Shop::SAVE_BUTTON")
            self.assertEqual(save["states"], [1])
            self.assertTrue(save["used_by"][0]["here"], "the step was bound to a scan of p1")
            self.assertEqual(d["tests"], ["t1"])
            self.assertEqual(d["roles"], ["button", "img"])

    def test_a_locator_of_another_page_with_the_same_selector_is_not_used_here(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            d = el.page_elements(paths.agent / "input" / "pages" / "demo" / "p3")
            save = next(i for i in d["elements"] if i["key"] == "save")
            self.assertEqual((save["used_here"], save["used_by"][0]["here"]), (False, False))
            self.assertEqual(save["used_by"][0]["page"], "Shop")
            self.assertEqual((d["summary"]["used"], d["summary"]["same_selector_elsewhere"]), (0, 1))

    def test_a_step_bound_by_its_crawl_label_is_used_here(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            report = paths.generated / "t1" / "run_report.json"
            data = json.loads(report.read_text(encoding="utf-8"))
            data["steps"][0]["page"] = "demo_p3"
            data["step_states"] = []
            helpers.write(report, data)
            d = el.page_elements(paths.agent / "input" / "pages" / "demo" / "p3")
            self.assertEqual(d["summary"]["used"], 1)

    def test_icon_characters_and_the_page_name(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            page = paths.agent / "input" / "pages" / "demo" / "p1"
            helpers.write(page / "crawl_report.json", {"page_type": "T1", "label": "demo_p1", "display_name": "Shop Front"})
            helpers.write(page / "scans" / "1.scan.json", {"elements": [{"key": "c", "element": {
                "tag": "button", "role": "button", "accessibleName": "  Country  United States", "selectors": []}}]})
            d = el.page_elements(page)
            self.assertEqual(d["elements"][0]["name"], "Country United States")
            self.assertEqual(d["display_name"], "Shop Front")

    def test_fragile_controls_visibility_and_the_box_on_the_screenshot(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            page = paths.agent / "input" / "pages" / "demo" / "p1"

            def item(key, tag, role, rect, selector="div > b", kind="css-path"):
                return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": key, "rect": rect,
                                                "selectors": [{"selector": selector, "kind": kind, "unique": True}]}}
            anchors = [item(f"a{i}", "p", None, {"x": i, "y": 100 + i, "width": 50, "height": 20}, f"#a{i}", "id")
                       for i in range(5)]
            first = anchors + [
                item("buy", "button", "button", {"x": 10, "y": 40, "width": 80, "height": 30}),
                item("photo", "img", "img", {"x": 10, "y": 300, "width": 200, "height": 100}, "div > img"),
                item("tmp-input", "input", "textbox", {"x": 1, "y": 1, "width": 8, "height": 6}, "#tmp", "id"),
                item("dot", "button", "tab", {"x": 1, "y": 600, "width": 96, "height": 6}, "#dot", "id"),
                item("menu-link", "a", "link", {"x": 0, "y": 0, "width": 0, "height": 0}, "#menu-link", "id"),
                {**element(), "element": {**element()["element"], "rect": {"x": 0, "y": 0, "width": 1, "height": 1}}}]
            # The second state is scrolled down 500 px: its rects are 500 higher on the window.
            later = [item(e["key"], "p", None, {**e["element"]["rect"], "y": e["element"]["rect"]["y"] - 500},
                          f"#{e['key']}", "id") for e in anchors]
            later.append(item("footer-link", "a", "link", {"x": 20, "y": 900 - 500, "width": 60, "height": 15},
                              "#footer-link", "id"))
            helpers.write(page / "scans" / "1.scan.json", {"elements": first})
            helpers.write(page / "scans" / "2.scan.json", {"elements": later})
            helpers.write(page / "states.json", [
                {"n": 1, "scan": "scans/1.scan.json", "screenshot": "screenshots/1.jpg"},
                {"n": 2, "scan": "scans/2.scan.json", "screenshot": "screenshots/2.jpg"}])
            d = el.page_elements(page)
            by_key = {i["key"]: i for i in d["elements"]}
            self.assertEqual((by_key["buy"]["fragile"], by_key["buy"]["control"]), (True, True))
            self.assertEqual((by_key["photo"]["fragile"], by_key["photo"]["control"]), (True, False))
            self.assertEqual((d["summary"]["fragile_controls"], d["summary"]["fragile_content"]), (1, 1))
            self.assertEqual((by_key["tmp-input"]["visibility"], by_key["tmp-input"]["hidden"]), ("helper", True),
                             "a helper no test uses")
            self.assertEqual((by_key["dot"]["visibility"], by_key["dot"]["hidden"]), ("small", False), "a carousel dot")
            self.assertEqual((by_key["menu-link"]["visibility"], by_key["menu-link"]["hidden"]), ("not displayed", False),
                             "a closed menu's link is kept")
            self.assertIsNone(by_key["menu-link"]["box"])
            self.assertEqual((by_key["save"]["visibility"], by_key["save"]["hidden"]), ("screen reader", False),
                             "a test uses it")
            self.assertEqual(d["summary"]["hidden"], 1)
            self.assertEqual(d["summary"]["elements"], len(d["elements"]) - 1)
            self.assertEqual(by_key["buy"]["box"], {"state": 1, "shot": "agent/input/pages/demo/p1/screenshots/1.jpg",
                                                    "x": 10, "y": 40, "w": 80, "h": 30})
            self.assertEqual({k: by_key["footer-link"]["box"][k] for k in ("state", "y")}, {"state": 2, "y": 900},
                             "placed on the full page: moved back by the scroll")

    def test_the_crawlers_measurement_comes_before_the_guess(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            page = paths.agent / "input" / "pages" / "demo" / "p1"
            helpers.write(page / "scans" / "1.scan.json", {"elements": [{"key": "photo", "element": {
                "tag": "img", "role": "img", "accessibleName": "", "rect": {"x": 0, "y": 0, "width": 200, "height": 100},
                "selectors": [{"selector": "img.photo", "kind": "class", "unique": True}]}}]})
            self.assertEqual(el.page_elements(page)["elements"][0]["visibility"], "visible", "guessed from its size")
            helpers.write(page / "scans" / "1.visibility.json", {"elements": {"photo": {"class": "helper", "w": 200}}})
            item = el.page_elements(page)["elements"][0]
            self.assertEqual((item["visibility"], item["measured"], item["hidden"]), ("helper", True, True))

    def test_warm_reads_the_pages_ahead(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            crawl = paths.agent / "input" / "pages" / "demo"
            el.warm([crawl, paths.agent / "no-such-crawl"])           # a missing one is skipped
            self.assertEqual({p.name for p in el._page_cache}, {"p1", "p2", "p3"})

    def test_site_elements_list_a_shared_element_once(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            helpers.write(paths.agent / "input" / "pages" / "demo" / "failed" / "states.json", [])
            d = el.site_elements(paths.agent / "input" / "pages" / "demo")
            self.assertEqual(d["summary"]["pages"], 3, "a page without elements does not count")
            self.assertEqual(d["summary"]["on_every_page"], 2)
            by_name = {i["name"]: i for i in d["elements"]}
            self.assertEqual(by_name["Logo"]["page_count"], 3)
            self.assertEqual([p["folder"] for p in by_name["Logo"]["pages"]], ["p1", "p2", "p3"])
            self.assertEqual([u["key"] for u in by_name["Save"]["used_by"]], ["Shop::SAVE_BUTTON"])
            self.assertEqual(d["tests"], ["t1"])


class ColumnMappingTests(unittest.TestCase):
    CSV = ("Scenario Ref,What we test,Action Performed,Input,Outcome\r\n"
           "S-1,Search works,Open the site,,Site opens\r\n,,Type in the search box,boots,\r\n")

    def test_map_remember_and_refuse(self):
        with helpers.temp_repo() as paths:
            _, cb = make_repo(paths)
            tc = TestCases(paths, cb)
            b64 = base64.b64encode(self.CSV.encode()).decode()
            res = tc.parse_upload("odd.csv", b64)
            self.assertEqual(res["tests"], [])
            self.assertEqual([h["header"] for h in res["sheets"][0]["headers"]][:2], ["Scenario Ref", "What we test"])
            mapping = {"odd": {"Scenario Ref": "id", "What we test": "title", "Action Performed": "steps",
                               "Input": "data", "Outcome": "expected"}}
            res = tc.parse_upload("odd.csv", b64, mapping, remember=True)
            self.assertEqual(res["tests"][0]["test_case"]["steps"], ["Open the site", "Type in the search box ||boots||"])
            res = tc.parse_upload("odd.csv", b64)
            self.assertEqual(res["sheets"][0]["mapping_used"], "remembered")
            self.assertEqual(len(res["tests"]), 1)
            with self.assertRaises(ValueError):
                tc.parse_upload("odd.csv", b64, {"odd": {"Outcome": "expected"}})
            with self.assertRaises(ValueError):
                tc.parse_upload("odd.csv", b64, {"odd": {"Action Performed": "nonsense"}})


class LocatorFailsAfterTheBuildTests(unittest.TestCase):
    """LOC-E: a locator is failing when the latest run of a step using it could not find its element, whatever
    kind of run it was; a later pass clears it."""
    FIND = "TimeoutError: waiting for locator('div > button') to be visible"

    def setUp(self):
        import tempfile
        from qeip.auth import PROJECT
        from qeip.store import Store
        self.PROJECT = PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.el, _ = make_repo(self.paths)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.el.store = self.store
        self.clock = time.time() + 100          # after the build's report

    def tearDown(self):
        self.store.close() if hasattr(self.store, "close") else None
        self.tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def run_of(self, result, message="", test="t1", project=None, kind="run", step_no=1):
        self.clock += 10
        mark = self.PROJECT.set(project) if project else None
        try:
            job = self.store.create_job(kind, app="demo", title=kind, params={})
        finally:
            if mark is not None:
                self.PROJECT.reset(mark)
        self.store.add_rows("step_outcomes", [{"job_id": job, "test": test, "step_no": step_no, "keyword": "Click Save",
                                               "result": result, "message": message, "detail": {},
                                               "recorded_at": self.clock}])
        return job

    def loc(self):
        return self.el.health()["locators"][0]

    def failing(self):
        return [i for i in self.loc()["issues"] if i["kind"] == "failing"]

    def test_a_later_run_that_could_not_find_the_element_marks_it_failing_though_the_build_passed(self):
        self.assertEqual(self.failing(), [])
        job = self.run_of("FAIL", self.FIND)
        issue = self.failing()[0]
        self.assertEqual(self.loc()["status"], "failing")
        self.assertIn("t1 step 1", issue["detail"])
        self.assertIn(job, issue["detail"])
        self.assertEqual((issue["job"], issue["job_kind"]), (job, "run"))

    def test_a_later_pass_clears_it(self):
        self.run_of("FAIL", self.FIND)
        self.run_of("PASS")
        self.assertEqual(self.failing(), [])

    def test_a_failure_that_is_not_about_the_element_does_not_count(self):
        self.run_of("FAIL", "AssertionError: Page should contain 'Saved' but it did not")
        self.assertEqual(self.failing(), [])

    def test_another_projects_failure_does_not_count(self):
        self.run_of("FAIL", self.FIND, project="other-team")
        for project, count in (("default", 0), ("other-team", 1)):
            mark = self.PROJECT.set(project)
            try:
                self.assertEqual(len(self.failing()), count, project)
            finally:
                self.PROJECT.reset(mark)

    def test_the_builds_own_failed_run_counts_when_nothing_ran_after(self):
        report = self.paths.generated / "t1" / "run_report.json"
        data = json.loads(report.read_text(encoding="utf-8"))
        data["steps"][0].update(run="FAIL", run_message=self.FIND)
        report.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.loc()["status"], "failing")
        self.run_of("PASS")
        self.assertEqual(self.failing(), [], "a later run is the latest")

    def test_a_run_of_a_different_test_using_the_same_locator_counts(self):
        gen = self.paths.generated / "t2"
        shutil.copytree(self.paths.generated / "t1", gen)
        helpers.write(self.paths.agent / "input" / "test_cases" / "t2" / "test_case.json",
                      {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        self.run_of("FAIL", self.FIND, test="t2")
        issue = self.failing()[0]
        self.assertIn("t2 step 1", issue["detail"])

    def test_framework_runs_of_the_test_count_and_show_in_the_history_column(self):
        for test_id in ("PwFw:tests/x.spec.ts::t1", "PwFw:tests/x.spec.ts::group › t1", "RbFw:suites/x.robot::t1"):
            job = self.run_of("FAIL", self.FIND, test=test_id, kind="suite")
            loc = self.loc()
            self.assertEqual(loc["status"], "failing", test_id)
            self.assertEqual(loc["history"][0]["job"], job, test_id)
            self.run_of("PASS", test=test_id, kind="suite")
            self.assertEqual(self.failing(), [], test_id)

    def test_no_project_chosen_reads_the_owners_runs_only(self):
        self.run_of("FAIL", self.FIND, project="other-team")
        self.assertIsNone(self.PROJECT.get())
        self.assertEqual(self.failing(), [])
        self.assertEqual(self.loc()["history"], [])

    def test_a_bad_pattern_in_the_triage_rules_does_not_break_the_screen(self):
        import re
        from qeip.triage import Triage
        self.el.triage = Triage(self.paths)
        self.run_of("FAIL", self.FIND)
        with mock.patch.object(Triage, "classify", side_effect=re.error("bad")):
            self.assertEqual(self.failing(), [])

    def test_the_run_of_a_keyword_used_twice_names_its_own_step(self):
        parts = self.paths.generated / "t1" / "generated_test.parts.json"
        data = json.loads(parts.read_text(encoding="utf-8"))
        data["steps"].append({"step": 2, "keyword": "Click Save"})
        parts.write_text(json.dumps(data), encoding="utf-8")
        self.run_of("FAIL", self.FIND, step_no=2)
        self.assertIn("t1 step 2:", self.failing()[0]["detail"])

    def test_the_ledger_read_is_narrowed_to_the_screens_tests(self):
        self.run_of("FAIL", self.FIND, test="unrelated")
        self.assertEqual(self.failing(), [])
        calls = []
        real = self.store.job_rows
        self.store.job_rows = lambda *a, **k: (calls.append(a), real(*a, **k))[1]
        self.el.health()
        self.assertIn("test", calls[0][2])               # the filter names the screen's tests

    def test_one_ledger_query_for_the_whole_screen(self):
        gen = self.paths.generated / "t2"
        shutil.copytree(self.paths.generated / "t1", gen)
        helpers.write(self.paths.agent / "input" / "test_cases" / "t2" / "test_case.json",
                      {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        self.run_of("FAIL", self.FIND)
        calls = []
        real = self.store.job_rows
        self.store.job_rows = lambda *a, **k: (calls.append(a[0]), real(*a, **k))[1]
        self.el.health()
        self.assertEqual(calls, ["step_outcomes"])


class HistoryCollapseTests(unittest.TestCase):
    def test_one_entry_per_job_worst_result_last_three_jobs(self):
        from qeip.elements import collapse_history
        rows = [{"job_id": "j4", "test": "t", "step_no": 1, "result": "PASS", "recorded_at": "2026-01-04T10:00"},
                {"job_id": "j3", "test": "t", "step_no": 1, "result": "PASS", "recorded_at": "2026-01-03T10:00"},
                {"job_id": "j3", "test": "t", "step_no": 2, "result": "NOT RUN", "recorded_at": "2026-01-03T10:01"},
                {"job_id": "j3", "test": "t", "step_no": 3, "result": "NOT_BUILT", "recorded_at": "2026-01-03T10:02"},
                {"job_id": "j2", "test": "t", "step_no": 1, "result": "FAIL", "recorded_at": "2026-01-02T10:00"},
                {"job_id": "j2", "test": "t", "step_no": 2, "result": "PASS", "recorded_at": "2026-01-02T10:01"},
                {"job_id": "j1", "test": "t", "step_no": 1, "result": "PASS", "recorded_at": "2026-01-01T10:00"}]
        out = collapse_history(rows)
        self.assertEqual([h["job"] for h in out], ["j4", "j3", "j2", "j1"])   # no job twice
        self.assertEqual([h["result"] for h in out], ["PASS", "NOT_BUILT", "FAIL", "PASS"])
        self.assertEqual(len(collapse_history(rows)[:3]), 3)
        self.assertNotEqual(collapse_history(rows[2:3])[0]["result"], collapse_history(rows[3:4])[0]["result"])


def put_page(paths, page, body=None, folder="pages"):
    """The test's page is renamed to `page` and its resource written under the publish engine's own file name."""
    from qeip.pipeline_files import page_file_stem
    parts = paths.generated / "t1" / "generated_test.parts.json"
    data = json.loads(parts.read_text(encoding="utf-8"))
    data["locators"][0]["pages"] = [page]
    data["keywords"][0]["page"] = page
    parts.write_text(json.dumps(data), encoding="utf-8")
    old = paths.output / "pages" / "Shop.resource"
    if old.exists():
        old.unlink()
    target = paths.output / folder / f"{page_file_stem(page)}.resource"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body or "*** Variables ***\n${SAVE_BUTTON}    div > button\n", encoding="utf-8")
    return target


def put_locator_file(paths, el=None, selector="div > button", kind="playwright", target="playwright-ts"):
    """A framework that keeps its locators in a locator file (no page resource)."""
    old = paths.output / "pages" / "Shop.resource"
    if old.exists():
        old.unlink()
    if el is not None:
        use_framework(el, paths, kind, target)
    file = paths.output / "Apps" / "demo" / "Pages" / "locators" / "ShopPage.locators.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"$page": {}, "saveButton": {"name": "save", "primary": selector, "fallbacks": []}},
                               indent=2) + "\n", encoding="utf-8")
    return file


class OneLocatorEditorTests(unittest.TestCase):
    """LOC-C and LOC-H: Approve and Save write through one editor, whatever the framework keeps its locators in."""

    def test_every_way_of_writing_a_robot_variable_is_changed(self):
        for form in ("${SAVE_BUTTON}    div > button", "${SAVE_BUTTON}=    div > button",
                     "${SAVE_BUTTON} =    div > button", "${SAVE_BUTTON}\tdiv > button", "${SAVE_BUTTON} div > button"):
            with self.subTest(form=form), helpers.temp_repo() as paths:
                el, _ = make_repo(paths)
                resource = paths.output / "pages" / "Shop.resource"
                resource.write_bytes(f"*** Variables ***\r\n{form}\r\n\r\n*** Keywords ***\r\n".encode())
                el.approve("Shop::SAVE_BUTTON", "#save")
                now = resource.read_bytes().decode()
                self.assertIn(form.split("div")[0] + "\\#save\r\n", now, "the form and the line ends are kept")
                self.assertEqual(el.revert("Shop::SAVE_BUTTON")["selector"], "#save")
                self.assertEqual(resource.read_bytes().decode(), f"*** Variables ***\r\n{form}\r\n\r\n*** Keywords ***\r\n")

    def test_a_framework_with_locator_files_is_changed_through_the_same_editor(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            file = put_locator_file(paths, el, kind="robot", target=None)
            before = file.read_text(encoding="utf-8")
            self.assertEqual(el.health()["locators"][0]["selector"], "div > button")
            el.approve("Shop::SAVE_BUTTON", "#save")
            self.assertEqual(json.loads(file.read_text(encoding="utf-8"))["saveButton"]["primary"], "#save")
            self.assertEqual(json.loads(file.read_text(encoding="utf-8"))["$page"], {})
            self.assertEqual(el.health()["locators"][0]["selector"], "#save", "what the framework runs is shown")
            el.revert("Shop::SAVE_BUTTON")
            self.assertEqual(file.read_text(encoding="utf-8"), before)

    def test_pages_named_with_path_characters_can_be_fixed(self):
        for page in ("Cart & Checkout", "Shop.Home", "Men/Women", "..\\x"):
            with self.subTest(page=page), helpers.temp_repo() as paths:
                el, _ = make_repo(paths)
                resource = put_page(paths, page)
                self.assertEqual(resource.parent, paths.output / "pages")
                el.approve(f"{page}::SAVE_BUTTON", "#save")
                self.assertIn("\\#save", resource.read_text(encoding="utf-8"))
                self.assertEqual(el.revert(f"{page}::SAVE_BUTTON")["page"], page)
                self.assertFalse(list((paths.output).glob("*.resource")), "nothing written outside the pages folder")

    def test_a_fix_that_cannot_be_written_is_kept_and_is_not_called_superseded(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            resource = paths.output / "pages" / "Shop.resource"
            resource.write_text("*** Variables ***\n", encoding="utf-8")          # the variable is gone
            self.assertEqual(el.reapply(), ([], [], ["Shop::SAVE_BUTTON"]))
            self.assertIn("SAVE_BUTTON", el.unwritten["Shop::SAVE_BUTTON"])
            self.assertEqual([f["key"] for f in el.health()["fixes"]], ["Shop::SAVE_BUTTON"])
            resource.write_text("*** Variables ***\n${SAVE_BUTTON}    div > button\n", encoding="utf-8")
            self.assertEqual(el.reapply(), (["Shop::SAVE_BUTTON"], [], []), "written once the file is back")

    def test_a_fix_is_not_written_over_a_person_edit_made_after_a_rebuild(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            resource = paths.output / "pages" / "Shop.resource"
            resource.write_text(resource.read_text(encoding="utf-8").replace("\\#save", "img.mine"), encoding="utf-8")
            self.assertEqual(el.reapply(), ([], [], ["Shop::SAVE_BUTTON"]))
            self.assertIn("img.mine", resource.read_text(encoding="utf-8"))

    def test_the_editor_changes_nothing_but_the_value(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            file = put_locator_file(paths, el)
            text = file.read_text(encoding="utf-8").replace('"name": "save"', '"name":   "save"')
            file.write_text(text, encoding="utf-8")
            el.approve("Shop::SAVE_BUTTON", '#a"b', manual=True)
            self.assertEqual(file.read_text(encoding="utf-8"), text.replace('"div > button"', '"#a\\"b"'))


class HandEditedLocatorTests(unittest.TestCase):
    """LOC-B: the screen shows and assesses the value the framework runs; Approve asks before replacing a hand edit."""

    def hand_edit(self, paths, value="img.mine"):
        resource = paths.output / "pages" / "Shop.resource"
        resource.write_text(resource.read_text(encoding="utf-8").replace("div > button", value), encoding="utf-8")
        return resource

    def test_the_running_value_is_shown_marked_and_assessed(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self.hand_edit(paths)
            loc = el.health()["locators"][0]
            self.assertEqual((loc["selector"], loc["build_selector"], loc["hand_edited"]), ("img.mine", "div > button", True))
            self.assertNotIn("fragile", {i["kind"] for i in loc["issues"]}, "the build's fragile value is not what runs")
            report = paths.generated / "t1" / "run_report.json"
            data = json.loads(report.read_text(encoding="utf-8"))
            data["steps"][0].update(run="FAIL", run_message="waiting for locator('img.mine')")
            report.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(el.health()["locators"][0]["status"], "failing", "a run that failed on the hand value")

    def test_a_value_that_is_the_builds_or_an_approved_fix_is_not_a_hand_edit(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self.assertFalse(el.health()["locators"][0]["hand_edited"])
            el.approve("Shop::SAVE_BUTTON", "#save")
            loc = el.health()["locators"][0]
            self.assertEqual((loc["selector"], loc["hand_edited"]), ("#save", False))

    def test_approve_asks_before_replacing_a_hand_edit_and_revert_puts_it_back(self):
        from qeip.elements import HandEdited
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            resource = self.hand_edit(paths)
            with self.assertRaises(HandEdited) as asked:
                el.approve("Shop::SAVE_BUTTON", "#save")
            self.assertEqual(asked.exception.running, "img.mine")
            self.assertIn("img.mine", resource.read_text(encoding="utf-8"), "nothing was changed")
            self.assertEqual(el.health()["fixes"], [])
            with mock.patch.object(el, "_learn_choice") as learned:
                _, fix = el.approve("Shop::SAVE_BUTTON", "#save", replace_hand_edit=True)
            self.assertEqual(learned.call_args[0][1:3], ("img.mine", "#save"), "learned from the value that ran")
            self.assertTrue(fix["hand_edit_replaced"])
            self.assertIn("\\#save", resource.read_text(encoding="utf-8"))
            el.revert("Shop::SAVE_BUTTON")
            self.assertIn("img.mine", resource.read_text(encoding="utf-8"), "the person's own value is back")

    def test_a_manual_save_asks_too_and_a_revert_leaves_a_later_hand_edit(self):
        from qeip.elements import HandEdited
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            self.hand_edit(paths)
            with self.assertRaises(HandEdited):
                el.approve("Shop::SAVE_BUTTON", "#save", manual=True)
            el.approve("Shop::SAVE_BUTTON", "#save", manual=True, replace_hand_edit=True)
            resource = paths.output / "pages" / "Shop.resource"
            resource.write_text(resource.read_text(encoding="utf-8").replace("\\#save", "img.later"), encoding="utf-8")
            with self.assertRaises(ValueError) as refused:
                el.revert("Shop::SAVE_BUTTON")
            self.assertIn("img.later", refused.exception.args[0]["locator"])
            self.assertIn("img.later", resource.read_text(encoding="utf-8"), "what a person wrote stands")
            self.assertEqual([f["key"] for f in el.health()["fixes"]], ["Shop::SAVE_BUTTON"], "the fix record is kept")

    def test_a_revert_that_changes_nothing_is_a_plain_failure_and_keeps_the_fix(self):
        """LOC-D: rebuilt file, variable gone, file that cannot be written: no success, the record stays."""
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            resource = paths.output / "pages" / "Shop.resource"
            fixed = resource.read_text(encoding="utf-8")
            with mock.patch.object(el, "_write", side_effect=ValueError({"locator": "Shop.resource could not be written"})):
                with self.assertRaises(ValueError) as refused:
                    el.revert("Shop::SAVE_BUTTON")
            self.assertIn("could not be written", refused.exception.args[0]["locator"])
            self.assertEqual(resource.read_text(encoding="utf-8"), fixed)
            resource.write_text("*** Variables ***\n", encoding="utf-8")              # rebuilt: the variable is gone
            with self.assertRaises(ValueError) as gone:
                el.revert("Shop::SAVE_BUTTON")
            self.assertIn("SAVE_BUTTON", gone.exception.args[0]["locator"])
            self.assertEqual([f["key"] for f in el.health()["fixes"]], ["Shop::SAVE_BUTTON"])
            resource.write_text(fixed, encoding="utf-8")
            self.assertEqual(el.revert("Shop::SAVE_BUTTON")["selector"], "#save", "it still works when the file is as fixed")
            self.assertEqual(el.health()["fixes"], [])

    def test_a_rebuild_keeping_a_hand_edit_is_not_overwritten_by_reapply(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            self.hand_edit(paths, "\\#save")
            resource = paths.output / "pages" / "Shop.resource"
            self.assertEqual(el.reapply(), (["Shop::SAVE_BUTTON"], [], []))


class FixesPerProjectTests(unittest.TestCase):
    """LOC-G: fixes are kept per project; the lists a fix or revert answers with are the application's."""

    def projects(self, owners):
        return mock.Mock(legacy_owner=lambda app: owners.get(app, "default"))

    def test_older_fixes_move_once_to_the_project_of_their_application(self):
        from qeip.auth import PROJECT
        from qeip.projects import AppRecords
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            helpers.write(paths.data / "locator_fixes.json", {
                "A::X": {"key": "A::X", "page": "A", "name": "X", "selector": "#a", "was": "b", "tests": ["t1"]},
                "B::Y": {"key": "B::Y", "page": "B", "name": "Y", "selector": "#b", "was": "c", "tests": ["t2"]},
                "C::Z": {"key": "C::Z", "page": "C", "name": "Z", "selector": "#c", "was": "d", "tests": ["gone"]}})
            el.app_data = mock.Mock(tests_by_app=lambda: {"one": ["t1"], "two": ["t2"]})
            el.records = AppRecords(paths.data, self.projects({"one": "p1", "two": "p2"}))
            seen = {}
            for pid in ("p1", "p2", "default"):
                token = PROJECT.set(pid)
                try:
                    seen[pid] = sorted(el._fixes())
                finally:
                    PROJECT.reset(token)
            self.assertEqual(seen, {"p1": ["A::X"], "p2": ["B::Y"], "default": ["C::Z"]})
            self.assertFalse((paths.data / "locator_fixes.json").exists())
            self.assertTrue((paths.data / "locator_fixes.json.moved").exists(), "the older file is kept")
            token = PROJECT.set("p1")
            try:
                self.assertEqual(sorted(el._fixes()), ["A::X"], "moving again changes nothing")
            finally:
                PROJECT.reset(token)

    def test_health_lists_only_the_fixes_of_the_listed_locators(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save")
            self.assertEqual(len(el.health(names={"t1"})["fixes"]), 1)
            self.assertEqual(el.health(names={"other-app-test"})["fixes"], [])

    def test_a_fix_and_a_revert_answer_with_the_applications_locators_only(self):
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        with helpers.temp_repo() as paths:
            make_repo(paths)
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            gen = paths.generated / "t2"
            helpers.write(gen / "generated_test.parts.json", {
                "locators": [{"name": "OTHER", "selector": "#o", "pages": ["Other"], "fallbacks": []}],
                "keywords": [{"name": "Click Other", "page": "Other", "lines": ["    Click    ${OTHER}"]}],
                "steps": [{"step": 1, "keyword": "Click Other"}]})
            helpers.write(paths.output / "pages" / "Other.resource", "*** Variables ***\n${OTHER}    #o\n")
            platform = Platform(paths, start_threads=False)
            use_framework(platform.elements, paths)
            router = Router()
            register_routes(router, platform)
            server = make_server(router, paths.ui, port=0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{server.server_address[1]}"

            def post(path, body):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json", "X-Requested-With": "test"})
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        return resp.status, json.loads(resp.read())
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read())

            try:
                with mock.patch.object(platform.app_data, "tests_by_app", return_value={"demo": ["t1"], "other": ["t2"]}):
                    status, after = post("/api/elements/fixes?app=demo", {"key": "Shop::SAVE_BUTTON", "selector": "#save"})
                    self.assertEqual(status, 200)
                    self.assertEqual({r["key"] for r in after["locators"]}, {"Shop::SAVE_BUTTON"})
                    self.assertEqual([f["key"] for f in after["fixes"]], ["Shop::SAVE_BUTTON"])
                    status, back = post("/api/elements/fixes/revert?app=demo", {"key": "Shop::SAVE_BUTTON"})
                    self.assertEqual({r["key"] for r in back["locators"]}, {"Shop::SAVE_BUTTON"})
                    # a revert of a fix nobody made, a locator that does not exist: refused, nothing else changed
                    self.assertEqual(post("/api/elements/fixes/revert?app=demo", {"key": "Other::OTHER"})[0], 404)
                    self.assertEqual(post("/api/elements/fixes?app=demo", {"key": "Nowhere::NONE", "selector": "x"})[0], 404)
                    # markup in a typed selector is text and nothing else
                    status, typed = post("/api/elements/fixes?app=demo", {
                        "key": "Shop::SAVE_BUTTON", "selector": "<img src=x onerror=alert(1)>", "manual": True})
                    self.assertEqual(status, 200)
                    self.assertEqual(typed["fixes"][0]["selector"], "<img src=x onerror=alert(1)>")
                    # a hand edit is asked about (409 with the running value) and kept until the person agrees
                    resource = paths.output / "pages" / "Shop.resource"
                    resource.write_text("*** Variables ***\n${SAVE_BUTTON}    img.mine\n", encoding="utf-8")
                    status, asked = post("/api/elements/fixes?app=demo", {"key": "Shop::SAVE_BUTTON", "selector": "#save",
                                                                           "manual": True})
                    self.assertEqual((status, asked["detail"]["hand_edited"], asked["detail"]["running"]),
                                     (409, True, "img.mine"))
                    status, done = post("/api/elements/fixes?app=demo", {"key": "Shop::SAVE_BUTTON", "selector": "#save",
                                                                          "manual": True, "replace_hand_edit": True})
                    self.assertEqual(status, 200)
                    # a revert that changes nothing is a plain failure: the fix stays and no success is audited
                    resource.write_text("*** Variables ***\n${SAVE_BUTTON}    img.later\n", encoding="utf-8")
                    status, failed = post("/api/elements/fixes/revert?app=demo", {"key": "Shop::SAVE_BUTTON"})
                    self.assertEqual(status, 400)
                    self.assertIn("img.later", failed["detail"]["locator"] if isinstance(failed.get("detail"), dict)
                                  else json.dumps(failed))
                    self.assertEqual(platform.store.rows("audit", {"action": "locator_fix_reverted"}).__len__(), 1,
                                     "only the first, successful revert was audited")
                    self.assertEqual([f["key"] for f in platform.elements.health()["fixes"]], ["Shop::SAVE_BUTTON"])
            finally:
                server.shutdown()
                server.server_close()
                platform.close()

class PublishedFileStaysTheBuildsOwnTests(unittest.TestCase):
    """LOC-C (review): a fix keeps the file the publish engine's own; only the active framework's store is used."""

    def engine(self):
        from qeip.commands import load_pipeline_module
        return load_pipeline_module(REAL_AGENT / "src" / "publish_engine.py")

    def record(self, paths, file):
        engine = self.engine()
        root = paths.output
        relative = file.relative_to(root).as_posix()
        (root / ".generated.json").write_text(json.dumps({relative: engine.digest(file.read_text(encoding="utf-8"))}),
                                              encoding="utf-8")
        return engine, relative

    def test_a_later_build_updates_the_other_locators_and_the_fix_goes_back(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            file = put_locator_file(paths, el)
            engine, relative = self.record(paths, file)
            el.approve("Shop::SAVE_BUTTON", "#save")
            recorded = json.loads((paths.output / ".generated.json").read_text(encoding="utf-8"))
            self.assertEqual(recorded[relative], engine.digest(file.read_text(encoding="utf-8")),
                             "the engine's record is the file as the fix left it")
            rebuilt = json.dumps({"$page": {}, "saveButton": {"name": "save", "primary": "div > button", "fallbacks": []},
                                  "cancelButton": {"name": "cancel", "primary": "#cancel", "fallbacks": []}},
                                 indent=2) + "\n"
            warnings = []
            engine.write_files(paths.output, {file: rebuilt}, {}, warnings)
            self.assertEqual(warnings, [], "the file was not taken for a hand edit")
            self.assertIn("cancelButton", file.read_text(encoding="utf-8"), "the page's other locator updated")
            self.assertEqual(el.reapply(), (["Shop::SAVE_BUTTON"], [], []))
            now = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual((now["saveButton"]["primary"], now["cancelButton"]["primary"]), ("#save", "#cancel"))

    def test_a_file_a_person_edited_stays_kept(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            file = put_locator_file(paths, el)
            engine, relative = self.record(paths, file)
            file.write_text(file.read_text(encoding="utf-8").replace("div > button", "img.mine"), encoding="utf-8")
            el.approve("Shop::SAVE_BUTTON", "#save", replace_hand_edit=True)
            warnings = []
            engine.write_files(paths.output, {file: "{}\n"}, {}, warnings)
            self.assertTrue(any("edited by hand" in w for w in warnings), warnings)
            self.assertIn("#save", file.read_text(encoding="utf-8"))

    def test_a_robot_project_with_locator_files_is_fixed(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            file = put_locator_file(paths, el, kind="robot", target=None)      # a Robot project, no page resource
            el.approve("Shop::SAVE_BUTTON", "#save", manual=True)
            self.assertEqual(json.loads(file.read_text(encoding="utf-8"))["saveButton"]["primary"], "#save")

    def test_a_robot_project_with_variables_is_fixed(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            el.approve("Shop::SAVE_BUTTON", "#save", manual=True)
            self.assertIn("\\#save", (paths.output / "pages" / "Shop.resource").read_text(encoding="utf-8"))

    def test_a_playwright_project_ignores_a_robot_page_resource(self):
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            use_framework(el, paths, "playwright", "playwright-ts")
            resource = paths.output / "pages" / "Shop.resource"
            before = resource.read_text(encoding="utf-8")
            with self.assertRaises(ValueError) as why:
                el.approve("Shop::SAVE_BUTTON", "#save", manual=True)
            self.assertIn("locator", why.exception.args[0])
            self.assertEqual(resource.read_text(encoding="utf-8"), before, "the Robot page resource is never matched")
            self.assertTrue(el.health()["locators"][0]["running_error"])

    def test_a_project_with_no_framework_gets_the_plain_message(self):
        from qeip.commands import NO_FRAMEWORK
        with helpers.temp_repo() as paths:
            el, _ = make_repo(paths)
            use_framework(el, paths, None, None)
            with self.assertRaises(ValueError) as why:
                el.approve("Shop::SAVE_BUTTON", "#save", manual=True)
            self.assertEqual(why.exception.args[0], {"locator": NO_FRAMEWORK})
            self.assertEqual(el.health()["locators"][0]["running_error"], NO_FRAMEWORK)
            self.assertEqual(el.health()["locators"][0]["selector"], "div > button", "the build's value stands")


if __name__ == "__main__":
    unittest.main()
