"""
Resume and environments (GAP-26): a failed run started again from its failed step with the run's data row,
environment and values; the environment a choice of the run (the project's environments), over frameworks.json and
the data (a column still works for an older scenario); a scenario exported as a file and imported into the project
chosen, a name clash renamed or replaced.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_run_resume -v
"""

import json
import unittest
from urllib.parse import quote

import helpers
from test_one_builder import Installation  # noqa: E402  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
from e2e.runner import plan_scenario  # noqa: E402

SUITE = "*** Test Cases ***\nGood\n    No Operation\nBad\n    Fail    the page did not answer\n"


class Folder(Installation):
    def framework(self, environment=None):
        fw = self.tmp / "Web-Framework"
        helpers.write(fw / "Tests" / "a.robot", SUITE)
        helpers.write(fw / "Test Data" / "Common Test Data.json", {"Data": [
            {"Environment": "QA", "Identifier": "One"}, {"Environment": "PROD", "Identifier": "One"}]})
        entry = {"path": "../Web-Framework", "type": "robot", "identifier": "One"}
        if environment:
            entry["environment"] = environment
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": entry}})

    def scenario(self, name, steps, data=None):
        helpers.write(self.folder / "Scenarios" / f"{name}.json", {"name": name, "steps": steps, **({"data": data} if data else {})})


class EnvironmentTests(Folder):
    def plans(self, name, environment=None):
        frameworks = e2e.config.load_frameworks(self.folder / "frameworks.json")
        scenario = e2e.config.load_scenario(self.folder / "Scenarios" / f"{name}.json", frameworks)
        with e2e.config.within_project(self.folder):
            _, _, plans = plan_scenario(scenario, frameworks, e2e.config.settings(self.folder / "config.json"),
                                        environment=environment)
        return [(p.sheet.get("Environment"), p.sources.get("Environment")) for p in plans]

    def test_the_runs_environment_wins_over_frameworks_json_and_data_but_not_a_steps_own(self):
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]},
                               {"id": "b", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"],
                                "environment": "QA"}])
        self.assertEqual(self.plans("Flow"), [("QA", "frameworks.json"), ("QA", "step")])
        self.assertEqual(self.plans("Flow", "PROD"), [("PROD", "the run's environment"), ("QA", "step")])

    def test_an_older_scenarios_environment_column_still_works(self):
        self.framework()
        self.scenario("Old", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}],
                      data={"Environment": "PROD"})
        self.assertEqual(self.plans("Old"), [("PROD", "scenario data")])

    def test_the_run_form_offers_the_projects_environments_and_the_run_keeps_its_choice(self):
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}])
        platform, server, client = self.start("scenario_builder")
        envs = client.call("/api/e2e/environments")[1]["environments"]
        self.assertEqual([(e["name"], e["frameworks"]) for e in envs], [("PROD", ["Web"]), ("QA", ["Web"])])
        status, run, _ = client.call("/api/e2e/scenarios/Flow/run", {"mode": "run", "environment": "PROD"})
        self.assertEqual(status, 200, run)
        job = self.wait(client, run["job"])
        self.assertEqual(job["status"], "PASS", job["lines"][-20:])
        summary = json.loads((helpers.Path(run["results"]) / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(summary.get("environment"), "PROD")
        sheet = json.dumps(summary["rows"][0]["steps"][0], ensure_ascii=False)
        self.assertIn("PROD", sheet, "the step ran in the run's environment")


class RerunTests(Folder):
    def test_a_failed_run_starts_again_from_its_failed_step_with_its_values(self):
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]},
                               {"id": "b", "framework": "Web", "test": "Tests/a.robot", "tests": ["Bad"]}])
        platform, server, client = self.start("scenario_builder")
        status, run, _ = client.call("/api/e2e/scenarios/Flow/run", {"mode": "run", "environment": "PROD",
                                                                     "values": {"Note": "given"}})
        self.assertEqual(status, 200, run)
        self.assertEqual(self.wait(client, run["job"])["status"], "FAIL")
        listed = next(r for r in client.call("/api/e2e/runs?scenario=Flow")[1]["runs"] if r["job"] == run["job"])
        self.assertEqual(listed["first_failure"]["step"], "b")

        status, again, _ = client.call(f"/api/e2e/runs/{quote(listed['folder'])}/rerun", {})
        self.assertEqual(status, 200, again)
        self.assertEqual((again["from"], again["row"]), ("b", 1))
        params = platform.store.get_job(again["job"])["params"]
        self.assertEqual((params.get("from"), params.get("environment"), params.get("value_names")), ("b", "PROD", ["Note"]))
        self.wait(client, again["job"])
        summary = json.loads((helpers.Path(again["results"]) / "run.json").read_text(encoding="utf-8"))
        ran = [s["id"] for s in summary["rows"][0]["steps"] if s.get("status") != "SKIPPED"]
        self.assertEqual(ran, ["b"], "only the failed step and after")
        self.assertEqual((summary.get("values"), summary.get("environment")), ({"Note": "given"}, "PROD"))

        # the run's own values are kept in memory only: after a restart the person gives them again
        platform.e2e._values.clear()
        status, out, _ = client.call(f"/api/e2e/runs/{quote(listed['folder'])}/rerun", {})
        self.assertEqual((status, out["detail"]["values"]), (409, ["Note"]))
        # a run that passed has nothing to start again from
        self.scenario("Fine", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}])
        run = client.call("/api/e2e/scenarios/Fine/run", {"mode": "run"})[1]
        self.wait(client, run["job"])
        folder = helpers.Path(run["results"]).name
        self.assertEqual(client.call(f"/api/e2e/runs/{quote(folder)}/rerun", {})[0], 409)


