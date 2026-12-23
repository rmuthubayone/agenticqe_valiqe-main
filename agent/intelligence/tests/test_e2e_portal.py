"""The Automation Scenario Builder across frameworks in the portal: its API under /api/e2e (qeip/e2e_bridge.py over
the e2e package) and its screens in a headless browser (Playwright; skipped without it), on the two small frameworks
of test_e2e_engine.py, in a temporary scenario project (setting scenario.project) and a throwaway repository. Runs are
portal jobs (kind e2e). Ported from the E2E-Framework project's tests/test_server.py.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_portal -v
"""
import base64
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402  (sets E2E_PROJECT and the import path)

import e2e.config  # noqa: E402
from e2e import datasheet  # noqa: E402
from qeip.api import Platform, register_routes  # noqa: E402
from qeip.web import Router, make_server  # noqa: E402

UI = helpers.PLATFORM / "ui"


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-page-"))
        cls.frameworks_file = make_frameworks(cls.tmp)
        if cls.frameworks_file is None:
            raise unittest.SkipTest("no framework with Resources/Data.resource (a framework of E2E_PROJECT with the data layer)")
        for folder in ("Scenarios", "Test Data", "Results"):
            (cls.tmp / folder).mkdir()
        cls.project = e2e.config.PROJECT
        os.environ["BETA_TOKEN"] = "s3cret"
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.p = Platform(cls.paths, start_threads=False)
        # a job gets a secret-looking variable only when it is named (SEC-19): the scenario's token is
        cls.p.settings.save({"scenario.project": str(cls.tmp), "jobs.secret_names": "BETA_TOKEN"})
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._repo.__exit__(None, None, None)
        e2e.config.use_project(cls.project)
        os.environ.pop("BETA_TOKEN", None)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_project_and_audit(self):
        """The project is the setting's; a scenario created through the portal is audited."""
        self.assertEqual(self.p.e2e.project(), self.tmp.resolve())
        self.assertEqual(self.call("/api/e2e/scenarios", {"name": "Audited"})[0], 200)
        rows = self.p.store._db.execute("SELECT action, target FROM audit WHERE action LIKE 'scenario_%'").fetchall()
        self.assertIn(("scenario_created", "Audited"), [tuple(r) for r in rows])      # the scenario made, by name
        self.assertEqual(self.call("/api/e2e/scenarios/Audited/delete", {})[0], 200)

    def call(self, path, body=None, method=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data else "GET"),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def wait(self, job):
        end = time.monotonic() + 180        # a deadline, not a count of polls: a slow poll under load counts too
        while time.monotonic() < end:
            status, j = self.call(f"/api/e2e/jobs/{job}")
            if j["status"] != "RUNNING":
                return j
            time.sleep(0.5)
        self.fail("the run did not finish")

    def test_api(self):
        status, lib = self.call("/api/e2e/library")
        self.assertEqual(status, 200)
        ids = {i["id"] for i in lib["items"]}
        self.assertIn("Alpha|Test|Tests/Shop/Buy :: Buy", ids)
        self.assertIn("Beta|Keyword|Ship Order", ids)
        ship = next(i for i in lib["items"] if i["name"] == "Ship Order")
        self.assertEqual((ship["args"], ship["returns"], ship["reads"]), ([{"name": "order", "default": None}], True, ["Carrier"]))
        buy = next(i for i in lib["items"] if i["name"] == "Tests/Shop/Buy :: Buy")
        self.assertEqual([c["text"] for c in buy["components"]][1:], ["${order}=    Place Order    ${product}",
                                                                      "${local_total}=    Set Variable    42.50", "Log    ${CURDIR}"])

        self.assertEqual(self.call("/api/e2e/scenarios", {"name": "a/b"})[0], 400)
        status, created = self.call("/api/e2e/scenarios", {"name": "Api Flow", "description": "made by the test"})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("/api/e2e/scenarios", {"name": "Api Flow"})[0], 409)
        status, sc = self.call("/api/e2e/scenarios/Api%20Flow")
        self.assertEqual((sc["items"], sc["description"]), ([], "made by the test"))

        items = [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy", "args": []},
                 {"id": "beta1", "framework": "Beta", "type": "Keyword", "name": "Ship Order", "args": ["{{Order Number}}"],
                  "assign": "Shipment"},
                 {"id": "beta1", "framework": "Beta", "type": "Keyword", "name": "Check Token", "args": ["{{secret:Beta Token}}"]}]
        scenario = {**sc, "items": items, "data": {"Product": "P5", "Email": "e@x.y"}}
        status, state = self.call("/api/e2e/state", {"scenario": scenario})
        self.assertEqual([(s["Step ID"], s["Status"]) for s in state["steps"]], [("alpha1", "OK"), ("beta1", "OK")])
        self.assertEqual(state["steps"][1]["First Row"], 1)
        self.assertEqual(state["steps"][1]["Last Row"], 2)

        status, saved = self.call("/api/e2e/scenarios/Api%20Flow", {"scenario": scenario, "updated": sc["updated"]}, "PUT")
        self.assertEqual(status, 200, saved)
        content = json.loads((self.tmp / "Scenarios" / "Api Flow.json").read_text(encoding="utf-8"))
        self.assertEqual(content["steps"][1]["keywords"][0], {"keyword": "Ship Order", "args": ["{{Order Number}}"],
                                                              "assign": "Shipment"})
        self.assertEqual(self.call("/api/e2e/scenarios/Api%20Flow", {"scenario": scenario, "updated": 1}, "PUT")[0], 409)

        status, back = self.call("/api/e2e/scenarios/Api%20Flow")
        self.assertEqual([(i["id"], i["name"]) for i in back["items"]], [(i["id"], i["name"]) for i in items])

        # the page's test data: the columns it needs from outside, written in the config's format (json)
        status, data = self.call("/api/e2e/scenarios/Api%20Flow/testdata")
        self.assertEqual(data["file"], "Api Flow.json")
        status, written = self.call("/api/e2e/scenarios/Api%20Flow/testdata", {"rows": [{"Product": "P8", "Email": "a@b.c"}]}, "PUT")
        self.assertEqual(status, 200, written)
        self.assertTrue((self.tmp / "Test Data" / "Api Flow.json").is_file())

        status, run = self.call("/api/e2e/scenarios/Api%20Flow/run", {"mode": "run", "browser": "headless"})
        self.assertEqual(status, 200, run)
        job = self.wait(run["job"])
        status, portal_job = self.call(f"/api/jobs/{run['job']}")
        self.assertIn("--browser", portal_job["command"], "the Run tab's Headed reaches the run")
        self.assertEqual(job["status"], "PASS", "\n".join(self.call(f"/api/e2e/jobs/{run['job']}")[1]["lines"][-30:]))
        status, runs = self.call("/api/e2e/runs?scenario=Api%20Flow")
        self.assertEqual(runs["runs"][0]["status"], "PASS")
        self.assertEqual(runs["runs"][0]["detail"][0]["produced"]["Order Number"], "ORD-P8")   # from the data sheet
        log = urllib.request.urlopen(self.base + runs["runs"][0]["log"])
        self.assertEqual(log.status, 200)

        # the data sheet to fill in (Excel, though the config says json), filled in and uploaded
        with urllib.request.urlopen(self.base + "/api/e2e/scenarios/Api%20Flow/testdata/download?format=excel") as response:
            self.assertIn("spreadsheetml", response.headers["Content-Type"])
            downloaded = self.tmp / "filled.xlsx"
            downloaded.write_bytes(response.read())
        self.assertEqual(datasheet.read_rows(downloaded)[0]["Product"], "P8")
        datasheet.write_sheet(downloaded, [{"Product": "P9", "Email": "u@p.l", "Extra": "x"}, {"Product": "P10"}])
        status, up = self.call("/api/e2e/scenarios/Api%20Flow/testdata/upload",
                               {"file": "filled.xlsx", "content": base64.b64encode(downloaded.read_bytes()).decode()})
        self.assertEqual((status, up["rows"], up["file"], up["unknown"]), (200, 2, "Api Flow.json", ["Extra"]), up)
        status, data = self.call("/api/e2e/scenarios/Api%20Flow/testdata")
        self.assertEqual([r["Product"] for r in data["rows"]], ["P9", "P10"])
        self.assertEqual(self.call("/api/e2e/scenarios/Api%20Flow/testdata/upload", {"file": "x.csv", "content": ""})[0], 400)

        status, copy = self.call("/api/e2e/scenarios/Api%20Flow/copy", {})
        self.assertEqual(copy["name"], "Api Flow (copy)")
        status, dupes = self.call("/api/e2e/duplicates")
        self.assertIn(({"Api Flow", "Api Flow (copy)"}, "identical"), [({d["Scenario"], d["Match"]}, d["Kind"]) for d in dupes["pairs"]])
        status, sc2 = self.call(f"/api/e2e/scenarios/{quote('Api Flow (copy)')}")
        status, renamed = self.call(f"/api/e2e/scenarios/{quote('Api Flow (copy)')}",
                                    {"scenario": {**sc2, "name": "Renamed"}, "updated": sc2["updated"]}, "PUT")
        self.assertEqual(renamed["name"], "Renamed")
        self.assertFalse((self.tmp / "Scenarios" / "Api Flow (copy).json").exists())
        self.assertEqual(self.call("/api/e2e/scenarios/Renamed/delete", {})[0], 200)
        self.assertTrue(list((self.tmp / "Results" / "Deleted Scenarios").glob("Renamed-*.json")))

    def test_deleting_a_scenario_bins_its_test_data_sheets(self):
        self.make("Gone Flow", [])
        data = self.tmp / "Test Data"
        for ext in (".json", ".xlsx"):
            (data / f"Gone Flow{ext}").write_text("x", encoding="utf-8")
        (data / "Other Flow.json").write_text("x", encoding="utf-8")
        self.assertEqual(self.call("/api/e2e/scenarios/Gone%20Flow/delete", {})[0], 200)
        bin_ = self.tmp / "Results" / "Deleted Scenarios"
        self.assertEqual([p.name for p in data.glob("Gone Flow.*")], [])
        self.assertTrue((data / "Other Flow.json").is_file())
        self.assertEqual(len(list(bin_.glob("Gone Flow-*-data.json"))), 1)
        self.assertEqual(len(list(bin_.glob("Gone Flow-*-data.xlsx"))), 1)
        self.assertEqual(len(list(bin_.glob("Gone Flow-*.json"))) - 1, 1)

    def make(self, name, items):
        status, sc = self.call("/api/e2e/scenarios", {"name": name})
        self.assertEqual(status, 200, sc)
        status, sc = self.call(f"/api/e2e/scenarios/{quote(name)}")
        status, saved = self.call(f"/api/e2e/scenarios/{quote(name)}", {"scenario": {**sc, "items": items}, "updated": sc["updated"]}, "PUT")
        self.assertEqual(status, 200, saved)

    def test_several_scenarios_as_one_job_side_by_side(self):
        """GAP-27: a "scenarios" job (a schedule's) runs the independent scenarios side by side; each run has its
        own folder in the runs list, with the job."""
        names = ["Side One", "Side Two"]
        for name in names:
            self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                              "args": []}])
            file = self.tmp / "Scenarios" / f"{name}.json"
            file.write_text(json.dumps({**json.loads(file.read_text(encoding="utf-8")), "independent": True}),
                            encoding="utf-8")
        job_id = self.p.submit("scenarios", {"scenarios": names, "parallel": 2, "mode": "dry"})[0]
        job = self.wait(job_id)
        self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
        self.assertTrue(any("Side by side" in line for line in job["lines"]))
        end = time.monotonic() + 60         # the finish hook writes it just after the job is DONE (TST-07: wait on
        summary = self.p.store.get_job(job_id)["summary"]   # the summary itself, not a fixed ten seconds)
        while not summary and time.monotonic() < end:
            time.sleep(0.1)
            summary = self.p.store.get_job(job_id)["summary"]
        self.assertEqual([(r["scenario"], r["status"]) for r in summary["scenarios"]], [(n, "PASS") for n in names])
        status, runs = self.call("/api/e2e/runs")
        mine = [r for r in runs["runs"] if r.get("job") == job_id]
        self.assertEqual(sorted(r["scenario"] for r in mine), names)
        for name in names:
            self.assertEqual(self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})[0], 200)

    def test_the_lists_batch_runs_one_after_the_other(self):
        """The Scenarios list's Run selected (POST /api/e2e/runs/batch): the ticked scenarios as one job, one after
        the other even when marked independent (no "parallel" from the request), each with its own run folder."""
        self.assertEqual(self.call("/api/e2e/runs/batch", {"scenarios": "Batch One"})[0], 400)
        self.assertEqual(self.call("/api/e2e/runs/batch", {"scenarios": ["No Such"], "mode": "dry"})[0], 404)
        names = ["Batch One", "Batch Two"]
        for name in names:
            self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                              "args": []}])
            file = self.tmp / "Scenarios" / f"{name}.json"
            file.write_text(json.dumps({**json.loads(file.read_text(encoding="utf-8")), "independent": True}),
                            encoding="utf-8")
        try:
            status, run = self.call("/api/e2e/runs/batch", {"scenarios": names, "mode": "dry", "parallel": 2})
            self.assertEqual(status, 200, run)
            self.assertEqual(len(run["results"]), 2)
            self.assertEqual(self.p.store.get_job(run["job"])["params"]["parallel"], 1)
            job = self.wait(run["job"])
            self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
            self.assertFalse(any("Side by side" in line for line in job["lines"]))
            status, runs = self.call("/api/e2e/runs")
            self.assertEqual(sorted(r["scenario"] for r in runs["runs"] if r.get("job") == run["job"]), names)
        finally:
            for name in names:
                self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})

    def test_run_from_the_scenarios_list_in_a_browser(self):
        """The Scenarios list: no Frameworks or Changed column; Run on a row shows its result beside it; ticked rows
        run one after the other with Run selected; a persona's user has no Export, Copy or Delete there."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        names = ["List One", "List Two"]
        for name in names:
            self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                              "args": []}])
            self.call(f"/api/e2e/scenarios/{quote(name)}/testdata", {"rows": [{"Product": "P8", "Email": "a@b.c"}]}, "PUT")
        errors = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page(viewport={"width": 1400, "height": 1000})
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.base + "/#/asb/scenario")
                row = lambda n: page.locator(f"tr[data-scenario='{n}']")      # noqa: E731
                row("List One").wait_for()
                heads = [h.strip() for h in page.locator(".card table thead th").all_inner_texts()]
                self.assertNotIn("Frameworks", heads)
                self.assertNotIn("Changed", heads)
                self.assertEqual(heads[:8], ["", "Scenario", "Test Data", "Steps", "Status", "Last run", "Run", "Report"])
                self.assertEqual(page.locator(".card thead th").first.locator("[data-pickall]").count(), 1)   # Select all
                self.assertEqual(row("List One").locator("[data-export]").count(), 1)
                self.assertEqual(page.locator("[data-new], [data-import]").count(), 2, "those who keep scenarios: New and Import")
                self.assertTrue(page.locator("[data-runpicked]").is_disabled())

                # Test Data on a row (owner, 10 Dec): the scenario's sheet as a grid below the list, without
                # Environment and Identifier; a row more, Save, download and upload; its button again closes it
                panel = page.locator("[data-datapanel='List One']")
                row("List One").locator("[data-testdata]").click()
                panel.locator(".datagrid").wait_for()
                shown = [h.strip() for h in panel.locator(".datagrid thead th").all_inner_texts()]
                self.assertTrue({"Product", "Email"} <= {h.split("\n")[0].replace("needed", "").strip() for h in shown}, shown)
                self.assertFalse([h for h in shown if h.startswith(("Environment", "Identifier"))], shown)
                self.assertEqual(panel.locator("[data-r='0'][data-c='Product']").input_value(), "P8")
                self.assertTrue(panel.locator("[data-savedata]").is_disabled(), "nothing to save yet")
                self.assertEqual(panel.locator("[data-download], [data-upload]").count(), 2)
                self.assertEqual(row("List One").locator("[data-testdata]").get_attribute("aria-expanded"), "true")
                panel.locator("[data-r='0'][data-c='Product']").fill("P9")
                panel.locator("[data-addrow]").click()
                self.assertEqual(panel.locator(".datagrid tbody tr").count(), 2)
                panel.locator("[data-r='1'][data-c='Email']").fill("c@d.e")
                more = panel.locator("[data-morefields]")
                if more.count():                       # the other values the steps read: columns to give them in
                    before = panel.locator(".datagrid thead th").count()
                    more.click()
                    self.assertGreater(panel.locator(".datagrid thead th").count(), before)
                    self.assertEqual(panel.locator("[data-r='0'][data-c='Product']").input_value(), "P9", "what was typed stays")
                panel.locator("[data-savedata]").click()
                page.locator("[data-datapanel] [data-savedata]:disabled").wait_for()
                status, kept = self.call(f"/api/e2e/scenarios/{quote('List One')}/testdata")
                self.assertEqual([(r.get("Product"), r.get("Email")) for r in kept["rows"]], [("P9", "a@b.c"), ("P9", "c@d.e")])
                self.assertEqual({c["name"] for c in kept["columns"]} - {"Environment", "Identifier"}, {"Product", "Email"},
                                 "a field of more fields left empty is no column")
                # another scenario's takes its place; unsaved changes are asked about before it closes
                row("List Two").locator("[data-testdata]").click()
                page.locator("[data-datapanel='List Two'] .datagrid").wait_for()
                self.assertEqual(page.locator("[data-datapanel]").count(), 1)
                page.locator("[data-datapanel='List Two'] [data-r='0'][data-c='Product']").fill("unsaved")
                row("List Two").locator("[data-testdata]").click()
                page.locator("[data-ok]").click()                       # "Close it without saving?"
                page.locator("[data-datapanel]").wait_for(state="detached")
                self.assertEqual(row("List Two").locator("[data-testdata]").get_attribute("aria-expanded"), "false")
                status, kept = self.call(f"/api/e2e/scenarios/{quote('List Two')}/testdata")
                self.assertEqual(kept["rows"][0]["Product"], "P8", "not saved")
                # one row again, as the runs below expect
                version = self.call(f"/api/e2e/scenarios/{quote('List One')}/testdata")[1]["version"]
                self.call(f"/api/e2e/scenarios/{quote('List One')}/testdata",
                          {"rows": [{"Product": "P8", "Email": "a@b.c"}], "version": version}, "PUT")

                row("List One").locator("[data-runone]").click()
                page.wait_for_selector("[data-runbox] .runprogress")
                row("List One").locator("[data-status] >> text=PASS").wait_for(timeout=180000)
                self.assertEqual(row("List One").locator("[data-report] a", has_text="report").count(), 1)
                row("List One").locator("[data-runone]:not([disabled])").wait_for(timeout=15000)   # its run over: Run again

                page.check("[data-pickall]")            # every row on the list (other tests' scenarios too)
                rows = page.locator("[data-pick]").count()
                self.assertEqual(page.locator("[data-runpicked]").inner_text().strip(), f"▶ Run selected ({rows})")
                page.uncheck("[data-pickall]")
                for name in names:
                    row(name).locator("[data-pick]").check()
                self.assertEqual(page.locator("[data-runpicked]").inner_text().strip(), "▶ Run selected (2)")
                page.click("[data-runpicked]")
                page.wait_for_selector("[data-batch] >> text=Batch of 2 scenarios")
                page.locator("[data-batch] [data-st] >> text=PASS").wait_for(timeout=180000)
                for name in names:
                    row(name).locator("[data-status] >> text=PASS").wait_for(timeout=30000)
                status, runs = self.call("/api/e2e/runs")
                batch = [r for r in runs["runs"] if r["scenario"] in names and r.get("job")]
                self.assertEqual(len({r["job"] for r in batch}), 2, "one job for Run, one for the batch")

                # a persona's user (the list's answer names one): no Export, Copy or Delete
                def with_persona(route):
                    answer = route.fetch()
                    route.fulfill(response=answer, json={**answer.json(), "persona": {"id": "p1", "name": "Sales desk"}})
                page.route("**/api/e2e/scenarios", with_persona)
                page.reload()
                page.wait_for_selector("[data-persona-note]")
                self.assertEqual(page.locator("tr[data-scenario] :is([data-export], [data-copy], [data-del])").count(), 0)
                self.assertEqual(page.locator("[data-new], [data-import], [data-import-file]").count(), 0, "no New or Import")
                self.assertEqual(page.locator("#page a[href$='dupscen']").count(), 0, "no duplicate checker link on the page")
                self.assertEqual(row("List One").locator("td").count(), 8, "no column left for them")
                self.assertEqual(row("List One").locator("[data-runone]").count(), 1)
                # nor on the scenario's own page (its answer names the persona too); Run stays
                page.unroute("**/api/e2e/scenarios")
                page.route("**/api/e2e/scenarios/List%20One", with_persona)
                page.goto(self.base + "/#/asb/scenario/List%20One")
                page.wait_for_selector("[data-hrun]")
                self.assertEqual(page.locator("[data-head] :is([data-copy], [data-del])").count(), 0)
                page.unroute("**/api/e2e/scenarios/List%20One")
                page.reload()                          # without a persona: both are there
                page.wait_for_selector("[data-head] [data-del]")
                self.assertEqual(page.locator("[data-head] [data-copy]").count(), 1)
                # an Executor (no persona; their role runs scenarios, changes none): no Export, Copy or Delete either
                from qeip.permissions import BUILTIN_ROLES
                def as_executor(route):
                    answer = route.fetch()
                    s = answer.json()
                    mine = [{**x, "role": "executor", "roles": ["executor"]} for x in s.get("projects") or []]
                    route.fulfill(response=answer, json={**s, "auth": True, "user": {
                        "name": "ex", "display": "", "platform_admin": False, "must_change": False,
                        "project": mine[0]["id"] if mine else None, "project_name": mine[0].get("name") if mine else None,
                        "role": "executor", "roles": ["executor"], "role_name": "Executor",
                        "perms": BUILTIN_ROLES["executor"]["permissions"], "projects": mine, "asked": None, "preferences": {}}})
                page.route("**/api/session", as_executor)
                page.goto(self.base + "/#/asb/scenario")
                page.reload()
                row("List One").locator("[data-runone]").wait_for()
                self.assertEqual(page.locator("tr[data-scenario] :is([data-export], [data-copy], [data-del])").count(), 0)
                self.assertEqual(page.locator("[data-new], [data-import], [data-import-file]").count(), 0, "no New or Import")
                self.assertEqual(page.locator("#page a[href$='dupscen']").count(), 0, "no duplicate checker link on the page")
                self.assertEqual(row("List One").locator("td").count(), 8, "no column left for them")
                self.assertTrue(row("List One").locator("[data-runone]").is_enabled(), "Run stays")
                # they fill in the test data (owner, 10 Dec): the grid is theirs to edit
                row("List One").locator("[data-testdata]").click()
                page.locator("[data-datapanel='List One'] .datagrid").wait_for()
                self.assertTrue(page.locator("[data-datapanel] [data-addrow]").is_enabled())
                self.assertTrue(page.locator("[data-datapanel] [data-r='0'][data-c='Product']").is_editable())
                row("List One").locator("[data-testdata]").click()
                page.locator("[data-datapanel]").wait_for(state="detached")
                # what serves the other modules is not there: the application card, the environment, Crawl / Build /
                # Run tests, Export; nor Same fields (they keep none)
                for gone in ("#appcard", "#envSelect", "header [data-quick=crawl]", "header [data-quick=build]",
                             "header [data-quick=run]", "#exportBtn"):
                    self.assertFalse(page.locator(gone).is_visible(), gone)
                self.assertTrue(page.locator("#trayBtn").is_visible(), "Jobs stays")
                self.assertNotIn("POWERED", page.locator(".brand").inner_text().upper(), "the logo alone, no words")
                self.assertEqual(page.locator("#version").count(), 0, "no product name and version line (owner, 10 Dec)")
                self.assertNotIn("VALIQE 1.", page.locator("aside").first.inner_text(), "nor anywhere in the side bar")
                self.assertEqual(page.locator("#nav a", has_text="Same fields").count(), 0)
                self.assertEqual(page.locator("#nav a", has_text="Scenarios").count(), 1)
                page.goto(self.base + "/#/asb/scenario/List%20One")
                page.wait_for_selector("[data-head] [data-readonly]")
                self.assertEqual(page.locator("[data-head] :is([data-copy], [data-del])").count(), 0)
                self.assertTrue(page.locator("[data-hrun]").is_enabled(), "Run stays")
                page.unroute("**/api/session")
                page.reload()
                page.wait_for_selector("[data-head] [data-del]")           # the made-up Executor gone: back
                # a persona's user (their role keeps fields, their persona leaves Same fields out, owner 9 Dec): not in
                # the side bar, and its address says it is not for them; the duplicate checker the same
                def as_persona_user(route):
                    answer = route.fetch()
                    s = answer.json()
                    mine = [{**x, "role": "scenario_tester", "roles": ["scenario_tester"]} for x in s.get("projects") or []]
                    route.fulfill(response=answer, json={**s, "auth": True, "user": {
                        "name": "pu", "display": "", "platform_admin": False, "must_change": False,
                        "project": mine[0]["id"] if mine else None, "project_name": mine[0].get("name") if mine else None,
                        "role": "scenario_tester", "roles": ["scenario_tester"], "role_name": "Scenario tester",
                        "perms": ["asb.view", "asb.run", "asb.scenario", "asb.testdata", "asb.fields", "exec.logs"],
                        "persona": "Sales desk", "projects": mine, "asked": None, "preferences": {}}})
                page.route("**/api/session", as_persona_user)
                page.goto(self.base + "/#/asb/scenario")
                page.reload()
                row("List One").locator("[data-runone]").wait_for()
                self.assertEqual(page.locator("#nav a", has_text="Same fields").count(), 0)
                self.assertEqual(page.locator("#nav a", has_text="Duplicate scenario checker").count(), 0)
                self.assertEqual(page.locator("#nav a", has_text="Scenarios").count(), 1)
                for address in ("#/asb/fields", "#/asb/dupscen"):
                    page.goto(self.base + "/" + address)
                    page.wait_for_selector("#page .note")
                    self.assertIn("not for a persona's users", page.locator("#page .note").inner_text(), address)
                page.unroute("**/api/session")
                page.goto(self.base + "/#/asb/fields")
                page.reload()
                page.locator("#nav a", has_text="Same fields").wait_for()          # without a persona: in the side bar again
                self.assertEqual(page.locator("#page .note", has_text="not for a persona").count(), 0, "and it opens")
                page.goto(self.base + "/#/asb/scenario/List%20One")
                page.wait_for_selector("[data-head] [data-del]")

                # the person's own steps (as a persona's user sees them): Manual or Auto set on the row itself, kept
                # (PUT .../my-steps, answered here as the server would), and the row's Run uses it without asking
                hand = {"steps": ["alpha1"], "list": [{"id": "alpha1", "no": 1, "title": "Buy"}], "auto": [], "persona": "Sales desk"}
                def with_hand(route):
                    answer = route.fetch()
                    data = answer.json()
                    route.fulfill(response=answer, json={**data, "scenarios": [{**x, **({"by_hand": hand} if x["name"] == "List One" else {})}
                                                                              for x in data["scenarios"]]})
                kept = []
                def my_steps(route):
                    kept.append(route.request.post_data_json)
                    route.fulfill(json={**hand, "auto": kept[-1]["auto_steps"]})
                page.route("**/api/e2e/scenarios", with_hand)
                page.route("**/api/e2e/scenarios/List%20One/my-steps", my_steps)
                sent = []
                page.on("request", lambda r: sent.append(r.post_data_json) if r.method == "POST" and r.url.endswith("/List%20One/run") else None)
                page.goto(self.base + "/#/asb/scenario")
                line = row("List One").locator("[data-handline]")
                self.assertIn("Buy", line.inner_text(), "the step by its name")
                self.assertNotIn("Your steps", line.inner_text())
                self.assertTrue(line.locator("input[value=manual]").is_checked(), "Manual unless chosen")
                line.locator("input[value=auto]").check()
                page.wait_for_selector(".toast >> text=Saved")
                self.assertEqual(kept, [{"auto_steps": ["alpha1"]}])
                self.assertTrue(line.locator("input[value=auto]").is_checked(), "as kept")
                self.assertEqual(sent, [], "a choice runs nothing")
                row("List One").locator("[data-runone]").click()
                page.wait_for_selector("[data-runbox] .runprogress")
                self.assertEqual(page.locator(".dialog >> text=Manual or Auto in this run").count(), 0, "chosen on the row: not asked")
                self.assertEqual(sent[-1]["auto_steps"], ["alpha1"])
                row("List One").locator("[data-status] >> text=PASS").wait_for(timeout=180000)
                page.unroute("**/api/e2e/scenarios")
                page.unroute("**/api/e2e/scenarios/List%20One/my-steps")
                # the scenario's page: its Run tab says them, its Run asks; Cancel runs nothing
                def page_hand(route):
                    answer = route.fetch()
                    route.fulfill(response=answer, json={**answer.json(), "by_hand": {**hand, "auto": ["alpha1"]}})
                page.route("**/api/e2e/scenarios/List%20One", page_hand)
                page.goto(self.base + "/#/asb/scenario/List%20One/run")
                page.wait_for_selector("[data-handnote] >> text=Buy: Auto")
                self.assertNotIn("Your steps", page.locator("[data-handnote]").inner_text())
                before = len(sent)
                page.click("[data-hrun]")
                page.wait_for_selector(".dialog >> text=Manual or Auto in this run")
                self.assertIn("Buy", page.locator(".dialog .handchoice").inner_text(), "the step by its name")
                self.assertTrue(page.locator(".dialog input[value=auto]").is_checked(), "the last choice comes ticked")
                page.click(".dialog [data-close]")
                page.wait_for_timeout(500)
                self.assertEqual(len(sent), before, "closed: nothing runs")
                page.unroute("**/api/e2e/scenarios/List%20One")

                # a run in progress that waits for a step done by hand (owner, 10 Dec: Continue was gone once the
                # screen was left): the list and the scenario's Run tab follow it again when they open, Continue
                # with it. The run is made up here: the list of runs names it, its job answers as a waiting one.
                waiting = {"folder": "List Two-waiting", "scenario": "List Two", "started": "2030-01-01T10:00:00",
                           "status": "RUNNING", "job": "J-waits", "by": None, "detail": [], "steps": 0, "failed": 0,
                           "skipped": 0, "dry": False, "interrupted": False, "first_failure": None}
                def with_waiting(route):
                    answer = route.fetch()
                    route.fulfill(response=answer, json={**answer.json(), "runs": [waiting] + answer.json()["runs"]})
                job_asks = []
                def waiting_job(route):
                    job_asks.append(route.request.url)
                    since = "since=0" in route.request.url
                    route.fulfill(json={
                        "id": "J-waits", "scenario": "List Two", "scenarios": None, "mode": "run", "status": "RUNNING",
                        "rc": None, "started": 1, "finished": None, "results": "", "selfheal": None, "count": 3,
                        "lines": ["--- 01 alpha1 [Alpha] Buy", "    MANUAL   done by ann", "    MANUAL   waiting for ann to do steps alpha1 by hand and press Continue (at most 120 min)"] if since else [],
                        "by_hand": {"steps": ["alpha1"], "persona": "Sales desk"},
                        **({"steps": [{"id": "alpha1", "title": "Buy", "framework": "Alpha"}], "usual": {}} if since else {})})
                continued = []
                def waiting_manual(route):
                    if route.request.method == "POST":
                        continued.append(route.request.post_data_json)
                        return route.fulfill(json={"continued": True})
                    route.fulfill(json={"waiting": [] if continued else [{
                        "step": "alpha1", "steps": [{"id": "alpha1", "title": "Buy"}], "values": [], "persona": "Sales desk",
                        "by": "ann", "within": 7200, "asked_at": 1893492000}]})
                page.route("**/api/e2e/runs?latest=1", with_waiting)
                page.route("**/api/e2e/runs?scenario=List%20Two", with_waiting)
                page.route("**/api/e2e/jobs/J-waits?*", waiting_job)
                page.route("**/api/e2e/jobs/J-waits/manual", waiting_manual)
                page.route("**/api/e2e/jobs/J-waits/continue", waiting_manual)
                page.route("**/api/e2e/jobs/J-waits/selfheal", lambda route: route.fulfill(json={}))
                page.goto(self.base + "/#/asb/scenario")
                page.reload()
                page.wait_for_selector("[data-runbox] [data-manual-panel] [data-continue]")
                self.assertIn("Buy", page.locator("[data-runbox] [data-manual-panel]").inner_text())
                self.assertTrue(row("List Two").locator("[data-runone]").is_disabled(), "its run goes on")
                self.assertTrue(row("List One").locator("[data-runone]").is_enabled())
                # away and back: there again (the waiting is read from the last line about it, not the first)
                page.goto(self.base + "/#/asb/runs")
                page.wait_for_selector("h1 >> text=Scenario runs")
                page.goto(self.base + "/#/asb/scenario")
                page.wait_for_selector("[data-runbox] [data-manual-panel] [data-continue]")
                # the scenario's Run tab the same; Continue there goes to the run
                page.goto(self.base + "/#/asb/scenario/List%20Two/run")
                page.wait_for_selector("[data-job] [data-manual-panel] [data-continue]")
                self.assertTrue(page.locator("[data-run=run]").is_disabled(), "running: no second run from here")
                page.click("[data-job] [data-continue]")
                page.wait_for_selector(".toast >> text=Continuing with the next step")
                self.assertEqual(continued, [{"step": "alpha1", "values": {}}])
                page.locator("[data-job] [data-manual-panel]").wait_for(state="detached")
                for made_up in ("**/api/e2e/runs?latest=1", "**/api/e2e/runs?scenario=List%20Two", "**/api/e2e/jobs/J-waits?*",
                                "**/api/e2e/jobs/J-waits/manual", "**/api/e2e/jobs/J-waits/continue", "**/api/e2e/jobs/J-waits/selfheal"):
                    page.unroute(made_up)
                browser.close()
            self.assertEqual(errors, [])
        finally:
            for name in names:
                self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})

    def test_with_two_scenario_runs_at_once_an_independent_scenario_goes_beside_others(self):
        """GAP-55: server.scenario_jobs_at_once 2: a run of a scenario marked independent is a job that may go beside
        other such jobs (its scenario and data rows given to the lane, the run started with --beside); one not marked
        runs alone, as at 1, which is how every run goes by default."""
        names = ["Beside One", "Beside Two", "Desk Three"]
        for name in names:
            self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                              "args": []}])
            if name != "Desk Three":
                file = self.tmp / "Scenarios" / f"{name}.json"
                file.write_text(json.dumps({**json.loads(file.read_text(encoding="utf-8")), "independent": True}),
                                encoding="utf-8")
        self.assertEqual(self.p.e2e.jobs_at_once(), 1)
        self.assertEqual(self.p.e2e._beside_params(["Beside One"], []), {}, "by default one at a time")
        self.p.settings.save({"server.scenario_jobs_at_once": 2})
        self.addCleanup(self.p.settings.save, {"server.scenario_jobs_at_once": 1})
        jobs = []
        for name in names:
            status, body = self.call(f"/api/e2e/scenarios/{quote(name)}/run", {"mode": "dry", "rows": "1"})
            self.assertEqual(status, 200, body)
            jobs.append(body["job"])
        for job_id in jobs:
            job = self.wait(job_id)
            self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
        kept = [self.p.store.get_job(j) for j in jobs]
        self.assertEqual([bool(j["params"].get("beside")) for j in kept], [True, True, False])
        self.assertEqual(kept[0]["params"]["data_rows"], [{"pool": "Beside One", "rows": [1]}])
        self.assertEqual(["--beside" in j["command"] for j in kept], [True, True, False])
        self.assertEqual(list((self.tmp / "Results").glob(".running*")), [], "no lock is left")
        for name in names:
            self.assertEqual(self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})[0], 200)

    def gate_qa(self):
        """The application "shop" asks approval for runs on qa (GAP-22) until the test ends: the frameworks' data
        sheets take QA, so every live run of their steps reaches it (SEC-72)."""
        self.paths.crawl_configs.mkdir(parents=True, exist_ok=True)
        (self.paths.crawl_configs / "shop.json").write_text("{}", encoding="utf-8")
        self.p.apps.save_environments("shop", [{"name": "default"}, {"name": "qa", "approval": True,
                                                          "start_url": "https://stage.example.test/"}])
        self.addCleanup(self.p.apps.save_environments, "shop", [{"name": "default"}])
        auth_on = self.p.environments.auth_on
        self.addCleanup(setattr, self.p.environments, "auth_on", auth_on)

    def test_a_run_in_an_environment_that_asks_for_approval_waits_for_it(self):
        """GAP-27 (GAP-22): a live scenario run in an environment an application asks approval for waits; approved,
        it starts as it was asked for. A dry run does not wait."""
        self.gate_qa()
        self.make("Gated Flow", [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                                  "args": []}])
        status, _ = self.call("/api/e2e/scenarios/Gated%20Flow/testdata", {"rows": [{"Product": "P9", "Email": "a@b.c"}]},
                              "PUT")
        self.assertEqual(status, 200)
        jobs = len(self.p.store.list_jobs(kind="e2e", limit=1000))
        # with sign-in off nobody else could approve it (SEC-59): refused with the reason, nothing started
        status, body = self.call("/api/e2e/scenarios/Gated%20Flow/run", {"mode": "run", "environment": "QA"})
        self.assertEqual(status, 400, body)
        self.assertIn("approval needs sign-in", body["error"])
        self.assertEqual(len(self.p.store.list_jobs(kind="e2e", limit=1000)), jobs, "nothing started")
        self.p.environments.auth_on = lambda: True            # sign-in on, as approvals need
        status, body = self.call("/api/e2e/scenarios/Gated%20Flow/run", {"mode": "run", "environment": "QA"})
        self.assertEqual(status, 202, body)
        self.assertIn("need approval", body["message"])
        self.assertEqual(len(self.p.store.list_jobs(kind="e2e", limit=1000)), jobs, "nothing started yet")
        status, dry = self.call("/api/e2e/scenarios/Gated%20Flow/run", {"mode": "dry", "environment": "QA"})
        self.assertEqual(status, 200, dry)
        self.wait(dry["job"])
        started = self.p.environments.decide(body["approval"], "approve", "an approver", self.p.start_kept)
        job_id = (started.get("jobs") or [None])[0] if isinstance(started, dict) else None
        job_id = job_id or self.p.store.list_jobs(kind="e2e", limit=1)[0]["id"]
        job = self.wait(job_id)
        self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
        self.assertEqual(self.p.store.get_job(job_id)["params"]["environment"], "QA")
        self.assertEqual(self.call("/api/e2e/scenarios/Gated%20Flow/delete", {})[0], 200)

    def test_an_approved_run_gets_the_values_it_was_asked_with(self):
        """GAP-54: the run's values go with its approval request (the secret-looking ones never in its file, held in
        memory by a reference) and the approved run gets them all; when the held ones are gone (a restart) the
        approval says it did not start and why, instead of running without them."""
        self.gate_qa()
        self.make("Valued Flow", [{"id": "alpha1", "framework": "Alpha", "type": "Test",
                                   "name": "Tests/Shop/Buy :: Buy", "args": []}])
        status, _ = self.call("/api/e2e/scenarios/Valued%20Flow/testdata", {"rows": [{"Product": "P9", "Email": "a@b.c"}]},
                              "PUT")
        self.assertEqual(status, 200)
        auth_on = self.p.environments.auth_on
        self.p.environments.auth_on = lambda: True
        self.addCleanup(setattr, self.p.environments, "auth_on", auth_on)
        ask = {"mode": "run", "environment": "QA", "values": {"Product": "P7", "Login Password": "hush-77"}}
        status, body = self.call("/api/e2e/scenarios/Valued%20Flow/run", ask)
        self.assertEqual(status, 202, body)
        kept = (self.paths.data / "environment_runs.json").read_text(encoding="utf-8")
        self.assertNotIn("hush-77", kept, "a secret-looking value is never written with the request")
        request = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])["request"]
        self.assertEqual(request["values"], {"Product": "P7"})
        self.assertEqual(request["held_value_names"], ["Login Password"])
        started = self.p.environments.decide(body["approval"], "approve", "an approver", self.p.start_kept)
        job_id = started["jobs"][0]
        job = self.p.store.get_job(job_id)
        self.assertEqual(job["params"]["value_names"], ["Login Password", "Product"])
        from qeip.e2e_bridge import folder_key
        self.assertEqual(self.p.e2e._values[folder_key(job["params"]["results"])],
                         {"Product": "P7", "Login Password": "hush-77"})
        self.wait(job_id)
        # asked again, and the held values are lost before it is approved: not started, with the reason
        status, body = self.call("/api/e2e/scenarios/Valued%20Flow/run", ask)
        self.assertEqual(status, 202, body)
        self.p.e2e._held.clear()
        jobs = len(self.p.store.list_jobs(kind="e2e", limit=1000))
        from qeip.web import ApiError
        with self.assertRaises(ApiError) as caught:
            self.p.environments.decide(body["approval"], "approve", "an approver", self.p.start_kept)
        self.assertEqual(caught.exception.status, 409)
        row = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])
        self.assertEqual(row["status"], "not_started")
        self.assertIn("Login Password", row["why"])
        self.assertEqual(len(self.p.store.list_jobs(kind="e2e", limit=1000)), jobs, "nothing ran without them")
        self.assertEqual(self.call("/api/e2e/scenarios/Valued%20Flow/delete", {})[0], 200)

    def ask_with_secret(self, name):
        """A scenario run with a secret-looking value, waiting for approval: its approval id."""
        self.gate_qa()
        self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                          "args": []}])
        auth_on = self.p.environments.auth_on
        self.p.environments.auth_on = lambda: True
        self.addCleanup(setattr, self.p.environments, "auth_on", auth_on)
        self.addCleanup(self.call, f"/api/e2e/scenarios/{quote(name)}/delete", {})
        status, body = self.call(f"/api/e2e/scenarios/{quote(name)}/run",
                                 {"mode": "run", "environment": "QA", "values": {"Login Password": "hush-91"}})
        self.assertEqual(status, 202, body)
        return body["approval"]

    def test_values_held_for_an_approval_are_dropped_when_it_is_refused(self):
        """DEC-23: refused, the held secret values are gone at once (not kept until a restart)."""
        self.p.e2e._held.clear()
        aid = self.ask_with_secret("Refused Flow")
        self.assertEqual(len(self.p.e2e._held), 1)
        self.p.environments.decide(aid, "refuse", "an approver", self.p.start_kept)
        self.assertEqual(self.p.e2e._held, {})
        self.assertEqual(self.p.e2e._held_at, {})
        self.assertEqual(next(a for a in self.p.environments.approvals() if a["id"] == aid)["status"], "refused")

    def test_values_held_for_an_approval_are_dropped_when_the_hold_time_is_up(self):
        """DEC-23: nobody decides in time: the values are dropped as the time is up, and an approval given later
        says the run did not start because they are gone (it is not run without them)."""
        self.p.e2e._held.clear()
        real = self.p.e2e.hold_seconds
        self.p.e2e.hold_seconds = lambda: 0.3
        self.addCleanup(setattr, self.p.e2e, "hold_seconds", real)
        aid = self.ask_with_secret("Expired Flow")
        self.assertEqual(len(self.p.e2e._held), 1)
        end = time.monotonic() + 10
        while self.p.e2e._held and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual(self.p.e2e._held, {}, "dropped when the time was up, without another request")
        from qeip.web import ApiError
        with self.assertRaises(ApiError) as caught:
            self.p.environments.decide(aid, "approve", "an approver", self.p.start_kept)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(next(a for a in self.p.environments.approvals() if a["id"] == aid)["status"], "not_started")

    def test_values_held_for_an_approval_still_wait_inside_the_hold_time_and_the_setting_sets_it(self):
        self.p.e2e._held.clear()
        aid = self.ask_with_secret("Waiting Flow")
        self.p.e2e._drop_expired()
        self.assertEqual(len(self.p.e2e._held), 1, "inside the hold time they stay")
        self.assertEqual(self.p.e2e.hold_seconds(), 24 * 3600)
        self.p.settings.save({"approvals.hold_hours": 2})
        self.addCleanup(self.p.settings.save, {"approvals.hold_hours": None})
        self.assertEqual(self.p.e2e.hold_seconds(), 2 * 3600)
        started = self.p.environments.decide(aid, "approve", "an approver", self.p.start_kept)
        self.assertEqual(self.p.e2e._held, {})
        self.wait(started["jobs"][0])

    # ---- SEC-72: a scenario run's approval cannot be gone around (one test per way in) ----

    def gated_flow(self, name):
        self.gate_qa()
        self.p.environments.auth_on = lambda: True
        self.make(name, [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                          "args": []}])
        status, _ = self.call(f"/api/e2e/scenarios/{quote(name)}/testdata",
                              {"rows": [{"Product": "P9", "Email": "a@b.c"}]}, "PUT")
        self.assertEqual(status, 200)
        self.addCleanup(self.call, f"/api/e2e/scenarios/{quote(name)}/delete", {})

    def e2e_jobs(self):
        return len(self.p.store.list_jobs(kind="e2e", limit=1000))

    def test_a_run_with_no_environment_chosen_waits_when_its_steps_take_a_gated_one(self):
        """The steps take QA from the frameworks' data sheets: no environment in the run form is no way around."""
        self.gated_flow("Sheet Env Flow")
        status, check = self.call("/api/e2e/scenarios/Sheet%20Env%20Flow/check")
        self.assertIn("QA", check["environments"], "the check finds the environment the steps take")
        jobs = self.e2e_jobs()
        status, body = self.call("/api/e2e/scenarios/Sheet%20Env%20Flow/run", {"mode": "run"})
        self.assertEqual(status, 202, body)
        self.assertEqual(self.e2e_jobs(), jobs, "nothing started")
        row = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])
        self.assertEqual(row["request"]["approved_environments"], ["qa"])

    def test_a_scenario_changed_after_its_approval_was_asked_does_not_start(self):
        self.gated_flow("Pinned Flow")
        forged = {"mode": "run", "environment": "QA", "approved_versions": {"Pinned Flow": "forged"}}
        status, body = self.call("/api/e2e/scenarios/Pinned%20Flow/run", forged)
        self.assertEqual(status, 202, body)
        row = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])
        self.assertNotEqual(row["request"]["approved_versions"]["Pinned Flow"], "forged", "the platform's own")
        status, sc = self.call("/api/e2e/scenarios/Pinned%20Flow")      # edited after the request
        status, saved = self.call("/api/e2e/scenarios/Pinned%20Flow",
                                  {"scenario": {**sc, "description": "changed"}, "updated": sc["updated"]}, "PUT")
        self.assertEqual(status, 200, saved)
        jobs = self.e2e_jobs()
        from qeip.web import ApiError
        with self.assertRaises(ApiError) as caught:
            self.p.environments.decide(body["approval"], "approve", "an approver", self.p.start_kept)
        self.assertEqual(caught.exception.status, 409)
        self.assertIn("changed after the approval", str(caught.exception))
        self.assertEqual(self.e2e_jobs(), jobs, "nothing ran")
        row = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])
        self.assertEqual(row["status"], "not_started")

    def test_a_scenarios_job_cannot_say_it_is_already_approved(self):
        """A "scenarios" request (a schedule's) saying "approved" still asks (it used to start unasked)."""
        self.gated_flow("Group One")
        self.gated_flow("Group Two")
        from qeip.environments import ApprovalNeeded
        jobs = self.e2e_jobs()
        with self.assertRaises(ApprovalNeeded):
            self.p.submit("scenarios", {"scenarios": ["Group One", "Group Two"], "approved": True, "mode": "run"})
        self.assertEqual(self.e2e_jobs(), jobs, "nothing started")

    def test_an_approved_run_starts_only_within_what_was_approved(self):
        """An approval with no version (made before SEC-72, or a request written by hand) or that did not cover an
        environment the run now reaches: 409, ask again."""
        from qeip.web import ApiError
        self.gated_flow("Covered Flow")
        jobs = self.e2e_jobs()
        for kept in ({}, {"approved_versions": {"Covered Flow": "?"}, "approved_environments": ["qa"]}, "now"):
            if kept == "now":       # the version is right, but the approval covered no environment the run reaches
                status, body = self.call("/api/e2e/scenarios/Covered%20Flow/run", {"mode": "run"})
                row = next(a for a in self.p.environments.approvals() if a["id"] == body["approval"])
                kept = {**row["request"], "approved_environments": []}
            with self.assertRaises(ApiError) as caught:
                self.p.e2e.run("Covered Flow", {"mode": "run", **kept}, approved=True)
            self.assertEqual(caught.exception.status, 409, kept)
        self.assertEqual(self.e2e_jobs(), jobs, "nothing ran")

    def test_a_live_run_is_checked_first(self):
        """UX-18: before a live run every step of every chosen data row is planned; a live run with something
        missing is not started (422, the list); a dry run goes ahead."""
        # a step that needs a secret this machine does not have
        self.make("Check Flow", [{"id": "beta1", "framework": "Beta", "type": "Keyword", "name": "Check Token",
                                  "args": ["{{secret:Nowhere Token}}"]}])
        status, check = self.call("/api/e2e/scenarios/Check%20Flow/check")
        self.assertEqual(status, 200, check)
        self.assertFalse(check["ok"])
        self.assertTrue(any(p["no"] == 1 and "the secret 'Nowhere Token' is not set" in p["message"]
                            for p in check["problems"]), check["problems"])
        jobs = len(self.p.store.list_jobs(kind="e2e", limit=1000))
        before = sorted(p.name for p in (self.tmp / "Results").iterdir())
        status, body = self.call("/api/e2e/scenarios/Check%20Flow/run", {"mode": "run", "rows": "1"})
        self.assertEqual(status, 422, body)
        self.assertIn("The run was not started", body["error"])
        self.assertFalse(body["detail"]["check"]["ok"])
        self.assertEqual(sorted(p.name for p in (self.tmp / "Results").iterdir()), before, "nothing was run")
        self.assertEqual(len(self.p.store.list_jobs(kind="e2e", limit=1000)), jobs, "no job was started")
        status, body = self.call("/api/e2e/scenarios/Check%20Flow/check?rows=1,9")
        self.assertTrue(any("no data row 9" in p["message"] for p in body["problems"]), body["problems"])
        status, run = self.call("/api/e2e/scenarios/Check%20Flow/run", {"mode": "dry"})
        self.assertEqual(status, 200, run)
        self.wait(run["job"])
        self.assertEqual(self.call("/api/e2e/scenarios/Check%20Flow/delete", {})[0], 200)

    def test_a_failure_carries_its_error_and_screenshot(self):
        """UX-19 in the portal: the runs list gives the failing step's real error and its screenshot (a link the
        portal serves); the job's summary and the feed's event say what failed."""
        from unittest import mock
        run = self.tmp / "Results" / "Shot Flow-20261120-101010"
        (run / "02 beta1").mkdir(parents=True)
        (run / "02 beta1" / "failure.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (run / "run.json").write_text(json.dumps({
            "scenario": "Shot Flow", "started": "2026-11-20T10:10:10", "finished": "2026-11-20T10:11:00",
            "failed_steps": 1, "rows": [{"row": 1, "steps": [
                {"id": "alpha1", "framework": "Alpha", "title": "Buy", "status": "PASS"},
                {"id": "beta1", "framework": "Beta", "title": "Ship", "status": "FAIL",
                 "reason": "Should Be Equal: expected Shipped but was Open", "screenshot": "02 beta1/failure.png"}]}]}),
            encoding="utf-8")
        try:
            status, body = self.call("/api/e2e/runs?scenario=Shot%20Flow")
            self.assertEqual(status, 200, body)
            listed = body["runs"][0]
            first = listed["first_failure"]
            self.assertEqual((first["no"], first["reason"]), (2, "Should Be Equal: expected Shipped but was Open"))
            self.assertTrue(first["screenshot"].startswith("/api/e2e/results/"), first)
            self.assertEqual(listed["detail"][1]["screenshot"], first["screenshot"])
            with urllib.request.urlopen(self.base + first["screenshot"]) as response:
                self.assertEqual(response.read()[:4], b"\x89PNG")
            store = mock.MagicMock()
            with mock.patch.object(self.p.e2e, "store", store):
                summary = self.p.e2e.finish_run({"id": "j1", "title": "Run scenario Shot Flow",
                                                 "params": {"e2e_scenario": "Shot Flow", "results": str(run)}})
            self.assertEqual(summary["first_failure"]["reason"], "Should Be Equal: expected Shipped but was Open")
            self.assertTrue(summary["first_failure"]["screenshot"].startswith("/api/e2e/results/"))
            event = store.event.call_args[0][1]
            self.assertIn("step 2 Ship: Should Be Equal: expected Shipped but was Open", event)
        finally:
            shutil.rmtree(run, ignore_errors=True)

    def test_run_tab_checks_and_asks_before_several_rows(self):
        """UX-18 on the Run tab: Check lists what is missing by step; Run with two data rows asks first, naming
        how many rows and the environment; nothing starts when it is not confirmed."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.make("Rows Flow", [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                                 "args": []}])
        datasheet.write_sheet(self.tmp / "Test Data" / "Rows Flow.json",
                              [{"Product": "P1", "Email": "a@x.y"}, {"Product": "P2", "Email": "b@x.y"}])
        self.make("Gap Flow", [{"id": "beta1", "framework": "Beta", "type": "Keyword", "name": "Check Token",
                                "args": ["{{secret:Nowhere Token}}"]}])
        before = sorted(p.name for p in (self.tmp / "Results").iterdir())
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base + "/#/asb/scenario/Rows%20Flow/run")
            page.wait_for_selector("html[data-ready='1']", state="attached")
            page.click("[data-check-run]")
            page.wait_for_selector("[data-check] .note.ok", timeout=60000)
            self.assertIn("2 data rows", page.locator("[data-check]").inner_text())
            page.click("[data-run=run]")
            page.wait_for_selector("[data-ok]", timeout=60000)               # asked first
            asked = page.locator(".dialog").first.inner_text()
            self.assertIn("2 data rows", asked)
            self.assertIn("environment", asked)
            page.click("[data-close]")                                         # not confirmed: nothing starts
            page.wait_for_selector("[data-run=run]:enabled")
            self.assertEqual(page.locator("[data-job] .runprogress").count(), 0)
            # a scenario with a value not set: Run lists what to fix, by step, and starts nothing
            page.goto(self.base + "/#/asb/scenario/Gap%20Flow/run")
            page.wait_for_selector("[data-run=run]")
            page.click("[data-run=run]")
            page.wait_for_selector("[data-check] .note.bad", timeout=60000)
            listed = page.locator("[data-check] .checklist").inner_text()
            self.assertIn("Step 1", listed)
            self.assertIn("Nowhere Token", listed)
            self.assertEqual(page.locator("[data-job] .runprogress").count(), 0)
            # a new scenario without steps: the Test data tab says what to do first (BUG-46)
            self.call("/api/e2e/scenarios", {"name": "Empty Flow"})
            page.goto(self.base + "/#/asb/scenario/Empty%20Flow/data")
            page.wait_for_selector("[data-body] .empty", timeout=30000)
            self.assertIn("No steps yet", page.locator("[data-body] .empty").inner_text())
            page.evaluate("localStorage.clear()")
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(p.name for p in (self.tmp / "Results").iterdir()), before, "nothing was run")
        for name in ("Rows Flow", "Gap Flow", "Empty Flow"):
            self.assertEqual(self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})[0], 200)
        (self.tmp / "Test Data" / "Rows Flow.json").unlink(missing_ok=True)

    def test_several_rows_question_fits_a_phone(self):
        """UX-18 at 420 wide: the question asked before several data rows lies inside the screen, so the number of
        rows, the environment and the end of the question can be read."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.make("Phone Rows", [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy",
                                  "args": []}])
        datasheet.write_sheet(self.tmp / "Test Data" / "Phone Rows.json",
                              [{"Product": "P1", "Email": "a@x.y"}, {"Product": "P2", "Email": "b@x.y"}])
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 420, "height": 800})
                page.goto(self.base + "/#/asb/scenario/Phone%20Rows/run")
                page.wait_for_selector("html[data-ready='1']", state="attached")
                page.click("[data-run=run]")
                page.wait_for_selector("[data-ok]", timeout=60000)
                boxes = page.evaluate("""() => [".dialog", ".dialog p", ".dialog [data-close]"].map((s) => {
                    const r = document.querySelector(s).getBoundingClientRect();
                    return [s, Math.round(r.left), Math.round(r.right)]; })""")
                question = page.locator(".dialog p").inner_text()
                page.click("[data-close]")
                page.evaluate("localStorage.clear()")
                browser.close()
            self.assertIn("2 data rows", question)
            self.assertIn("environment", question)
            outside = [(s, left, right) for s, left, right in boxes if left < 0 or right > 420]
            self.assertEqual(outside, [], "parts of the question lie outside the 420 wide screen")
        finally:
            self.assertEqual(self.call("/api/e2e/scenarios/Phone%20Rows/delete", {})[0], 200)
            (self.tmp / "Test Data" / "Phone Rows.json").unlink(missing_ok=True)

    def test_run_progress(self):
        """A run's job gives the scenario's steps (first poll), where Robot is and each step's usual time."""
        self.make("Progress Flow", [
            {"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy", "args": []},
            {"id": "beta1", "framework": "Beta", "type": "Keyword", "name": "Ship Order", "args": ["{{alpha1.Order Number}}"]}])
        status, run = self.call("/api/e2e/scenarios/Progress%20Flow/run", {"mode": "dry"})
        self.assertEqual(status, 200, run)
        status, first = self.call(f"/api/e2e/jobs/{run['job']}")
        self.assertEqual([(s["id"], s["framework"]) for s in first["steps"]], [("alpha1", "Alpha"), ("beta1", "Beta")])
        self.assertIn("progress", first)
        job = self.wait(run["job"])
        self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
        status, later = self.call(f"/api/e2e/jobs/{run['job']}?since=5")
        self.assertNotIn("steps", later)                                 # the steps come with the first poll only
        progress = json.loads((Path(run["results"]) / "02 beta1" / "progress.json").read_text(encoding="utf-8"))
        self.assertEqual((progress["tests"], progress["test_no"]), (1, 1))
        self.assertEqual(progress["line"], progress["lines"])           # its last line started
        from e2e.runner import usual_seconds
        self.assertEqual(set(usual_seconds("Progress Flow", self.tmp / "Results")), {"alpha1", "beta1"})
        self.assertEqual(self.call("/api/e2e/scenarios/Progress%20Flow/delete", {})[0], 200)

    def test_copy_links_and_progress_in_a_browser(self):
        """Data flow copies the links of a scenario with the same steps (its step ids made this one's); the Run tab
        shows each step as a chip, done one after the other."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        buy = {"framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy", "args": []}
        ship = {"framework": "Beta", "type": "Test", "name": "Tests/Ship :: Ship", "args": []}
        self.make("Copy Source", [{**buy, "id": "alpha7"}, {**ship, "id": "beta7", "data": {"Order Number": "{{alpha7.Order Number}}"}}])
        self.make("Copy Target", [{**buy, "id": "alpha1"}, {**ship, "id": "beta1"}])
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base + "/#/asb/scenario/Copy%20Target/flow")
            page.wait_for_selector("[data-cpfrom]", timeout=60000)
            self.assertIn("Copy Source: 2 of 2 step lines the same, 1 value(s) to copy",
                          page.locator("[data-cpfrom]").inner_text())
            self.assertIn("Ship: Order Number", page.locator("[data-cpnote]").inner_text())
            page.click("[data-cpgo]")
            page.wait_for_selector("[data-save]:enabled")
            page.click("[data-save]")
            page.wait_for_selector("[data-save]:disabled", timeout=30000)
            content = json.loads((self.tmp / "Scenarios" / "Copy Target.json").read_text(encoding="utf-8"))
            self.assertEqual(content["steps"][1]["data"]["Order Number"], "{{alpha1.Order Number}}")
            # where a value comes from: a framework, its test case above, the field - no "Previous step" choice
            page.wait_for_selector(".flowstep", timeout=30000)
            self.assertEqual(page.locator("[data-src]").count(), 0)
            # Run tab: a dry run, one chip per step, both done
            page.click("[data-t=run]")
            page.click("[data-run=dry]")
            page.wait_for_selector("[data-job] .stagestrip .st", timeout=60000)
            # a selector, not a script: the page's content policy refuses script evaluated from a string
            page.locator("[data-job] .stagestrip .st-done").nth(1).wait_for(state="attached", timeout=120000)
            self.assertEqual(page.locator("[data-job] .stagestrip .st-done").count(), 2)
            self.assertIn("Copy Target", page.locator("[data-job] [data-what]").inner_text())
            browser.close()
        self.assertEqual(errors, [])
        for name in ("Copy Source", "Copy Target"):
            self.assertEqual(self.call(f"/api/e2e/scenarios/{quote(name)}/delete", {})[0], 200)

    def test_guided_tests_only(self):
        """Guided mode shows the frameworks' tests only: keywords are the Script builder's."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.make("Guided Flow", [])
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base + "/#/asb/scenario/Guided%20Flow")
            page.click("[data-mode=guided]")
            for fw in ("Alpha", "Beta"):                                      # both frameworks
                if not page.locator(f"[data-gfw='{fw}'].on").count():
                    page.click(f"[data-gfw='{fw}']")
            page.wait_for_selector(".palcard")
            self.assertTrue(page.locator(".palcard", has_text="Buy").count())
            self.assertEqual(page.locator(".palcard", has_text="Ship Order").count(), 0)      # a keyword: not here
            self.assertEqual(page.locator("[data-gkind]").count(), 0)
            page.locator(".palcard", has_text="Buy").first.click()
            page.wait_for_selector(".scstep")
            page.evaluate("localStorage.clear()")
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual(self.call("/api/e2e/scenarios/Guided%20Flow/delete", {})[0], 200)

    def test_standalone_page(self):
        """python -m e2e serve: the Scenario Builder edition's page (e2e/page) with VALIQE's screens under /shared/."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.make("Standalone Flow", [{"id": "alpha1", "framework": "Alpha", "type": "Test", "name": "Tests/Shop/Buy :: Buy", "args": []}])
        builder = helpers.BuilderEdition(self.tmp)          # the Scenario Builder edition of the same folder
        base = builder.base
        errors = []
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
                page.goto(base + "/#/scenarios")
                page.wait_for_selector("a[href='#/scenarios/Standalone%20Flow']", timeout=30000)   # its own routes
                page.click("a[href='#/scenarios/Standalone%20Flow']")
                page.wait_for_selector("[data-t=flow]", timeout=30000)
                self.assertIn("Alpha", page.locator("#fwcard").inner_text())
                browser.close()
        finally:
            builder.close()
        self.assertEqual(errors, [])
        self.assertEqual(self.call("/api/e2e/scenarios/Standalone%20Flow/delete", {})[0], 200)

    def test_the_dashboard_is_in_valiqes_menu_too(self):
        """ARC-26: the builder's Dashboard is one screen of both editions: full VALIQE shows it in its menu
        (Automation Scenario Builder › Scenario dashboard) on the same API as the Scenario Builder edition."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        status, board = self.call("/api/e2e/dashboard?days=0&mode=all")
        self.assertEqual(status, 200, board)
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            # a step by its name in Slowest steps and Steps that fail most, never its id (owner, 9 Dec)
            row = {"scenario": "Order flow", "step": "wms1", "title": "Pick the order", "framework": "Alpha", "runs": 2,
                   "avg_s": 3.0, "max_s": 5.0, "failures": 1, "last_reason": "timed out", "last_at": None}
            def with_steps(route):
                answer = route.fetch()
                board = answer.json()                  # the tables show once a run is counted
                route.fulfill(response=answer, json={**board, "totals": {**board["totals"], "runs": 1},
                                                     "slowest": [row], "failing": [row]})
            page.route("**/api/e2e/dashboard*", with_steps)
            page.goto(self.base + "/#/asb/dash")
            page.wait_for_selector("#page h1:has-text('Dashboard')", timeout=30000)
            page.wait_for_selector("#page .card", timeout=30000)
            menu = page.locator("nav").inner_text()
            slowest = page.locator("#page .card", has=page.locator("h2", has_text="Slowest steps")).inner_text()
            failing = page.locator("#page .card", has=page.locator("h2", has_text="Steps that fail most")).inner_text()
            browser.close()
        self.assertEqual(errors, [])
        self.assertIn("Scenario dashboard", menu)
        for card in (slowest, failing):
            self.assertIn("Pick the order", card)
            self.assertNotIn("wms1", card)

    def test_page_in_a_browser(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.call("/api/e2e/scenarios", {"name": "Page Flow"})
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base + "/#/asb/scenario")
            page.click("text=Page Flow")
            page.wait_for_selector("[data-p=q]")
            # find and add tests only: the Buy test, then the Ship test (no keyword list, no keyword step)
            self.assertEqual(page.locator("[data-kind]").count(), 0)
            page.fill("[data-p=q]", "buy")
            page.click("[data-add='Alpha|Test|Tests/Shop/Buy :: Buy']")
            page.fill("[data-p=q]", "ship order")                         # a line of the Ship test
            self.assertEqual(page.locator("[data-add='Beta|Keyword|Ship Order']").count(), 0)
            page.click("[data-add='Beta|Test|Tests/Ship :: Ship']")
            self.assertEqual(page.locator(".scstep").count(), 2)
            self.assertEqual(page.locator("[data-pullone], [data-pull], [data-takeout]").count(), 0)
            # the Buy step without its last line (Log)
            buy = page.locator(".scstep").first
            buy.locator("details.lines summary").click()
            buy.locator("[data-no='4'][data-skipline]").uncheck()
            page.wait_for_selector(".scstep >> text=1 left out")
            # Values between steps: the Ship test's Order Number from a step above, chosen in one list (UX-20)
            page.click("[data-t=flow]")
            self.assertEqual(page.locator("[data-t=flow]").inner_text().strip(), "Values between steps")
            take = page.locator(".flowstep").nth(1).locator("tr[data-take]", has_text="Order Number").first
            take.wait_for(timeout=30000)
            self.assertEqual(take.locator("select").count(), 1)                 # one picker, not three chained lists
            take.locator("[data-source]").select_option("{{alpha1.Order Number}}")
            # the choice is kept on the step's own list (the "How values move" table is not shown any more)
            expect(page.locator(".flowstep").nth(1).locator("tr[data-take]", has_text="Order Number").first
                   .locator("[data-source]")).to_have_value("{{alpha1.Order Number}}", timeout=30000)
            self.assertEqual(page.locator("table.links").count(), 0, "no table of how values move")
            self.assertEqual(page.locator("[data-shnew], [data-shadd]").count(), 0, "no one-value-for-every-step card")
            words = page.locator("[data-body]").inner_text()
            for word in ("Takes", "Gives", "MISSING", "Set Data", "Data flow", "Robot syntax"):
                self.assertNotIn(word, words)
            # Value: Carrier (read inside the Ship test's Ship Order) set in the scenario's data sheet
            ship = page.locator(".flowstep").nth(1)
            more = ship.locator("details.more")
            if more.count() and not ship.locator("tr[data-take]", has_text="Carrier").first.is_visible():
                more.locator("summary").click()
            carrier = ship.locator("tr[data-take]", has_text="Carrier").first
            # it comes by itself now (the framework's common data): the list opens on "As now", the box is hidden
            self.assertTrue(carrier.locator("[data-source] option:checked").inner_text().startswith("As now: "))
            expect(carrier.locator("[data-v]")).to_be_hidden()
            carrier.locator("[data-source]").select_option("__type")           # A value I type: the box opens
            carrier.locator("[data-v]").fill("DHL")
            carrier.locator("[data-set]").click()
            page.wait_for_selector("text=Carrier = DHL: saved in Page Flow.json", timeout=30000)
            self.assertEqual(datasheet.read_rows(self.tmp / "Test Data" / "Page Flow.json")[0]["Carrier"], "DHL")
            # a value typed without Set: the header's Save saves it (with the scenario's other changes)
            carrier = page.locator(".flowstep").nth(1).locator("tr[data-take]", has_text="Carrier")
            carrier.locator("[data-v]").wait_for(timeout=30000)            # now from the scenario's sheet: shown
            self.assertEqual(carrier.locator("[data-v]").input_value(), "DHL")
            carrier.locator("[data-v]").fill("UPS")
            page.wait_for_selector("[data-save]:enabled")
            page.click("[data-save]")
            page.wait_for_selector("[data-save]:disabled", timeout=30000)
            self.assertEqual(datasheet.read_rows(self.tmp / "Test Data" / "Page Flow.json")[0]["Carrier"], "UPS")
            # that Save saved the scenario too: its steps and links
            content = json.loads((self.tmp / "Scenarios" / "Page Flow.json").read_text(encoding="utf-8"))
            self.assertEqual(content["steps"][0]["skip"], {"Buy": [{"no": 4, "keyword": "Log    ${CURDIR}"}]})
            self.assertEqual((content["steps"][1]["id"], content["steps"][1]["framework"], content["steps"][1]["test"]),
                             ("beta1", "Beta", "Tests/Ship.robot"))
            self.assertEqual(content["steps"][1]["data"]["Order Number"], "{{alpha1.Order Number}}")
            # Test data: what is needed, filled in by an uploaded sheet
            page.click("[data-t=data]")
            self.assertEqual(page.locator("text=All the data the steps use").count(), 0, "no expandable list of every value")
            page.click("[data-addcol='Email']")                  # given here, not by the Buy test's own sheet
            page.fill("[data-r='0'][data-c='Email']", "page@x.y")
            page.wait_for_selector("[data-save]:enabled")          # the grid's change turns the header's Save on
            page.click("[data-save]")
            page.wait_for_selector("[data-save]:disabled", timeout=30000)
            self.assertEqual(datasheet.read_rows(self.tmp / "Test Data" / "Page Flow.json")[0]["Email"], "page@x.y")
            sheet = self.tmp / "upload.json"
            datasheet.write_sheet(sheet, [{"Email": "x@y.z"}, {"Email": "z@y.x"}])
            page.set_input_files("[data-upload]", str(sheet))
            page.wait_for_selector("text=2 row(s) saved", timeout=30000)
            page.wait_for_selector("[data-r='1'][data-c='Email']")
            # Run tab: a dry run, its console and the runs list
            page.click("[data-t=run]")
            page.click("[data-run=dry]")
            page.wait_for_selector("[data-job] .st.PASS", timeout=120000)
            page.wait_for_selector("[data-runs] a:has-text('report')", timeout=30000)
            # guided mode shows cards, tests apart from actions, and the same steps
            page.click("[data-t=steps]")
            page.click("[data-mode=guided]")
            page.wait_for_selector(".palcard")
            kinds = [t.split(" ")[0] for t in page.locator(".palkind").all_inner_texts()]
            self.assertIn("Tests", kinds, "the Tests card is among the cards (its place is not fixed: Wait comes first)")
            self.assertIn("Wait", kinds, "the Wait card is there too")
            self.assertEqual(page.locator(".scstep").count(), 2)
            # Same fields: Alpha's Product is Beta's Article, for every scenario
            page.goto(self.base + "/#/asb/fields")
            page.click("[data-newg]")
            page.fill("[data-addf='0']", "Alpha: Product")
            page.press("[data-addf='0']", "Enter")
            page.fill("[data-addf='0']", "Beta: Article")
            page.click("[data-addfb='0']")
            page.click("[data-saveg]")
            page.wait_for_selector("text=Saved 1 field(s)")
            self.assertEqual(json.loads((self.tmp / "fields.json").read_text(encoding="utf-8"))["same fields"],
                             [{"name": "Product", "fields": ["Alpha: Product", "Beta: Article"]}])
            (self.tmp / "fields.json").unlink()
            page.evaluate("localStorage.clear()")
            browser.close()
        self.assertEqual(errors, [])


