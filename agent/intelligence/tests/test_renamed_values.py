"""
NEW-244: a value a test hands on keeps its name across rebuilds - another test's build never renames it - and when a
build still renames one (its step changed), the Scenario Builder's check says which steps take it by the old name and
offers to re-link them; only the person's click does it, only in that person's project.

Checks, with the real publish engine writing a Playwright and a Robot framework and the Scenario Builder reading them:
    a rebuild of one test leaves another test's handed-on name as it was, and the check before a run finds it
    a renamed value: the validation names it and the steps that take it; nothing changes until the person applies
    the re-link, which renames those references (and only those) in the saved scenario; then the check passes
    the same for a Robot test, whose value a scenario takes by a capture of its variable: the capture is re-linked
    the re-link asked from another project finds no such scenario there and changes nothing
    after a build, the portal adds to its report the scenarios that take a value by its old name (the check's own
    message, so the build review's Re-link applies it); the project's frameworks and scenario folder only

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_renamed_values -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402,F401  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
from e2e.server import Studio  # noqa: E402
from qeip.web import ApiError  # noqa: E402
from test_step_checks import folder_with, playwright_framework, robot_framework, scenario  # noqa: E402

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
import publish_engine as pe  # noqa: E402

GIVER = "Apps/shop/playwright-ts/tests/p.spec.ts"
TAKER = "Apps/shop/playwright-ts/tests/q.spec.ts"
ROBOT_GIVER = "Apps/shop/Tests/generated/p.robot"


def reading(test, keyword="Read Signing Code", words='Read the "Signing code"', selector="#root span.mono"):
    """A test whose one step reads a value and hands it on."""
    return {"test_name": test, "locators": [{"name": "CODE", "selector": selector, "pages": ["Form"], "kind": "text",
                                             "fallbacks": []}],
            "keywords": [{"name": keyword, "page": "Form", "params": [], "notes": [],
                          "ops": [{"op": "get_text", "args": [{"loc": "CODE"}], "assign": "value"},
                                  {"op": "return", "args": [{"var": "value"}]}]}],
            "steps": [{"step": 1, "keyword": keyword, "page": "Form", "args": [], "assign": "READ_SIGNING_CODE",
                       "action": "Read", "ops": [{"op": "comment", "args": [{"text": f"Step 1: {words}"}]}]}],
            "data": {}}


class RenamedValues(unittest.TestCase):

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pw = playwright_framework(tmp / "Pw")
        self.robot = robot_framework(tmp / "Robot")
        self.generated = tmp / "generated"
        self.folder = folder_with(tmp / "Folder", self.robot, self.pw)
        self.other = folder_with(tmp / "Other", robot_framework(tmp / "Robot2"), self.pw)
        e2e.config.use_project(self.folder)
        self.studio = Studio()

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def build(self, test, model, robot=False):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        if robot:
            return pe.publish("shop", "Shop", self.generated, self.robot / "Apps", "generated_test", ["robot"],
                              test=test)
        return pe.publish("shop", "Shop", self.generated, self.pw / "Apps", "generated_test", ["playwright-ts"],
                          test=test)

    def uses(self, name, column):
        scenario(self.folder, name, [
            {"id": "giver", "framework": "Pw", "test": GIVER, "tests": ["p"]},
            {"id": "taker", "framework": "Pw", "test": TAKER, "tests": ["q"],
             "variables": {"CODE": "{{giver.%s}}" % column, "OTHER": "{{run.number}}"}}])

    def problems(self, name):
        found = self.studio.check(name)
        return [p["message"] for p in found["problems"] if "no Playwright in" not in p["message"]]

    def published_earlier_as(self, label):
        """p as an earlier publish wrote it - its step labelled otherwise (a naming rule changed since) - before
        the publish record kept the names values are handed on under."""
        app = self.pw / "Apps" / "shop"
        path = self.pw / GIVER
        path.write_text(path.read_text(encoding="utf-8").replace('"Read Signing Code"', f'"{label}"'), encoding="utf-8")
        files, methods = pe.read_manifest(app)
        files[path.relative_to(app).as_posix()] = pe.digest(path.read_text(encoding="utf-8"))
        pe.write_manifest(app, files, methods)
        record = json.loads((app / pe.NAMES_RECORD).read_text(encoding="utf-8"))
        record.pop(pe.handed_on.HANDED_ON)
        (app / pe.NAMES_RECORD).write_text(json.dumps(record), encoding="utf-8")

    def saved(self, name):
        return json.loads((self.folder / "Scenarios" / f"{name}.json").read_text(encoding="utf-8"))

    def test_a_rebuild_of_another_test_leaves_the_handed_on_name_and_the_check_finds_it(self):
        self.build("p", reading("p"))
        self.build("q", reading("q", selector="#q .code"))
        self.published_earlier_as("Read Signing Code Mono")
        self.uses("Kept", "Signing Code Mono")
        self.assertEqual(self.problems("Kept"), [])
        self.build("q", reading("q", keyword="Read Code", selector="#q .code"))     # q's rebuild names its step anew
        self.assertEqual(self.problems("Kept"), [], "p still gives Signing Code Mono")
        self.assertFalse([m for m in self.studio.validation("Kept")["validation"] if m["check"] == "values"])

    def renamed(self):
        self.build("p", reading("p"))
        self.build("q", reading("q", selector="#q .code"))
        _, warnings = self.build("p", reading("p", keyword="Read Approval Code", words='Read the "Approval code"'))
        self.assertTrue([w for w in warnings if "no longer as 'Read Signing Code'" in w], warnings)
        self.uses("Renamed", "Signing Code")

    def test_a_renamed_value_is_named_with_the_steps_that_take_it_and_re_linked_only_when_asked(self):
        self.renamed()
        self.assertTrue([p for p in self.problems("Renamed") if "Signing Code" in p], "the run is stopped before")
        message = next(m for m in self.studio.validation("Renamed")["validation"] if m["check"] == "values")
        self.assertEqual((message["severity"], message["step"]), ("error", 2))
        self.assertEqual(message["fix"], {"step": 0, "relink": {"giver": "giver", "names": {"Signing Code": "Approval Code"},
                                                                "captures": {}}})
        self.assertIn("{{giver.Signing Code}} in step(s) 2", message["evidence"])
        self.assertIn("Signing Code is Approval Code", message["evidence"])
        self.assertEqual(self.saved("Renamed")["steps"][1]["variables"]["CODE"], "{{giver.Signing Code}}",
                         "never re-linked on its own")
        self.studio.add_step("Renamed", {"id": message["id"]})
        variables = self.saved("Renamed")["steps"][1]["variables"]
        self.assertEqual(variables, {"CODE": "{{giver.Approval Code}}", "OTHER": "{{run.number}}"})
        self.assertEqual(self.problems("Renamed"), [])

    def test_the_re_link_from_another_project_changes_nothing(self):
        self.renamed()
        message = next(m for m in self.studio.validation("Renamed")["validation"] if m["check"] == "values")
        e2e.config.use_project(self.other)
        try:
            with self.assertRaises(ApiError) as caught:
                Studio().add_step("Renamed", {"id": message["id"]})
            self.assertEqual(caught.exception.status, 404)
        finally:
            e2e.config.use_project(self.folder)
        self.assertEqual(self.saved("Renamed")["steps"][1]["variables"]["CODE"], "{{giver.Signing Code}}")
        self.assertFalse((self.other / "Scenarios" / "Renamed.json").exists())

    # ---------------- the same for a Robot test: its value is taken by a capture of its variable ----------------

    def test_a_robot_tests_renamed_variable_is_named_and_its_capture_re_linked_only_when_asked(self):
        self.build("p", reading("p"), robot=True)
        scenario(self.folder, "Captured", [
            {"id": "giver", "framework": "Web", "test": ROBOT_GIVER, "tests": ["p"],
             "capture": {"Code": "${READ_SIGNING_CODE}", "Other": "${OTHER}"}},
            {"id": "taker", "framework": "Pw", "test": TAKER, "variables": {"CODE": "{{giver.Code}}"}}])
        self.assertFalse([m for m in self.studio.validation("Captured")["validation"] if m["check"] == "values"])
        _, warnings = self.build("p", reading("p", keyword="Read Approval Code", words='Read the "Approval code"')
                                 | {"steps": [{**reading("p")["steps"][0], "keyword": "Read Approval Code",
                                               "assign": "READ_APPROVAL_CODE", "ops": [{"op": "comment", "args": [
                                                   {"text": 'Step 1: Read the "Approval code"'}]}]}]}, robot=True)
        self.assertTrue([w for w in warnings if "no longer as 'Read Signing Code'" in w], warnings)
        message = next(m for m in self.studio.validation("Captured")["validation"] if m["check"] == "values")
        self.assertEqual((message["severity"], message["step"]), ("error", 1), "on the step whose capture names it")
        self.assertEqual(message["fix"]["relink"]["captures"],
                         {"Code": ["${READ_SIGNING_CODE}", "${READ_APPROVAL_CODE}"]})
        self.assertIn("its capture Code as ${READ_SIGNING_CODE}", message["evidence"])
        self.assertEqual(self.saved("Captured")["steps"][0]["capture"]["Code"], "${READ_SIGNING_CODE}",
                         "never re-linked on its own")
        self.studio.add_step("Captured", {"id": message["id"]})
        saved = self.saved("Captured")["steps"]
        self.assertEqual(saved[0]["capture"], {"Code": "${READ_APPROVAL_CODE}", "Other": "${OTHER}"})
        self.assertEqual(saved[1]["variables"], {"CODE": "{{giver.Code}}"}, "the scenario's own column stays")
        self.assertFalse([m for m in self.studio.validation("Captured")["validation"] if m["check"] == "values"])

    # ---------------- the build's report: the scenarios that take the old name (the portal adds them) ----------------

    def builder(self, folder=None, allowed=None):
        from qeip.e2e_bridge import E2EBuilder
        builder = E2EBuilder.__new__(E2EBuilder)
        patches = [mock.patch.object(E2EBuilder, "project", return_value=folder or self.folder),
                   mock.patch.object(E2EBuilder, "studio", return_value=self.studio),
                   mock.patch.object(E2EBuilder, "my_places", return_value={}),
                   mock.patch.object(E2EBuilder, "allowed", return_value=allowed)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return builder

    def report(self, test="p"):
        path = Path(self._tmp.name) / "built" / test / "run_report.json"
        helpers.write(path, {"stages": {"publish": {"status": "DONE", "warnings": ["publish: a warning before"]}}})
        return path

    def test_the_build_report_lists_the_scenarios_that_take_the_old_name_with_their_re_link(self):
        from qeip.ingest import build_risks, test_summary
        self.renamed()
        self.uses("Untouched", "Approval Code")
        path = self.report()
        self.builder().note_renamed_values({"started_at": None, "params": {"tests": ["p"]}}, path.parent.parent)
        report = json.loads(path.read_text(encoding="utf-8"))
        rows = report["stages"]["publish"]["renamed_values"]
        self.assertEqual([(r["scenario"], r["step"], r["href"]) for r in rows], [("Renamed", 2, "#/asb/scenario/Renamed")])
        self.assertEqual(rows[0]["id"], next(m["id"] for m in self.studio.validation("Renamed")["validation"]
                                             if m["check"] == "values"), "the check's own message: its Re-link")
        warnings = report["stages"]["publish"]["warnings"]
        self.assertEqual(warnings[0], "publish: a warning before")
        self.assertTrue(warnings[1].startswith("Handed-on value: scenario Renamed takes a value by a name its test no "
                                               "longer hands on:"), warnings[1])
        self.assertIn("Signing Code is Approval Code", warnings[1])
        summary = test_summary("p", report)
        self.assertEqual(summary["renamed_values"][0]["scenario"], "Renamed")
        self.assertIn("renamed_value", [r["kind"] for r in build_risks(report)])
        self.assertEqual(self.saved("Renamed")["steps"][1]["variables"]["CODE"], "{{giver.Signing Code}}",
                         "the build's report never changes a scenario")
        # a finish read twice (a retried hook) lists them once
        self.builder().note_renamed_values({"started_at": None, "params": {"tests": ["p"]}}, path.parent.parent)
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["stages"]["publish"]["warnings"]), 2)
        # re-linked: a later finish says nothing more, and a build with nothing to say leaves its report as written
        self.studio.add_step("Renamed", {"id": rows[0]["id"]})
        self.builder().note_renamed_values({"started_at": None, "params": {"tests": ["p"]}}, path.parent.parent)
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((report["stages"]["publish"]["warnings"], report["stages"]["publish"]["renamed_values"]),
                         (["publish: a warning before"], []))
        quiet = self.report("q")
        written = quiet.read_text(encoding="utf-8")
        self.builder().note_renamed_values({"started_at": None, "params": {"tests": ["q"]}}, quiet.parent.parent)
        self.assertEqual(quiet.read_text(encoding="utf-8"), written)

    def test_a_framework_kept_in_git_is_read_in_the_place_the_person_who_built_it_published_to(self):
        import shutil
        from qeip.auth import ACTOR
        self.renamed()
        mine = Path(self._tmp.name) / "Mine"                 # the builder's own working copy of the framework
        shutil.copytree(self.pw, mine)
        (self.pw / "Apps" / "shop" / pe.NAMES_RECORD).unlink()     # the server's read-only copy has no publish record
        seen = []

        def places():
            seen.append(ACTOR.get())
            return {"Pw": mine} if ACTOR.get() == "alice" else {}
        builder = self.builder()
        mock.patch.object(type(builder), "my_places", side_effect=places).start()
        path = self.report()
        builder.note_renamed_values({"started_at": None, "started_by": "alice", "params": {"tests": ["p"]}}, path.parent.parent)
        rows = json.loads(path.read_text(encoding="utf-8"))["stages"]["publish"]["renamed_values"]
        self.assertEqual([r["scenario"] for r in rows], ["Renamed"], seen)
        self.assertEqual(ACTOR.get(), "local", "the person is only the finish's, never kept")
        other = self.report("q")
        builder.note_renamed_values({"started_at": None, "started_by": "bob", "params": {"tests": ["q"]}}, other.parent.parent)
        self.assertEqual(json.loads(other.read_text(encoding="utf-8"))["stages"]["publish"].get("renamed_values"), None,
                         "another person's place is not the builder's: nothing found, nothing invented")

    def test_the_report_lists_only_the_projects_own_scenarios_and_frameworks(self):
        self.renamed()
        self.assertEqual(self.builder(allowed={"Web"}).renamed_values(), [],
                         "a framework that is not the project's is not read")
        scenario(self.other, "Theirs", [{"id": "giver", "framework": "Pw", "test": GIVER, "tests": ["p"]},
                                        {"id": "taker", "framework": "Pw", "test": TAKER,
                                         "variables": {"CODE": "{{giver.Signing Code}}"}}])
        mock.patch.stopall()
        names = [r["scenario"] for r in self.builder(folder=self.other).renamed_values()]
        self.assertEqual(names, ["Theirs"], "another project's folder: its own scenarios, never this one's")


WORDS = 'Read the "account" in the opened accounts section'
ID_HREF = "/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea"     # an element's record ID with the letters cf, fb, fea


def reads(*steps):
    """A test whose steps (number, keyword, words) each read a value of their own and hand it on."""
    return {"test_name": "p",
            "locators": [{"name": f"VALUE_{n}", "selector": f"#v{n} a.mono", "pages": ["Form"], "kind": "text",
                          "fallbacks": []} for n, _, _ in steps],
            "keywords": [{"name": k, "page": "Form", "params": [], "notes": [],
                          "ops": [{"op": "get_text", "args": [{"loc": f"VALUE_{n}"}], "assign": "value"},
                                  {"op": "return", "args": [{"var": "value"}]}]} for n, k, _ in steps],
            "steps": [{"step": n, "keyword": k, "page": "Form", "args": [], "assign": k.upper().replace(" ", "_"),
                       "action": "Read", "ops": [{"op": "comment", "args": [{"text": f"Step {n}: {w}"}]}]}
                      for n, k, w in steps],
            "data": {}}


class MovedValues(unittest.TestCase):
    """NEW-253: a rebuild that moves a handed-on name to another step of the test (two names swapped, or a new step
    named as a gone one) changes both values: the check before a run stops on every step that takes the moved name
    (it would read the other step's value) until the person confirms the Re-link - one Re-link takes every value of
    the step by its name now at once, then the run is let through. The same for a Robot test's captured variable."""

    setUp, tearDown, build, problems, saved, builder = (RenamedValues.setUp, RenamedValues.tearDown,
                                                         RenamedValues.build, RenamedValues.problems,
                                                         RenamedValues.saved, RenamedValues.builder)

    def with_record_id(self, step):
        helpers.write(self.generated / "p" / "step_plan.json",
                      {"steps": [{"step": step, "element": {"key": "accountLink", "attributes": {"href": ID_HREF}}}]})

    def takes(self, name, savings, checking):
        scenario(self.folder, name, [
            {"id": "giver", "framework": "Pw", "test": GIVER, "tests": ["p"]},
            {"id": "savings", "framework": "Pw", "test": TAKER, "tests": ["q"], "variables": {"CODE": savings}},
            {"id": "checking", "framework": "Pw", "test": TAKER, "tests": ["q"], "variables": {"CODE": checking}}])

    def moved(self, name):
        return [p for p in self.problems(name) if "hands on now" in p]

    def message(self, name):
        return next(m for m in self.studio.validation(name)["validation"] if m["check"] == "values")

    def swapped(self, then, now, cut, taken):
        self.build("p", reads((1, then[0], WORDS), (2, then[1], WORDS)))
        self.build("q", reading("q", selector="#q .code"))
        self.takes("Swapped", "{{giver.%s}}" % taken[0], "{{giver.%s}}" % taken[1])
        self.assertEqual(self.problems("Swapped"), [])
        self.with_record_id(cut)
        _, warnings = self.build("p", reads((1, now[0], WORDS), (2, now[1], WORDS)))
        return warnings

    def test_a_swap_of_two_names_stops_the_run_until_the_re_link_is_confirmed_either_way(self):
        for then, now, cut, taken, kept in (
                (("Read Account", "Read Account Cf Fb Fea"), ("Read Account Opened", "Read Account"), 2,
                 ("Account", "Account Cf Fb Fea"), ("Account Opened", "Account")),
                (("Read Account Cf Fb Fea", "Read Account"), ("Read Account", "Read Account Opened"), 1,
                 ("Account Cf Fb Fea", "Account"), ("Account", "Account Opened"))):
            with self.subTest(then=then):
                self.tearDown()
                self.setUp()
                warnings = self.swapped(then, now, cut, taken)
                lines = [w for w in warnings if "until a person confirms its Re-link" in w]
                self.assertEqual(len(lines), 2, warnings)          # the build reports both values
                moved = self.moved("Swapped")
                self.assertEqual(len(moved), 1, self.problems("Swapped"))
                message = self.message("Swapped")
                self.assertEqual(message["severity"], "error")
                self.assertEqual((message["moved"][0]["from"], message["moved"][0]["to"]),
                                 ("1", "2") if cut == 2 else ("2", "1"))
                self.assertEqual(message["moved"][0]["steps"], [1] if cut == 2 else [2],
                                 "the step that takes the moved name")
                self.assertEqual(message["fix"]["relink"]["names"], {taken[0]: kept[0], taken[1]: kept[1]})
                self.studio.dismiss("Swapped", {"id": message["id"]})
                self.assertEqual(self.moved("Swapped"), moved, "a dismissed message is no confirmed Re-link")
                self.assertEqual(self.saved("Swapped")["steps"][1]["variables"]["CODE"], "{{giver.%s}}" % taken[0],
                                 "never re-linked on its own")
                self.studio.add_step("Swapped", {"id": message["id"]})
                saved = self.saved("Swapped")
                self.assertEqual([s["variables"]["CODE"] for s in saved["steps"][1:]],
                                 ["{{giver.%s}}" % kept[0], "{{giver.%s}}" % kept[1]],
                                 "each step takes the value it took before, under its name now")
                self.assertEqual(saved["relinked"], message["fix"]["relink"]["confirm"])
                self.assertEqual(self.problems("Swapped"), [])
                self.assertFalse([m for m in self.studio.validation("Swapped")["validation"]
                                  if m["check"] == "values"])

    def test_a_name_moved_to_a_new_step_while_its_old_step_is_gone(self):
        self.build("p", reads((1, "Read Account", WORDS), (2, "Read Balance", 'Read the "balance"')))
        self.build("q", reading("q", selector="#q .code"))
        self.takes("Gone", "{{giver.Account}}", "{{giver.Balance}}")
        _, warnings = self.build("p", reads((2, "Read Balance", 'Read the "balance"'),
                                            (3, "Read Account", 'Read the "account" of the new section')))
        self.assertTrue([w for w in warnings if "step 1 no longer hands on a value as 'Read Account'" in w
                         and "step 3 hands 'Read Account' on now" in w], warnings)
        self.assertEqual(len(self.moved("Gone")), 1, self.problems("Gone"))
        message = self.message("Gone")
        self.assertEqual((message["moved"][0]["from"], message["moved"][0]["to"], message["fix"]["relink"]["names"]),
                         ("1", "3", {}), "nothing to rename: the person confirms the step that has the name now")
        self.studio.add_step("Gone", {"id": message["id"]})
        self.assertEqual(self.saved("Gone")["steps"][1]["variables"]["CODE"], "{{giver.Account}}")
        self.assertEqual(self.problems("Gone"), [])

    def test_a_re_link_from_another_project_changes_nothing(self):
        self.swapped(("Read Account", "Read Account Cf Fb Fea"), ("Read Account Opened", "Read Account"), 2,
                     ("Account", "Account Cf Fb Fea"))
        message = self.message("Swapped")
        before = self.saved("Swapped")
        e2e.config.use_project(self.other)
        try:
            with self.assertRaises(ApiError) as caught:
                Studio().add_step("Swapped", {"id": message["id"]})
            self.assertEqual(caught.exception.status, 404)
        finally:
            e2e.config.use_project(self.folder)
        self.assertEqual(self.saved("Swapped"), before, "no reference re-linked, no move confirmed")
        self.assertTrue(self.moved("Swapped"), "still stopped")
        self.assertFalse((self.other / "Scenarios" / "Swapped.json").exists())

    def test_only_the_re_link_confirms_a_move_and_the_confirmation_goes_with_its_references(self):
        self.swapped(("Read Account", "Read Account Cf Fb Fea"), ("Read Account Opened", "Read Account"), 2,
                     ("Account", "Account Cf Fb Fea"))
        key = self.message("Swapped")["fix"]["relink"]["confirm"]
        page = self.studio.get("Swapped")
        self.studio.save("Swapped", {"scenario": {**page, "relinked": key}})      # a save sending a confirmation
        self.assertNotIn("relinked", self.saved("Swapped"), "a save confirms nothing")
        self.assertTrue(self.moved("Swapped"), "still stopped")
        self.studio.add_step("Swapped", {"id": self.message("Swapped")["id"]})
        page = self.studio.get("Swapped")
        self.studio.save("Swapped", {"scenario": {**page, "relinked": []}})       # nor takes one back
        self.assertEqual(self.saved("Swapped")["relinked"], key, "the confirmed Re-link stays through a save")
        self.assertEqual(self.problems("Swapped"), [])
        exported = json.loads(self.studio.export("Swapped").body)
        self.assertEqual(exported["scenario"]["relinked"], key, "it goes with the references it settled")
        self.studio.import_({"file": exported, "name": "Imported"})
        self.assertNotIn("relinked", self.saved("Imported"), "NEW-257: an import never trusts the file's confirmations")
        self.assertTrue(self.moved("Imported"), "the pre-run check blocks until the person importing confirms again")
        self.studio.add_step("Imported", {"id": self.message("Imported")["id"]})
        self.assertEqual(self.problems("Imported"), [], "their own confirmation settles it")
        self.studio.save("Imported", {"scenario": self.studio.get("Imported")})
        self.assertEqual(self.problems("Imported"), [], "and it holds through a save")
        self.assertEqual(self.saved("Swapped")["relinked"], key, "the exported scenario keeps its own")

    def test_an_import_into_another_project_changes_nothing_there_and_confirms_nothing(self):
        self.swapped(("Read Account", "Read Account Cf Fb Fea"), ("Read Account Opened", "Read Account"), 2,
                     ("Account", "Account Cf Fb Fea"))
        self.studio.add_step("Swapped", {"id": self.message("Swapped")["id"]})
        exported = json.loads(self.studio.export("Swapped").body)
        self.assertTrue(exported["scenario"]["relinked"], "export still carries them, for information")
        before = self.saved("Swapped")
        e2e.config.use_project(self.other)
        try:
            Studio().import_({"file": exported, "name": "Brought"})
            brought = json.loads((self.other / "Scenarios" / "Brought.json").read_text(encoding="utf-8"))
        finally:
            e2e.config.use_project(self.folder)
        self.assertNotIn("relinked", brought)
        self.assertFalse((self.folder / "Scenarios" / "Brought.json").exists())
        self.assertEqual(self.saved("Swapped"), before, "the source project is untouched")

    def test_a_value_re_linked_to_a_moved_name_is_never_re_linked_again_to_the_step_that_had_it(self):
        self.build("p", reads((1, "Read Account", WORDS), (2, "Read Account Cf Fb Fea", WORDS)))
        self.build("q", reading("q", selector="#q .code"))
        self.takes("Swapped", "{{run.number}}", "{{giver.Account Cf Fb Fea}}")     # only step 2's value
        self.with_record_id(2)
        self.build("p", reads((1, "Read Account Opened", WORDS), (2, "Read Account", WORDS)))
        self.assertFalse(self.moved("Swapped"), "nothing takes the moved name yet")
        self.studio.add_step("Swapped", {"id": self.message("Swapped")["id"]})
        self.assertEqual(self.saved("Swapped")["steps"][2]["variables"]["CODE"], "{{giver.Account}}")
        self.assertFalse(self.moved("Swapped"), "re-linked to the step that has the name now: settled")
        self.assertFalse([m for m in self.studio.validation("Swapped")["validation"] if m["check"] == "values"])

    def test_the_build_report_lists_the_scenario_that_takes_a_moved_name(self):
        self.swapped(("Read Account", "Read Account Cf Fb Fea"), ("Read Account Opened", "Read Account"), 2,
                     ("Account", "Account Cf Fb Fea"))
        rows = self.builder().renamed_values()
        self.assertEqual([(r["scenario"], r["id"]) for r in rows], [("Swapped", self.message("Swapped")["id"])])
        self.assertIn("A name moved between the steps", rows[0]["evidence"])
        # NEW-255: the build report says the name moved to another step, never that the test no longer hands it on
        line = self.builder().renamed_line(rows[0])
        self.assertTrue(line.startswith("Handed-on value: scenario Swapped takes a value by a name its test now hands "
                                        "on from another of its steps: "), line)
        self.assertNotIn("no longer hands on", line)

    def test_a_robot_tests_moved_variable_stops_the_capture_until_the_re_link(self):
        self.build("p", reads((1, "Read Account", WORDS), (2, "Read Account Cf Fb Fea", WORDS)), robot=True)
        scenario(self.folder, "Captured", [
            {"id": "giver", "framework": "Web", "test": ROBOT_GIVER, "tests": ["p"],
             "capture": {"Savings": "${READ_ACCOUNT}", "Checking": "${READ_ACCOUNT_CF_FB_FEA}"}},
            {"id": "taker", "framework": "Pw", "test": TAKER, "variables": {"CODE": "{{giver.Savings}}"}}])
        self.with_record_id(2)
        self.build("p", reads((1, "Read Account Opened", WORDS), (2, "Read Account", WORDS)), robot=True)
        message = self.message("Captured")
        self.assertEqual(message["moved"][0]["captures"], ["Savings"])
        self.assertEqual(message["fix"]["relink"]["captures"],
                         {"Savings": ["${READ_ACCOUNT}", "${READ_ACCOUNT_OPENED}"],
                          "Checking": ["${READ_ACCOUNT_CF_FB_FEA}", "${READ_ACCOUNT}"]})
        self.assertTrue(self.moved("Captured"), self.problems("Captured"))
        self.studio.add_step("Captured", {"id": message["id"]})
        self.assertEqual(self.saved("Captured")["steps"][0]["capture"],
                         {"Savings": "${READ_ACCOUNT_OPENED}", "Checking": "${READ_ACCOUNT}"})
        self.assertFalse(self.moved("Captured"))
        self.assertFalse([m for m in self.studio.validation("Captured")["validation"] if m["check"] == "values"])



class HandedOnLinesInTheBuildReview(unittest.TestCase):
    """NEW-255: every line about a handed-on value's name - each form the build writes (handed_on.change_line) and the
    portal's line for a scenario that takes it (e2e_bridge.renamed_line) - is a "renamed_value" risk of the build
    review: told by the mark its maker writes first (handed_on.CHANGE_MARK), never by its words."""

    CHANGES = {
        "gone": {"test": "p", "step": "1", "from": "Read Account", "to": None, "from_variable": "READ_ACCOUNT",
                 "to_variable": None, "why": "no step of the test hands a value on there now"},
        "new step": {"test": "p", "step": "3", "from": None, "to": "Read Account", "from_variable": None,
                     "to_variable": "READ_ACCOUNT", "why": "a new step",
                     "took": [{"kind": "keyword", "name": "Read Account", "from": "1"}]},
        "variable only": {"test": "p", "step": "2", "from": "Read Balance", "to": "Read Balance",
                          "from_variable": "READ_BALANCE", "to_variable": "READ_BALANCE_DUE", "why": "",
                          "took": [{"kind": "variable", "name": "READ_BALANCE_DUE", "from": "4"}]},
        "renamed": {"test": "p", "step": "2", "from": "Read Signing Code", "to": "Read Approval Code",
                    "from_variable": "READ_SIGNING_CODE", "to_variable": "READ_APPROVAL_CODE",
                    "why": "its step changed"},
    }
    ROWS = {"renamed": {"scenario": "Renamed", "evidence": "Signing Code is Approval Code"},
            "moved": {"scenario": "Swapped", "evidence": "A name moved between the steps", "moved": [{"name": "x"}]}}

    def risk_kinds(self, line):
        from qeip.ingest import test_summary
        report = {"stages": {"publish": {"status": "DONE", "warnings": ["publish: a warning before", line]}}}
        return [r["kind"] for r in test_summary("p", report)["risks"]]

    def test_each_form_the_build_writes_is_a_renamed_value_risk(self):
        from qeip.frameworks import agent_module
        handed_on = agent_module("handed_on")
        words = {"gone": "no longer hands on a value as", "new step": "hands a value on as",
                 "variable only": "now keeps its value in", "renamed": "now hands its value on as"}
        for form, change in self.CHANGES.items():
            with self.subTest(form):
                line = handed_on.change_line(change)
                self.assertTrue(line.startswith(handed_on.CHANGE_MARK + "p: step "), line)
                self.assertIn(words[form], line)
                self.assertEqual(self.risk_kinds(line), ["renamed_value"], line)

    def test_each_scenario_line_of_the_portal_is_a_renamed_value_risk(self):
        from qeip.e2e_bridge import E2EBuilder
        for form, row in self.ROWS.items():
            with self.subTest(form):
                line = E2EBuilder.renamed_line(row)
                self.assertEqual(self.risk_kinds(line), ["renamed_value"], line)

    def test_the_words_alone_are_no_mark(self):
        """A line that only reads like one (another stage's words, the mark not first) is no such risk."""
        self.assertEqual(self.risk_kinds("p: step 2 now hands its value on as 'x', no longer as 'y'"), [])


class RenameInTheBuildReview(unittest.TestCase):
    """A person renames a value the build's test hands on, on purpose (POST /api/build/<id>/rename-value): kept for
    the test in its generated folder, the test published again (a publish-only build), audited; refused for a step
    that hands nothing on, a name that is not words, a test the build did not build."""

    def setUp(self):
        import test_elements as te          # its build review set-up: a platform, a DONE build of t1, publish mocked
        te.BuildReviewChoosesElementTests.setUp(self)
        self.call = lambda path, body=None, job=None: te.BuildReviewChoosesElementTests.call(self, path, body, job)
        helpers.write(self.paths.generated / "t1" / "generated_test.published.json", reading("t1"))

    def test_the_values_are_listed_and_a_rename_is_kept_published_and_audited(self):
        status, d = self.call("/api/build/JOB/values?test=t1")
        self.assertEqual(status, 200, d)
        self.assertEqual([(v["step"], v["label"], v["variable"], v["asked"]) for v in d["values"]],
                         [("1", "Read Signing Code", "READ_SIGNING_CODE", None)])
        self.assertTrue(d["can_rename"])
        status, done = self.call("/api/build/JOB/rename-value", {"test": "t1", "step": "1", "name": "Approval Code"})
        self.assertEqual(status, 200, done)
        self.assertEqual((done["from"], done["to"], done["jobs"]), ("Read Signing Code", "Read Approval Code", [77]))
        self.again.assert_called_once_with(self.job, "publish", tests=["t1"], end_at="publish")
        asked = json.loads((self.paths.generated / "t1" / "handed_on.asked.json").read_text(encoding="utf-8"))
        self.assertEqual(asked, {"1": "Read Approval Code"})
        audit = self.platform.store.rows("audit", {"action": "build_value_renamed"})
        self.assertEqual((audit[0]["before"]["name"], audit[0]["after"]["name"]), ("Read Signing Code", "Read Approval Code"))
        self.assertEqual(self.call("/api/build/JOB/values?test=t1")[1]["values"][0]["asked"], "Read Approval Code")

    def test_a_step_without_a_value_a_name_that_is_not_words_or_another_test_is_refused(self):
        for body, code in (({"test": "t1", "step": "9", "name": "Approval Code"}, 404),
                           ({"test": "t1", "step": "1", "name": "9 lives"}, 400),
                           ({"test": "t1", "step": "1", "name": ""}, 400),
                           ({"test": "t2", "step": "1", "name": "Approval Code"}, 404),
                           ({"step": "1", "name": "Approval Code"}, 404)):
            with self.subTest(body=body):
                self.assertEqual(self.call("/api/build/JOB/rename-value", body)[0], code)
        self.assertEqual(self.call("/api/build/999/rename-value", {"test": "t1", "step": "1", "name": "X"})[0], 404)
        self.assertFalse((self.paths.generated / "t1" / "handed_on.asked.json").exists())
        self.again.assert_not_called()


if __name__ == "__main__":
    unittest.main()