class ScreenTests(Folder):
    def test_the_screens_offer_the_environment_the_rerun_and_export_import(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]},
                               {"id": "b", "framework": "Web", "test": "Tests/a.robot", "tests": ["Bad"]}])
        platform, server, client = self.start("scenario_builder")
        run = client.call("/api/e2e/scenarios/Flow/run", {"mode": "run"})[1]
        self.wait(client, run["job"])
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/scenarios")
            page.wait_for_selector("[data-export='Flow']", timeout=30000)
            imports = page.locator("[data-import]").count()
            with page.expect_download() as download:
                page.click("[data-export='Flow']")
            exported = json.loads(helpers.Path(download.value.path()).read_text(encoding="utf-8"))
            page.goto(client.base + "/#/scenarios/Flow/run")
            page.wait_for_selector("[data-env] option[value='PROD']", state="attached", timeout=30000)
            options = page.locator("[data-env] option").all_inner_texts()
            page.goto(client.base + "/#/runs")
            page.wait_for_selector("[data-rerun]", timeout=30000)
            page.click("[data-rerun]")
            page.wait_for_selector(".toast", timeout=30000)
            toast = page.locator(".toast").first.inner_text()
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual(imports, 1)
        self.assertEqual(exported["name"], "Flow")
        self.assertEqual(options, ["each step's own", "PROD", "QA"])
        self.assertIn("Started again from step b", toast)
        jobs = [j for j in platform.store.list_jobs(kind="e2e", limit=10) if (j.get("params") or {}).get("from") == "b"]
        self.assertEqual(len(jobs), 1, "the rerun was queued from the failed step")
        self.wait(client, jobs[0]["id"])

    def test_a_reused_value_shows_its_run_and_time(self):
        """GAP-67: the runs list carries, per skipped step, the run its values came from and when it finished, and the
        runs screen shows them with a link to that run."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}])
        platform, server, client = self.start("scenario_builder")
        run = client.call("/api/e2e/scenarios/Flow/run", {"mode": "run"})[1]
        self.wait(client, run["job"])
        origin = helpers.Path(run["results"])
        newer = origin.parent / "Flow-29991231-120000"
        newer.mkdir()
        (newer / "run.json").write_text(json.dumps({
            "scenario": "Flow", "started": "2999-12-31T12:00:00", "finished": "2999-12-31T12:00:05", "failed_steps": 0,
            "rows": [{"row": 1, "steps": [{"id": "a", "framework": "Web", "title": "Buy", "status": "SKIPPED",
                                           "produced": {"Order": "ORD-7"}, "values_from": origin.name,
                                           "values_at": "2026-11-20T09:08:07"}]}]}), encoding="utf-8")
        listed = client.call("/api/e2e/runs?scenario=Flow")[1]["runs"][0]["detail"][0]
        self.assertEqual((listed["values_from"], listed["values_at"]), (origin.name, "2026-11-20T09:08:07"))
        self.assertIn(quote(origin.name), listed["values_report"])
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/runs")
            page.wait_for_selector("[data-reused='a']", timeout=30000)
            text = page.locator("[data-reused='a']").inner_text()
            href = page.get_attribute("[data-reused='a'] a", "href")
            browser.close()
        self.assertEqual(errors, [])
        self.assertIn("reused from run " + origin.name, text)
        self.assertIn("made 2026-11-20 09:08:07", text)
        self.assertIn("Order: ORD-7", text)
        self.assertIn(quote(origin.name), href)

    def test_the_builder_editions_notice_opens_the_run_in_a_browser(self):
        """ARC-47: in the Scenario Builder edition a run that ended elsewhere is told with a notice whose link opens
        that run's screen (#/runs/<id>), not a source check of the page's script."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.framework(environment="QA")
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}])
        platform, server, client = self.start("scenario_builder")
        run = client.call("/api/e2e/scenarios/Flow/run", {"mode": "run"})[1]
        self.wait(client, run["job"])
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/scenarios")
            page.wait_for_selector("[data-export='Flow']", timeout=30000)
            page.evaluate("""(id) => document.dispatchEvent(new CustomEvent('qeip:live-jobs', { detail: { moved: true,
                active: [], ended: [{ id, status: 'DONE', kind: 'e2e', title: 'Flow run', mine: true }] } }))""", run["job"])
            page.wait_for_selector("#jobNotices .jobnotice a", timeout=5000)
            self.assertEqual(page.get_attribute("#jobNotices .jobnotice a", "href"), f"#/runs/{run['job']}")
            page.click("#jobNotices .jobnotice a")
            page.wait_for_function(f"location.hash === '#/runs/{run['job']}'", timeout=5000)
            page.wait_for_selector("#page h1", timeout=30000)
            self.assertTrue(page.locator("#page").inner_text().strip(), "the run's screen has content")
            browser.close()
        self.assertEqual(errors, [])