class PersonTurnPage(unittest.TestCase):
    """What a run in progress waits for a person to do, on the screens that follow it: a portal on a temporary
    scenario project with one empty framework (the scenarios' steps a wait and a Checkpoint), so no framework's data
    layer is needed."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-turn-"))
        for folder in ("Scenarios", "Test Data", "Results"):
            (cls.tmp / folder).mkdir()
        (cls.tmp / "Web-Framework" / "tests").mkdir(parents=True)          # one small framework, empty: the screens
        (cls.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Web": {"path": "Web-Framework",
                                                                                 "type": "playwright"}}}), encoding="utf-8")
        cls.project = e2e.config.PROJECT
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.p = Platform(cls.paths, start_threads=False)
        cls.p.settings.save({"scenario.project": str(cls.tmp)})
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)        # port 0: a free one, never a portal's
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)
        e2e.config.use_project(cls.project)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_a_waiting_checkpoint_is_answered_where_the_run_is_followed_in_a_browser(self):
        """NEW-325: a Checkpoint a run waits at shows wherever the run is followed (the Scenarios list, the scenario's
        Run tab, the list's batch box), from the one panel the steps done by hand use: what is asked, until when, what
        happens with no answer; Confirm and Reject for who may run scenarios (the answer goes to the run with its
        note), a read-only line for anyone else. A run that did a step by hand first shows only its Checkpoint; a batch
        with a step by hand and a Checkpoint waiting shows each block for its own step and scenario. The runs are made
        up here, as for Continue: the list of runs names them and their jobs answer as waiting ones."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        names = ["Check One", "Check Two"]
        for name in names:
            (self.tmp / "Scenarios" / f"{name}.json").write_text(json.dumps({"name": name, "steps": [
                {"id": "alpha1", "wait": 1}, {"id": "approve", "checkpoint": {"message": "Release the payment?",
                                                                              "within": 600}}]}), encoding="utf-8")
        errors = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page(viewport={"width": 1400, "height": 1000})
                page.on("pageerror", lambda e: errors.append(str(e)))
                waiting = {"folder": "Check One-waiting", "scenario": "Check One", "started": "2030-01-01T10:00:00",
                           "status": "RUNNING", "job": "J-check", "by": None, "detail": [], "steps": 0, "failed": 0,
                           "skipped": 0, "dry": False, "interrupted": False, "first_failure": None}
                runs = {"now": [waiting]}
                def with_waiting(route):
                    answer = route.fetch()
                    route.fulfill(response=answer, json={**answer.json(), "runs": runs["now"] + answer.json()["runs"]})
                def checking_job(route):
                    batch = "J-batch" in route.request.url
                    since = "since=0" in route.request.url
                    route.fulfill(json={
                        "id": "J-batch" if batch else "J-check", "scenario": "Check One",
                        "scenarios": names if batch else None, "mode": "run", "status": "RUNNING", "rc": None,
                        "started": 1, "finished": None, "results": "", "selfheal": None, "count": 6,
                        # a step done by hand first (Continue pressed), then the Checkpoint waits
                        "lines": ["--- 01 alpha1 [Alpha] Buy", "    MANUAL   waiting for ann to do steps alpha1 by hand",
                                  "    MANUAL   done by ann", "    PASS  (3.0 s)  x", "--- 02 approve [] Confirm: Release?",
                                  "    CHECKPOINT  waiting for a person: Release the payment? (at most 600 s)"] if since else [],
                        "by_hand": {"steps": ["alpha1"], "persona": "Sales desk"},
                        **({"steps": [{"id": "alpha1", "title": "Buy", "framework": "Alpha"},
                                      {"id": "approve", "title": "Manager OK", "framework": ""}], "usual": {}} if since else {})})
                answered = []
                point = {"step": "approve", "title": "Manager OK", "message": "Release the payment?", "within": 600,
                         "on_timeout": "fail", "asked_at": 1893492000, "scenario": "Check One", "run": "Check One-waiting"}
                def checkpoints(route):
                    if route.request.method == "POST":
                        answered.append(route.request.post_data_json)
                        return route.fulfill(json={"decided": answered[-1]["decision"], "step": "approve"})
                    batch = "J-batch" in route.request.url
                    mine = [w for w in answered if w.get("run") == ("Check Two-waiting" if batch else "Check One-waiting")]
                    route.fulfill(json={"waiting": [] if mine else
                                        [{**point, "scenario": "Check Two", "run": "Check Two-waiting"} if batch else point]})
                continued = []
                def manual(route):
                    if route.request.method == "POST":
                        continued.append(route.request.post_data_json)
                        return route.fulfill(json={"continued": "alpha1"})
                    batch = "J-batch" in route.request.url and not continued
                    route.fulfill(json={"waiting": [{"step": "alpha1", "steps": [{"id": "alpha1", "title": "Buy"}],
                                                     "values": [], "persona": "Sales desk", "by": "ann", "within": 7200,
                                                     "asked_at": 1893492000, "scenario": "Check One",
                                                     "run": "Check One-waiting"}] if batch else []})
                page.route("**/api/e2e/runs?latest=1", with_waiting)
                page.route("**/api/e2e/runs?scenario=Check%20One", with_waiting)
                for job in ("J-check", "J-batch"):
                    page.route(f"**/api/e2e/jobs/{job}?*", checking_job)
                    page.route(f"**/api/e2e/jobs/{job}/checkpoints", checkpoints)
                    page.route(f"**/api/e2e/jobs/{job}/checkpoint", checkpoints)
                    page.route(f"**/api/e2e/jobs/{job}/manual", manual)
                    page.route(f"**/api/e2e/jobs/{job}/continue", manual)
                    page.route(f"**/api/e2e/jobs/{job}/selfheal", lambda route: route.fulfill(json={}))
                # opened later, on the list (not the screen that started it): the Checkpoint is there
                page.goto(self.base + "/#/asb/scenario")
                page.reload()
                panel = page.locator("[data-runbox] [data-checkpoint-panel]")
                panel.locator("[data-confirm]").wait_for()
                self.assertEqual(page.locator("[data-runbox] [data-manual-panel]").count(), 0,
                                 "the step done by hand is over: only the Checkpoint asks")
                self.assertIn("Release the payment?", panel.locator("[data-asked]").inner_text())
                self.assertIn("With no answer by then, the step fails", panel.locator("[data-timeout]").inner_text())
                self.assertIn("The run waits until", panel.locator("[data-timeout]").inner_text())
                self.assertEqual(panel.get_attribute("data-step"), "approve")
                self.assertIn("waiting for a person to confirm or reject", page.locator("[data-runbox] [data-now]").inner_text())
                # someone whose role does not run scenarios reads it, with no Confirm or Reject
                from qeip.permissions import BUILTIN_ROLES
                def as_viewer(route):
                    answer = route.fetch()
                    s = answer.json()
                    mine = [{**x, "role": "viewer", "roles": ["viewer"]} for x in s.get("projects") or []]
                    route.fulfill(response=answer, json={**s, "auth": True, "user": {
                        "name": "vic", "display": "", "platform_admin": False, "must_change": False,
                        "project": mine[0]["id"] if mine else None, "project_name": mine[0].get("name") if mine else None,
                        "role": "viewer", "roles": ["viewer"], "role_name": "Viewer",
                        "perms": BUILTIN_ROLES["viewer"]["permissions"], "projects": mine, "asked": None, "preferences": {}}})
                page.route("**/api/session", as_viewer)
                page.goto(self.base + "/#/asb/scenario/Check%20One/run")
                page.reload()
                page.wait_for_selector("[data-job] [data-checkpoint-panel] [data-readonly]")
                self.assertEqual(page.locator("[data-job] [data-checkpoint-panel] :is([data-confirm], [data-reject])").count(), 0)
                page.unroute("**/api/session")
                # the scenario's Run tab: Reject, with a note, goes to the run; the panel goes
                page.goto(self.base + "/#/asb/scenario/Check%20One/run")
                page.reload()
                page.wait_for_selector("[data-job] [data-checkpoint-panel] [data-reject]")
                page.fill("[data-job] [data-checkpoint-note]", "not yet")
                page.click("[data-job] [data-reject]")
                page.wait_for_selector(".toast >> text=Rejected: the step fails")
                self.assertEqual(answered, [{"step": "approve", "run": "Check One-waiting", "decision": "reject", "note": "not yet"}])
                page.locator("[data-job] [data-checkpoint-panel]").wait_for(state="detached")
                # a batch: a step done by hand of one scenario and a Checkpoint of another, each block for its step
                runs["now"] = [{**waiting, "job": "J-batch"}]
                page.goto(self.base + "/#/asb/scenario")
                page.reload()
                hand = page.locator("[data-batch] [data-manual-panel][data-step=alpha1]")
                point_box = page.locator("[data-batch] [data-checkpoint-panel][data-step=approve]")
                point_box.locator("[data-confirm]").wait_for()
                self.assertIn("Check One", hand.inner_text())
                self.assertIn("Check Two", point_box.inner_text())
                point_box.locator("[data-confirm]").click()
                page.wait_for_selector(".toast >> text=Confirmed: the run goes on")
                self.assertEqual(answered[-1], {"step": "approve", "run": "Check Two-waiting", "decision": "confirm", "note": ""})
                point_box.wait_for(state="detached")
                self.assertEqual(hand.count(), 1, "the step done by hand still waits for its Continue")
                hand.locator("[data-continue]").click()            # its Continue names its own scenario's run
                page.wait_for_selector(".toast >> text=Continuing with the next step")
                self.assertEqual(continued, [{"step": "alpha1", "run": "Check One-waiting", "values": {}}])
                hand.wait_for(state="detached")
                page.unroute_all()
                browser.close()
            self.assertEqual(errors, [])
        finally:
            for name in names:
                (self.tmp / "Scenarios" / f"{name}.json").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
