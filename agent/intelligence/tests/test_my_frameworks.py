"""
The project's frameworks and My frameworks (FEA-15): a scenario names a framework, never a folder; the project's
administrators name the project's frameworks and their kind; each person says where their own copy is (a folder on
this computer, a shared server folder, a network path), checked to hold that framework; an administrator may limit
the folders people point to; a person who has not set a framework up is told so before a run.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_my_frameworks -v
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers
from test_one_builder import Installation  # noqa: E402  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
from e2e import places  # noqa: E402
from qeip.my_frameworks import MyFrameworks  # noqa: E402

ROBOT_TEST = "*** Test Cases ***\nA\n    No Operation\n"


class PlacesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="places-"))
        helpers.write(self.tmp / "Robot-Copy" / "Tests" / "a.robot", ROBOT_TEST)
        (self.tmp / "Empty").mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_place_must_hold_that_framework(self):
        ok = places.check("local", str(self.tmp / "Robot-Copy"), "robot")
        self.assertTrue(ok["ok"], ok)
        wrong = places.check("local", str(self.tmp / "Robot-Copy"), "playwright")
        self.assertFalse(wrong["ok"])
        self.assertIn("does not hold a Playwright framework", wrong["message"])
        self.assertIn("Robot Framework", wrong["message"], "it says what the folder holds")
        self.assertFalse(places.check("local", str(self.tmp / "Nowhere"), "robot")["ok"])
        self.assertFalse(places.check("local", "Robot-Copy", "robot")["ok"], "a whole path, not a relative one")

    def test_the_kind_of_place_is_data_and_its_rule_is_checked(self):
        self.assertEqual({k["id"] for k in places.listed()}, {"local", "shared", "network"})
        self.assertIn("network path starts with", places.check("network", str(self.tmp / "Robot-Copy"), "robot")["message"])
        self.assertIn("this computer starts with", places.check("local", r"\\server\share\Fw", "robot")["message"])
        self.assertFalse(places.check("git", "https://example.invalid/x.git", "robot")["ok"], "no such kind yet")

    def test_an_administrator_limits_the_folders(self):
        out = places.check("shared", str(self.tmp / "Robot-Copy"), "robot", allowed=[str(self.tmp / "Empty")])
        self.assertFalse(out["ok"])
        self.assertIn("only in", out["message"])
        self.assertTrue(places.check("shared", str(self.tmp / "Robot-Copy"), "robot", allowed=[str(self.tmp)])["ok"])

    def _link(self, link, target):
        """A directory link (a junction on Windows, a symbolic link elsewhere); skips the test when neither can be made."""
        if os.name == "nt":
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            if done.returncode:
                self.skipTest("a junction cannot be made here")
        else:
            try:
                os.symlink(target, link, target_is_directory=True)
            except OSError:
                self.skipTest("a link cannot be made here")

    def test_a_link_inside_an_allowed_folder_cannot_point_outside_it(self):
        """SEC-56: the real place is compared, so a link or .. out of the allowed folder is refused."""
        allowed = self.tmp / "Allowed"
        allowed.mkdir()
        self._link(allowed / "Sneaky", self.tmp / "Robot-Copy")        # Robot-Copy is outside Allowed
        out = places.check("local", str(allowed / "Sneaky"), "robot", allowed=[str(allowed)])
        self.assertFalse(out["ok"], out)
        self.assertIn("only in", out["message"])
        dots = str(allowed / ".." / "Robot-Copy")
        self.assertFalse(places.check("local", dots, "robot", allowed=[str(allowed)])["ok"], "a .. out of the folder")
        self.assertFalse(places.within(allowed / "Sneaky", allowed))
        self.assertTrue(places.check("local", str(self.tmp / "Robot-Copy"), "robot", allowed=[str(self.tmp)])["ok"])

    def test_a_link_inside_an_allowed_folder_pointing_in_is_still_allowed(self):
        allowed = self.tmp / "Allowed"
        (allowed / "Real").mkdir(parents=True)
        self.assertTrue(places.within(allowed / "Real", str(allowed).upper() if os.name == "nt" else allowed))

    def test_each_person_and_project_has_their_own(self):
        mine = MyFrameworks(self.tmp / "my.json")
        mine.save("p1", "ann", "Web", "local", "C:/A")
        mine.save("p2", "ann", "Web", "local", "C:/B")
        self.assertEqual(mine.places("p1", "ann"), {"Web": "C:/A"})
        self.assertEqual(mine.places("p2", "ann"), {"Web": "C:/B"})
        self.assertEqual(mine.places("p1", "bob"), {})
        self.assertTrue(mine.remove("p1", "ann", "Web"))
        self.assertEqual(mine.places("p1", "ann"), {})


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="places-load-"))
        helpers.write(self.tmp / "Copy" / "Tests" / "a.robot", ROBOT_TEST)
        helpers.write(self.tmp / "Folder" / "frameworks.json", {"frameworks": {"Web": {"type": "robot"},
                                                                                "Old": {"path": "../Copy"}}})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_framework_is_read_from_the_persons_place_else_the_projects(self):
        file = self.tmp / "Folder" / "frameworks.json"
        loaded = e2e.config.load_frameworks(file)
        self.assertEqual(set(loaded), {"Old"}, "an older entry with a path keeps working")
        self.assertEqual(loaded["Old"].place, "project")
        self.assertEqual(loaded.unset, {"Web": "robot"})
        with e2e.config.with_places({"Web": str(self.tmp / "Copy"), "Old": str(self.tmp / "Copy")}):
            loaded = e2e.config.load_frameworks(file)
        self.assertEqual((loaded["Web"].place, loaded["Old"].place, loaded.unset), ("mine", "mine", {}))
        self.assertEqual(Path(loaded["Web"].root), self.tmp / "Copy")


class MyFrameworksApiTests(Installation):
    def signed_in(self, client, name, password):
        status, _, cookie = client.call("/api/login", {"name": name, "password": password})
        self.assertEqual(status, 200)
        return cookie.split(";")[0]

    def setup_folder(self):
        helpers.write(self.tmp / "Ann-Copy" / "Tests" / "a.robot", ROBOT_TEST)
        (self.tmp / "Not-A-Framework").mkdir()
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"type": "robot"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": [
            {"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["A"], "environment": "QA",
             "identifier": "One"}]})

    def people(self, client):
        status, _, cookie = client.call("/api/users", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        ann = cookie.split(";")[0]
        self.assertEqual(client.call("/api/users", {"name": "bob", "password": "first pass 1", "project": "default",
                                                    "role": "test_engineer"}, cookie=ann)[0], 200)
        bob = self.signed_in(client, "bob", "first pass 1")
        self.assertEqual(client.call("/api/account/password", {"current": "first pass 1", "password": "bob own pass"},
                                     cookie=bob)[0], 200)
        return ann, bob

    def test_each_person_sets_up_their_own_copy_and_is_told_before_a_run(self):
        self.setup_folder()
        for edition in ("scenario_builder", "valiqe"):
            with self.subTest(edition=edition):
                self.data = self.tmp / f"data-{edition}"
                shutil.rmtree(self.folder / "Results", ignore_errors=True)
                platform, server, client = self.start(edition)
                ann, bob = self.people(client)

                # not set up yet: the screens say so, and a run is refused before it starts
                ctx = client.call("/api/e2e/context", cookie=ann)[1]
                self.assertEqual([(f["name"], f["place"]) for f in ctx["frameworks"]], [("Web", "missing")])
                status, out, _ = client.call("/api/e2e/scenarios/Flow/run", {"mode": "dry"}, cookie=ann)
                self.assertEqual(status, 409, out)
                self.assertEqual(out["detail"]["not_set_up"], ["Web"])
                self.assertIn("My frameworks", out["error"])
                self.assertFalse(list((self.folder / "Results").glob("Flow-*")) if (self.folder / "Results").is_dir() else [],
                                 "nothing started")

                # the place is checked: it must hold that framework
                status, out, _ = client.call("/api/e2e/my-frameworks/Web", {"place": "local", "path": str(self.tmp / "Not-A-Framework")},
                                             "PUT", cookie=ann)
                self.assertEqual(status, 400)
                self.assertIn("does not hold", out["error"])
                check = client.call("/api/e2e/my-frameworks/check", {"name": "Web", "place": "local",
                                                                    "path": str(self.tmp / "Ann-Copy")}, cookie=ann)[1]
                self.assertTrue(check["ok"], check)

                # an administrator limits the folders people may point to
                platform.settings.save({"scenario.framework_places": [str(self.tmp / "Not-A-Framework")]})
                status, out, _ = client.call("/api/e2e/my-frameworks/Web", {"place": "local", "path": str(self.tmp / "Ann-Copy")},
                                             "PUT", cookie=ann)
                self.assertEqual(status, 400)
                self.assertIn("only in", out["error"])
                platform.settings.save({"scenario.framework_places": []})

                status, out, _ = client.call("/api/e2e/my-frameworks/Web", {"place": "local", "path": str(self.tmp / "Ann-Copy")},
                                             "PUT", cookie=ann)
                self.assertEqual(status, 200, out)
                self.assertEqual(out["frameworks"][0]["uses"], "mine")

                # her copy is hers: bob still has none
                mine = client.call("/api/e2e/my-frameworks", cookie=bob)[1]
                self.assertEqual((mine["frameworks"][0]["uses"], mine["frameworks"][0]["mine"]), ("missing", None))
                self.assertEqual(client.call("/api/e2e/scenarios/Flow/run", {"mode": "dry"}, cookie=bob)[0], 409)

                # her run reads the framework from her copy (frameworks.json names no folder)
                status, run, _ = client.call("/api/e2e/scenarios/Flow/run", {"mode": "dry"}, cookie=ann)
                self.assertEqual(status, 200, run)
                job = self.wait(client, run["job"], cookie=ann)
                self.assertEqual(job["status"], "PASS", job["lines"][-30:])

                # SEC-56: the place is checked again when a run uses it: once outside the allowed folders, not used
                platform.settings.save({"scenario.framework_places": [str(self.tmp / "Not-A-Framework")]})
                status, out, _ = client.call("/api/e2e/scenarios/Flow/run", {"mode": "dry"}, cookie=ann)
                self.assertEqual((status, out["detail"]["not_set_up"]), (409, ["Web"]), out)
                platform.settings.save({"scenario.framework_places": []})

                self.assertEqual(client.call("/api/e2e/my-frameworks/Web/remove", {}, cookie=ann)[1]["frameworks"][0]["uses"],
                                 "missing")
                audit = [r["action"] for r in platform.store.audit_list(limit=50)] if hasattr(platform.store, "audit_list") else None
                if audit is not None:
                    self.assertIn("my_framework_saved", audit)
                self.stop(platform, server)

    def test_the_builder_page_opens_my_frameworks_from_the_frameworks_card(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.setup_folder()
        platform, server, client = self.start("scenario_builder")
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/scenarios")
            page.wait_for_selector("#fwcard a[href='#/myframeworks']", timeout=30000)
            card = page.locator("#fwcard").inner_text()
            page.click("#fwcard a[href='#/myframeworks']")
            page.wait_for_selector(".fwrow", timeout=30000)
            row = page.locator(".fwrow").inner_text()
            page.fill(".fwrow [data-path]", str(self.tmp / "Ann-Copy"))
            page.click(".fwrow [data-save]")
            page.wait_for_selector(".fwrow .badge.ok", timeout=30000)
            project_part = page.locator("[data-project] h2").inner_text()     # sign-in off: may do everything
            browser.close()
        self.assertEqual(errors, [])
        self.assertIn("not set up", card)
        self.assertIn("Not set up", row)
        self.assertEqual(project_part, "The project's frameworks")
        self.assertEqual(platform.e2e.mine.places("default", "local"), {"Web": str(self.tmp / "Ann-Copy")})

    def test_each_framework_row_shows_its_path_with_an_edit_button_and_cancel_closes_the_form_unchanged(self):
        """NEW-158: the path the runs use is the row's value (your copy, or the project's folder, said so) with Edit;
        Edit opens the form, Cancel closes it with what was there; 'Not set up' shows no path and the form open."""
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.setup_folder()
        platform, server, client = self.start("scenario_builder")
        copy = str(self.tmp / "Ann-Copy")
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/myframeworks")
            page.wait_for_selector(".fwrow", timeout=30000)
            row = page.locator(".fwrow")
            expect(row.locator("[data-form]")).to_be_visible()
            self.assertEqual(row.locator("[data-where], [data-edit], [data-cancel]").count(), 0, "no path, no Edit")
            row.locator("[data-path]").fill(copy)
            row.locator("[data-save]").click()
            page.wait_for_selector(".fwrow [data-where]", timeout=30000)
            row = page.locator(".fwrow")
            self.assertEqual(row.locator("[data-where]").inner_text(), copy)
            self.assertIn("Your copy", row.locator("[data-shown]").inner_text())
            expect(row.locator("[data-form]")).to_be_hidden()
            row.locator("[data-edit]").click()
            expect(row.locator("[data-form]")).to_be_visible()
            self.assertEqual(row.locator("[data-path]").input_value(), copy)
            row.locator("[data-path]").fill("somewhere/else")
            row.locator("[data-cancel]").click()
            expect(row.locator("[data-form]")).to_be_hidden()
            self.assertEqual(row.locator("[data-where]").inner_text(), copy, "unchanged")
            row.locator("[data-edit]").click()
            self.assertEqual(row.locator("[data-path]").input_value(), copy, "what was typed is gone")
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual(platform.e2e.mine.places("default", "local"), {"Web": copy})
        self.stop(platform, server)

    def test_a_framework_the_project_gives_a_folder_shows_that_folder_until_you_give_your_own(self):
        """NEW-185 (NEW-158): a framework frameworks.json gives a folder is 'The project's folder' - its path shown
        with Edit and no form open; your own copy replaces the words and the path, Forget mine brings them back."""
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.setup_folder()
        shared = self.tmp / "Shared-Copy"
        helpers.write(shared / "Tests" / "a.robot", ROBOT_TEST)
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"type": "robot", "path": str(shared)}}})
        platform, server, client = self.start("scenario_builder")
        copy = str(self.tmp / "Ann-Copy")
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/myframeworks")
            page.wait_for_selector(".fwrow [data-where]", timeout=30000)
            row = page.locator(".fwrow")
            self.assertIn("The project's folder", row.inner_text())
            self.assertEqual(row.locator("[data-where]").inner_text(), str(shared.resolve()))
            expect(row.locator("[data-form]")).to_be_hidden()
            self.assertEqual(row.locator("[data-forget]").count(), 0, "nothing of mine to forget")
            row.locator("[data-edit]").click()
            row.locator("[data-path]").fill(copy)
            row.locator("[data-save]").click()
            page.wait_for_function("() => ((document.querySelector('.fwrow [data-where]') || {}).textContent || '').includes('Ann-Copy')",
                                   timeout=30000)
            self.assertIn("Your copy", page.locator(".fwrow").inner_text())
            page.locator(".fwrow [data-edit]").click()
            page.locator(".fwrow [data-forget]").click()
            page.wait_for_function("() => ((document.querySelector('.fwrow [data-where]') || {}).textContent || '').includes('Shared-Copy')",
                                   timeout=30000)
            self.assertIn("The project's folder", page.locator(".fwrow").inner_text())
            browser.close()
        self.assertEqual(errors, [])
        self.stop(platform, server)

    def test_project_administrators_name_the_projects_frameworks(self):
        self.setup_folder()
        platform, server, client = self.start("scenario_builder")
        ann, bob = self.people(client)
        body = {"frameworks": [{"name": "Web", "kind": "robot"}, {"name": "Shop", "kind": "playwright"}]}
        self.assertEqual(client.call("/api/e2e/project-frameworks", body, "PUT", cookie=bob)[0], 403,
                         "a test engineer does not change the project's frameworks")
        status, out, _ = client.call("/api/e2e/project-frameworks", body, "PUT", cookie=ann)
        self.assertEqual(status, 200, out)
        self.assertEqual({(f["name"], f["kind"], f["uses"]) for f in out["frameworks"]},
                         {("Web", "robot", "missing"), ("Shop", "playwright", "missing")})
        status, out, _ = client.call("/api/e2e/project-frameworks", {"frameworks": [{"name": "Shop", "kind": "playwright"}]},
                                     "PUT", cookie=ann)
        self.assertEqual(status, 409, "Web is used by the scenario Flow")
        self.assertIn("Flow", out["error"])
        self.assertEqual(client.call("/api/e2e/project-frameworks", {"frameworks": [{"name": "X", "kind": "cobol"}]},
                                     "PUT", cookie=ann)[0], 400)


class ProjectsInTheBuilderTests(Installation):
    """FEA-15: the Scenario Builder on its own has projects: each with its own scenario folder, people switch."""

    def test_a_project_gets_its_own_folder_and_people_switch_between_projects(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"type": "robot"}}})
        helpers.write(self.folder / "Scenarios" / "First Flow.json", {"name": "First Flow", "steps": []})
        second = self.tmp / "Second Folder"
        helpers.write(second / "frameworks.json", {"frameworks": {"Web": {"type": "robot"}}})
        helpers.write(second / "Scenarios" / "Second Flow.json", {"name": "Second Flow", "steps": []})
        platform, server, client = self.start("scenario_builder")
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/projects")             # sign-in off: everyone may administer
            page.wait_for_selector("[data-new]", timeout=30000)
            page.fill("[data-new]", "Second")
            page.click("[data-add]")
            page.wait_for_selector("[data-folder='second']", timeout=30000)
            page.fill("[data-folder='second']", str(second))
            page.click("[data-save='second']")
            page.wait_for_function("() => document.querySelector(\"[data-folder='second']\")"
                                   " && document.querySelector(\"[data-folder='second']\").value.includes('Second Folder')"
                                   " && !document.querySelector('.toast.bad')", timeout=30000)
            page.goto(client.base + "/#/scenarios")
            page.reload()                                       # the page reads its projects when it opens
            page.wait_for_selector("#projectSelect", timeout=30000)
            page.select_option("#projectSelect", "second")
            page.wait_for_selector("a[href='#/scenarios/Second%20Flow']", timeout=30000)
            listed = page.locator("#page").inner_text()
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual((platform.projects.get("second")["settings"] or {}).get("scenario.project"), str(second))
        self.assertNotIn("First Flow", listed, "the other project's scenarios are not shown")


if __name__ == "__main__":
    unittest.main()