class ExportImportTests(Folder):
    def test_a_scenario_goes_out_as_a_file_and_in_to_the_project_chosen(self):
        self.framework(environment="QA")
        steps = [{"id": "a", "framework": "Web", "test": "Tests/a.robot", "tests": ["Good"]}]
        self.scenario("Flow", steps)
        helpers.write(self.folder / "Test Data" / "Flow.json",
                      {"Data": [{"Environment": "QA", "Login": "ann", "Password": "hunter2"}]})
        second = self.tmp / "Second Folder"
        helpers.write(second / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework", "type": "robot"}}})
        (second / "Scenarios").mkdir()
        platform, server, client = self.start("scenario_builder")
        platform.projects.create("Second", "", workspace=False)
        platform.projects.update("second", settings={"scenario.project": str(second)})
        other = {"X-QEIP-Project": "second"}

        status, file, _ = client.call("/api/e2e/scenarios/Flow/export")
        self.assertEqual(status, 200)
        self.assertEqual((file["kind"], file["scenario"]["steps"]), ("VALIQE scenario", steps))

        # into the project chosen only
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": json.dumps(file)}, headers=other)
        self.assertEqual(status, 200, out)
        self.assertTrue((second / "Scenarios" / "Flow.json").is_file())
        self.assertEqual(sorted(p.name for p in (self.folder / "Scenarios").glob("*.json")), ["Flow.json"])

        # ARC-42: its test data sheet goes with it, a secret column's value does not
        self.assertEqual(file["test_data"]["rows"], [{"Environment": "QA", "Login": "ann", "Password": ""}])
        self.assertNotIn("hunter2", json.dumps(file))
        self.assertEqual(out["test_data"], "Flow.json")
        sheet = second / "Test Data" / "Flow.json"
        self.assertEqual(json.loads(sheet.read_text(encoding="utf-8"))["Data"],
                         [{"Environment": "QA", "Login": "ann", "Password": ""}])
        self.assertIn("hunter2", (self.folder / "Test Data" / "Flow.json").read_text(encoding="utf-8"),
                      "the source project's sheet is untouched")
        sheet.write_text(json.dumps({"Data": [{"Environment": "UAT"}]}), encoding="utf-8")   # a clash is kept on replace

        # a name clash asks: another name, or replace
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": file}, headers=other)
        self.assertEqual((status, out["detail"]["clash"]), (409, "Flow"))
        self.assertEqual(client.call("/api/e2e/scenarios/import", {"file": file, "name": "Flow from QA"},
                                     headers=other)[1]["name"], "Flow from QA")
        # ARC-43: the sheet there is asked about as well, whatever its extension: replacing the scenario alone is refused
        (second / "Test Data" / "Flow.xlsx").write_bytes(b"stale")
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": file, "replace": True}, headers=other)
        self.assertEqual((status, out["detail"]["clash"]), (409, "Flow"))
        self.assertEqual(sorted(out["detail"]["test_data"]), ["Flow.json", "Flow.xlsx"])
        self.assertTrue(sheet.is_file(), "nothing moved before the person said so")
        # keeping the data: the scenario is replaced, the sheets stay
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": file, "replace": True, "keep_data": True},
                                     headers=other)
        self.assertEqual((status, out["replaced"], out["test_data"]), (200, True, None))
        self.assertEqual(json.loads(sheet.read_text(encoding="utf-8"))["Data"], [{"Environment": "UAT"}])
        self.assertTrue((second / "Test Data" / "Flow.xlsx").is_file())
        # replacing it: every extension of the old sheet goes (kept aside), the file's sheet is written
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": file, "replace": True, "replace_data": True},
                                     headers=other)
        self.assertEqual((status, out["replaced"]), (200, True))
        self.assertFalse((second / "Test Data" / "Flow.xlsx").exists(), "no stale sheet of another extension is left")
        self.assertTrue(list((second / "Results" / "Deleted Scenarios").glob("Flow-*-data.xlsx")))
        self.assertTrue(list((second / "Results" / "Deleted Scenarios").glob("Flow-*.json")), "the one replaced is kept")
        self.assertTrue(list((second / "Results" / "Deleted Scenarios").glob("Flow-*-data.json")),
                        "the sheet replaced is kept")
        self.assertEqual(json.loads(sheet.read_text(encoding="utf-8"))["Data"][0]["Login"], "ann")

        # a framework the project does not have: refused, nothing written
        bad = {**file, "scenario": {**file["scenario"], "steps": [{**steps[0], "framework": "Elsewhere"}]}}
        status, out, _ = client.call("/api/e2e/scenarios/import", {"file": bad, "name": "Bad"}, headers=other)
        self.assertEqual(status, 422)
        self.assertFalse((second / "Scenarios" / "Bad.json").exists())
        self.assertEqual(client.call("/api/e2e/scenarios/import", {"file": {"kind": "other"}})[0], 400)
        actions = [r["action"] for r in client.call("/api/audit?kind=config&q=scenario_import")[1]]
        self.assertIn("scenario_import", actions)


class RunOrderTests(Folder):
    """NEW-168: the runs are listed in the order they started (the stamp in a run folder's name, the portal's number
    for runs of one second), not by the folders' own times, which move whenever something is written in a folder
    later: a run written a moment ago lists first at once, with what it reused."""

    def write_run(self, folder, produced, values_from=None):
        path = self.folder / "Results" / folder
        helpers.write(path / "run.json", {
            "scenario": "Flow", "started": "2026-11-20T09:08:07", "finished": "2026-11-20T09:08:09", "failed_steps": 0,
            "rows": [{"row": 1, "steps": [{"id": "a", "framework": "Web", "title": "Buy", "status": "PASS",
                                           "produced": produced, "values_from": values_from}]}]})
        return path

    def test_a_run_written_a_moment_ago_lists_first_and_its_values_are_the_latest(self):
        import os
        import time
        from e2e.groups import last_values
        from e2e.server import Studio
        e2e.config.use_project(self.folder)
        older = self.write_run("Flow-20261120-090807", {"Order": "ORD-1"})
        same_second = self.write_run("Flow-20261120-090807-2", {"Order": "ORD-2"})
        newest = self.write_run("Flow-20261130-101010", {"Order": "ORD-3"}, values_from=older.name)
        later = time.time() + 60          # something written in the older runs' folders after the newest was written
        for path in (older, same_second):
            os.utime(path, (later, later))
        listed = Studio().runs("Flow")["runs"]          # at once: no wait between writing and listing
        self.assertEqual([r["folder"] for r in listed], [newest.name, same_second.name, older.name])
        self.assertEqual(listed[0]["detail"][0]["values_from"], older.name)
        self.assertEqual(last_values("Flow", self.folder / "Results")[1]["a"]["produced"], {"Order": "ORD-3"},
                         "the values reused next come from the newest run as well")


class RunFolderNameTests(unittest.TestCase):
    def test_runs_in_one_second_get_distinct_folders_named_from_the_time_with_no_counter(self):
        """NEW-205: a run folder is named from its time; a second run in the same second takes the time to the
        millisecond, never -2; a folder an older version made as -2 is left alone."""
        import re
        import tempfile
        from datetime import datetime
        from pathlib import Path
        from unittest import mock
        from qeip import e2e_bridge
        fixed = datetime(2026, 12, 1, 9, 8, 7, 500000)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(e2e_bridge, "datetime") as clock:
            clock.now.return_value = fixed
            (Path(tmp) / "Flow-20261201-090807-2").mkdir()
            made = [e2e_bridge.E2EBuilder._run_folder(Path(tmp), "Flow") for _ in range(3)]
            names = [f.name for f in made]
            self.assertEqual(len(set(names)), 3)
            self.assertEqual(names[0], "Flow-20261201-090807")
            for n in names[1:]:
                self.assertRegex(n, r"^Flow-\d{8}-\d{6}-\d{3}$")
                self.assertFalse(n.endswith(("-2", "-3")), n)
            self.assertTrue((Path(tmp) / "Flow-20261201-090807-2").is_dir(), "the older folder stays")


class VersionsBinTests(unittest.TestCase):

    def test_two_deletes_in_one_second_keep_both_histories(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from e2e import versions
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_folder = tmp / "bin"
            for text in ("first", "second"):
                source = tmp / "history"
                source.mkdir()
                (source / "v1.json").write_text(text, encoding="utf-8")
                with mock.patch.object(versions, "folder", lambda name: source):
                    self.assertTrue(versions.removed("Flow", bin_folder, "20260101-000000"))
            kept = sorted(p.read_text(encoding="utf-8") for p in bin_folder.glob("Flow-*-versions/v1.json"))
            self.assertEqual(kept, ["first", "second"])


if __name__ == "__main__":
    unittest.main()


class OtherRunFolderTests(unittest.TestCase):
    """NEW-205: the selfheal run folder, the health check folder and the learning measure folder take the time to the
    millisecond on a clash in one second, never ~2."""

    def _clock(self, module):
        import time
        from unittest import mock
        clock = mock.Mock(wraps=time)
        clock.strftime = lambda fmt: "20261201-090807"
        return mock.patch.object(module, "time", clock)

    def test_selfheal_run_folders_in_one_second(self):
        import re
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from qeip import commands
        with tempfile.TemporaryDirectory() as tmp:
            builder = object.__new__(commands.CommandBuilder)
            builder.paths = SimpleNamespace(data=Path(tmp))
            (Path(tmp) / "selfheal_runs" / "20261201-090807~2").mkdir(parents=True)
            with self._clock(commands):
                made = [builder.selfheal_folder() for _ in range(3)]
            self.assertEqual(len({f.name for f in made}), 3)
            self.assertEqual(made[0].name, "20261201-090807")
            for f in made[1:]:
                self.assertRegex(f.name, r"^\d{8}-\d{6}-\d{3}$")
            self.assertTrue((Path(tmp) / "selfheal_runs" / "20261201-090807~2").is_dir(), "an older one stays")

    def test_health_check_folders_in_one_second(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from qeip import crawl_health
        with tempfile.TemporaryDirectory() as tmp:
            ch = object.__new__(crawl_health.CrawlHealth)
            ch.records = SimpleNamespace(folder=lambda *a: Path(tmp))
            ch.paths = SimpleNamespace(platform=Path(tmp))
            ch.plan = lambda *a: {"urls": ["u"]}
            (Path(tmp) / "demo" / "20261201-090807~2").mkdir(parents=True)
            with self._clock(crawl_health):
                made = [ch.prepare("demo")[1] for _ in range(3)]
            self.assertEqual(len({f.name for f in made}), 3)
            self.assertEqual(made[0].name, "20261201-090807")
            for f in made[1:]:
                self.assertRegex(f.name, r"^\d{8}-\d{6}-\d{3}$")
