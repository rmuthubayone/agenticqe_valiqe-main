"""
Personas in the Scenario Builder (qeip/e2e_bridge.py): a member with a persona sees, opens and runs only the
scenarios with a step in one of its applications (a step's application: the application folder its test is in,
else its framework); a scenario with no such step yet is everyone's; the runs of the others are not listed.
A member without a persona sees everything. Over the real server (the Scenario Builder edition).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.intelligence.tests.test_persona_scenarios -v
"""

import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip import auth as auth_mod


def framework(root, tests):
    helpers.write(root / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
    for rel in tests:
        helpers.write(root / rel, "*** Test Cases ***\nA\n    No Operation\n")
    return root


def step(sid, fw, test):
    return {"id": sid, "framework": fw, "test": test, "tests": ["A"]}


class PersonaScenarioTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        framework(work / "Web-Framework", ["Tests/a.robot"])                      # one system: the framework
        multi = framework(work / "Multi-Framework", ["Apps/store/Tests/s.robot", "Apps/office/Tests/o.robot"])
        helpers.write(multi / "Apps" / "store" / "app.json", {})
        helpers.write(multi / "Apps" / "office" / "app.json", {})
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"},
                                                                       "Multi": {"path": "../Multi-Framework"}}})
        scen = self.folder / "Scenarios"
        helpers.write(scen / "Web flow.json", {"name": "Web flow", "steps": [step("w1", "Web", "Tests/a.robot")]})
        helpers.write(scen / "Store flow.json", {"name": "Store flow", "steps": [
            step("m1", "Multi", "Apps/store/Tests/s.robot")]})
        helpers.write(scen / "Mixed.json", {"name": "Mixed", "steps": [
            step("w1", "Web", "Tests/a.robot"), step("m1", "Multi", "Apps/office/Tests/o.robot")]})
        helpers.write(scen / "Empty.json", {"name": "Empty", "steps": []})
        for name in ("Web flow", "Store flow"):
            helpers.write(self.folder / "Results" / f"{name}-20261109-101010" / "run.json",
                          {"scenario": name, "file": f"{name}.json", "started": "2026-11-09T10:10:10", "rows": []})
        helpers.write(self.folder / "config.json", {"TEST_DATA_FORMAT": "json"})
        self._was = e2e.config.PROJECT
        e2e.config.use_project(self.folder)
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.builder = helpers.BuilderEdition(self.folder)
        self.platform = self.builder.platform
        self.base = self.builder.base

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.builder.close()
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def call(self, path, method="GET", body=None, cookie=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def user(self, admin, name, role="test_engineer"):
        self.assertEqual(self.call("/api/users", "POST", {"name": name, "password": "first pass 1", "project": "default",
                                                          "role": role}, cookie=admin)[0], 200)
        c = urllib.request.urlopen(urllib.request.Request(
            self.base + "/api/login", data=json.dumps({"name": name, "password": "first pass 1"}).encode(),
            method="POST", headers={"Content-Type": "application/json"}), timeout=60).headers["Set-Cookie"]
        cookie = c.split(";")[0]
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1",
                                                                      "password": f"{name} own pass"}, cookie=cookie)[0], 200)
        return cookie

    def setup_people(self):
        req = urllib.request.Request(self.base + "/api/users", data=json.dumps(
            {"name": "ann", "password": "a long secret 1"}).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        admin = urllib.request.urlopen(req, timeout=60).headers["Set-Cookie"].split(";")[0]
        people = {n: self.user(admin, n) for n in ("sue", "wes", "nora")}
        choices = self.call("/api/projects/default", cookie=admin)[1]["options"]["persona_apps"]
        self.assertTrue({"Web", "store", "office"} <= set(choices), choices)
        self.assertNotIn("Multi", choices, "a framework with application folders offers its applications")
        for who, name, apps in (("sue", "Store user", ["store"]), ("wes", "Web user", ["Web"])):
            status, body = self.call("/api/projects/default/personas", "POST", {"name": name, "apps": apps}, cookie=admin)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.call(f"/api/projects/default/members/{who}/persona", "PUT",
                                       {"persona": body["created"]}, cookie=admin)[0], 200)
        return admin, people

    def names(self, cookie):
        status, body = self.call("/api/e2e/scenarios", cookie=cookie)
        self.assertEqual(status, 200, body)
        return sorted(s["name"] for s in body["scenarios"]), body.get("persona")

    def test_a_persona_sees_the_scenarios_with_a_step_in_its_applications(self):
        admin, p = self.setup_people()
        self.assertEqual(self.names(p["sue"]), (["Empty", "Store flow"], {"id": "store-user", "name": "Store user"}))
        self.assertEqual(self.names(p["wes"])[0], ["Empty", "Mixed", "Web flow"], "a framework of one system: its name")
        self.assertEqual(self.names(p["nora"]), (["Empty", "Mixed", "Store flow", "Web flow"], None), "no persona: all")
        self.assertEqual(self.names(admin)[0], ["Empty", "Mixed", "Store flow", "Web flow"], "an administrator: all")

    def test_a_hidden_scenario_is_refused_by_link_and_its_runs_are_not_listed(self):
        _, p = self.setup_people()
        sue, wes = p["sue"], p["wes"]
        for path in ("", "/plan", "/testdata", "/versions", "/export", "/validation"):
            status, body = self.call(f"/api/e2e/scenarios/{quote('Web flow')}{path}", cookie=sue)
            self.assertEqual(status, 403, f"{path}: {body}")
            self.assertIn("outside your persona", body["error"])
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Store flow')}", cookie=sue)[0], 200)
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Web flow')}/copy", "POST", {}, cookie=sue)[0], 403)
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Web flow')}/run", "POST", {"mode": "dry"}, cookie=sue)[0], 403)
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Web flow')}/delete", "POST", {}, cookie=sue)[0], 403)
        self.assertTrue((self.folder / "Scenarios" / "Web flow.json").is_file(), "nothing deleted")
        runs = lambda c: sorted(r["scenario"] for r in self.call("/api/e2e/runs", cookie=c)[1]["runs"])  # noqa: E731
        self.assertEqual(runs(sue), ["Store flow"])
        self.assertEqual(runs(wes), ["Web flow"])
        self.assertEqual(runs(p["nora"]), ["Store flow", "Web flow"])

    def test_a_persona_builds_a_new_scenario_and_keeps_seeing_it_once_it_has_a_step_of_its_own(self):
        _, p = self.setup_people()
        self.assertEqual(self.call("/api/e2e/scenarios", "POST", {"name": "New one"}, cookie=p["sue"])[0], 200)
        self.assertIn("New one", self.names(p["wes"])[0], "no application step yet: everyone's")
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('New one')}", cookie=p["sue"])[0], 200)
        # its first step, as the editor saves it (the file: the editor's own row format is not this test's subject)
        helpers.write(self.folder / "Scenarios" / "New one.json",
                      {"name": "New one", "steps": [step("m1", "Multi", "Apps/store/Tests/s.robot")]})
        self.assertIn("New one", self.names(p["sue"])[0])
        self.assertNotIn("New one", self.names(p["wes"])[0])


    # ---------------- stage 3: the steps a persona does by hand, set by the project's administrators ----------------

    def test_an_administrator_sets_the_steps_a_persona_does_by_hand(self):
        admin, p = self.setup_people()
        url = f"/api/e2e/scenarios/{quote('Mixed')}/manual"
        status, view = self.call(url, cookie=admin)
        self.assertEqual(status, 200, view)
        self.assertEqual([(s["id"], s["application"]) for s in view["steps"]], [("w1", "Web"), ("m1", "office")])
        self.assertEqual((view["wait_minutes"], view["manual"]), (120, {}), "2 hours unless an administrator sets it")
        status, view = self.call(f"{url}/web-user", "PUT", {"steps": ["w1"], "values": [
            {"name": "Ticket", "required": True}, {"name": "Note"}]}, cookie=admin)
        self.assertEqual(status, 200, view)
        self.assertEqual(view["manual"]["web-user"], {"steps": ["w1"], "values": [
            {"name": "Ticket", "required": True}, {"name": "Note", "required": False}]})
        self.assertEqual(self.p_audit("manual_steps_set")[-1]["target"], "default/Mixed/web-user")

        for body, field in (({"steps": ["nope"]}, "steps"), ({"steps": ["w1"], "values": [{"name": "A"}, {"name": "a"}]}, "values")):
            status, out = self.call(f"{url}/web-user", "PUT", body, cookie=admin)
            self.assertEqual((status, set(out["detail"])), (400, {field}), out)
        self.assertEqual(self.call(f"{url}/nobody", "PUT", {"steps": ["w1"]}, cookie=admin)[1]["detail"],
                         {"persona": "choose one of the project's personas"})
        self.assertEqual(self.call(f"{url}/web-user", "PUT", {"steps": ["w1"]}, cookie=p["wes"])[0], 403,
                         "a test engineer does not set them")
        self.assertIn("clear them first", self.call("/api/projects/default/personas/web-user/delete", "POST", {},
                                                    cookie=admin)[1]["detail"]["persona"])
        self.assertEqual(self.call(f"{url}/web-user", "PUT", {"steps": []}, cookie=admin)[1]["manual"], {}, "none by hand")

    def test_the_steps_done_by_hand_are_next_to_each_other(self):
        admin, _ = self.setup_people()
        helpers.write(self.folder / "Scenarios" / "Long.json", {"name": "Long", "steps": [
            step("w1", "Web", "Tests/a.robot"), step("m1", "Multi", "Apps/office/Tests/o.robot"),
            step("w2", "Web", "Tests/a.robot"), {"id": "pause", "wait": 1}]})
        url = f"/api/e2e/scenarios/{quote('Long')}/manual/web-user"
        status, out = self.call(url, "PUT", {"steps": ["w1", "w2"]}, cookie=admin)
        self.assertEqual((status, out["detail"]), (400, {"steps": "steps next to each other (one part of the scenario)"}))
        self.assertIn("framework", self.call(url, "PUT", {"steps": ["pause"]}, cookie=admin)[1]["detail"]["steps"])
        status, out = self.call(url, "PUT", {"steps": ["m1", "w1"]}, cookie=admin)
        self.assertEqual(out["manual"]["web-user"]["steps"], ["w1", "m1"], "kept in the scenario's order")

    def test_an_opened_scenario_says_which_steps_the_person_does_by_hand(self):
        admin, p = self.setup_people()
        self.call(f"/api/e2e/scenarios/{quote('Mixed')}/manual/web-user", "PUT", {"steps": ["w1"]}, cookie=admin)
        url = f"/api/e2e/scenarios/{quote('Mixed')}"
        self.assertEqual(self.call(url, cookie=p["wes"])[1].get("by_hand"), {"steps": ["w1"], "persona": "Web user",
                         "list": [{"id": "w1", "no": 1, "title": "A"}], "auto": []}, "each with its number, none Auto yet")
        self.assertNotIn("by_hand", self.call(url, cookie=p["nora"])[1], "no persona: every step runs")
        self.assertNotIn("by_hand", self.call(url, cookie=admin)[1], "an administrator with no persona")
        self.assertNotIn("by_hand", self.call(f"/api/e2e/scenarios/{quote('Web flow')}", cookie=p["wes"])[1],
                         "none set for that scenario")
        status, run = self.call(f"/api/e2e/scenarios/{quote('Web flow')}/run", "POST", {"mode": "dry"}, cookie=p["wes"])
        self.assertEqual(status, 200, run)
        self.assertIsNone(self.call(f"/api/e2e/jobs/{run['job']}", cookie=p["wes"])[1]["by_hand"],
                          "a run with no step done by hand marks none")

    def test_the_person_runs_their_steps_by_hand_or_automatically_and_the_choice_is_remembered(self):
        """Owner (9 Dec): a persona's user chooses, before a run, Manual or Auto for each of their steps; Auto runs the
        step as automated (checked as such, not waited for), Manual waits as before; the choice is kept for them."""
        admin, p = self.setup_people()
        helpers.write(self.folder / "Scenarios" / "Hand.json", {"name": "Hand", "steps": [
            {"id": "before", "wait": 0.1}, step("w1", "Web", "Tests/a.robot"), {"id": "after", "wait": 0.1}]})
        self.call("/api/e2e/scenarios/Hand/manual/web-user", "PUT",
                  {"steps": ["w1"], "values": [{"name": "Ticket", "required": True}]}, cookie=admin)
        listed = {s["name"]: s for s in self.call("/api/e2e/scenarios", cookie=p["wes"])[1]["scenarios"]}
        self.assertEqual(listed["Hand"]["by_hand"]["list"], [{"id": "w1", "no": 2, "title": "A"}], "the list names them")
        self.assertNotIn("by_hand", listed["Web flow"])
        check = "/api/e2e/scenarios/Hand/check"
        self.assertTrue(self.call(check + "?auto=%2C", cookie=p["wes"])[1]["ok"], "all Manual: the step is not checked")
        self.assertEqual({x["step"] for x in self.call(check + "?auto=%2Cw1", cookie=p["wes"])[1]["problems"]}, {"w1"},
                         "Auto: checked as an automated step")
        self.assertEqual(self.call("/api/e2e/scenarios/Hand/run", "POST", {"mode": "dry", "auto_steps": "w1"},
                                   cookie=p["wes"])[0], 400)

        def started(body, names=("Hand",)):
            url = "/api/e2e/runs/batch" if len(names) > 1 else "/api/e2e/scenarios/Hand/run"
            status, run = self.call(url, "POST", {"mode": "dry", **body, **({"scenarios": list(names)} if len(names) > 1 else {})},
                                    cookie=p["wes"])
            self.assertEqual(status, 200, run)
            params = self.platform.store.get_job(run["job"])["params"]
            self.call(f"/api/e2e/jobs/{run['job']}/stop", "POST", {}, cookie=p["wes"])
            for _ in range(600):
                if self.platform.store.get_job(run["job"])["status"] not in ("QUEUED", "RUNNING"):
                    break
                time.sleep(0.1)
            return params
        self.assertNotIn("by_hand", started({"auto_steps": ["w1"]}), "Auto: the run waits at none")
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["wes"])[1]["by_hand"]["auto"], ["w1"], "remembered")
        self.assertEqual(self.p_audit("manual_choice_set")[-1]["target"], "default/Hand/wes")
        self.assertNotIn("by_hand", started({}), "no choice sent (a rerun, a request elsewhere): the remembered one")
        self.call("/api/e2e/scenarios/Hand/manual/web-user", "PUT", {"steps": ["w1"]}, cookie=admin)
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["wes"])[1]["by_hand"]["auto"], ["w1"],
                         "an administrator's change of the values keeps the member's choice")
        self.assertEqual(started({"auto_steps": []})["by_hand"], ["w1"], "Manual again: the run waits there")
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["wes"])[1]["by_hand"]["auto"], [])
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["nora"])[1].get("by_hand"), None,
                         "another member's runs: theirs")
        # a batch: one choice for each scenario (the batch's job runs them with the steps left by hand)
        helpers.write(self.folder / "Scenarios" / "Hand two.json", {"name": "Hand two", "steps": [
            step("w1", "Web", "Tests/a.robot"), {"id": "after", "wait": 0.1}]})
        self.call(f"/api/e2e/scenarios/{quote('Hand two')}/manual/web-user", "PUT", {"steps": ["w1"]}, cookie=admin)
        started({"auto_steps": {"Hand": [], "Hand two": ["w1"]}}, names=("Hand", "Hand two"))
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Hand two')}", cookie=p["wes"])[1]["by_hand"]["auto"], ["w1"])
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["wes"])[1]["by_hand"]["auto"], [])

    def test_the_person_sets_manual_or_auto_on_the_scenarios_list_without_a_run(self):
        """Owner (9 Dec): the choice is changed on the Scenarios list itself (each of the person's steps, on its row):
        kept for their next runs, nothing runs; only for their own steps."""
        admin, p = self.setup_people()
        helpers.write(self.folder / "Scenarios" / "Hand.json", {"name": "Hand", "steps": [
            step("w1", "Web", "Tests/a.robot"), {"id": "after", "wait": 0.1}]})
        self.call("/api/e2e/scenarios/Hand/manual/web-user", "PUT", {"steps": ["w1"]}, cookie=admin)
        url = "/api/e2e/scenarios/Hand/my-steps"
        jobs = len(self.platform.store.list_jobs())
        status, out = self.call(url, "PUT", {"auto_steps": ["w1", "after"]}, cookie=p["wes"])
        self.assertEqual(status, 200, out)
        self.assertEqual(out["auto"], ["w1"], "only the person's own steps")
        self.assertEqual(out["list"], [{"id": "w1", "no": 1, "title": "A"}])
        self.assertEqual(self.call("/api/e2e/scenarios/Hand", cookie=p["wes"])[1]["by_hand"]["auto"], ["w1"])
        self.assertEqual(self.p_audit("manual_choice_set")[-1]["target"], "default/Hand/wes")
        self.assertEqual(len(self.platform.store.list_jobs()), jobs, "nothing runs")
        status, run = self.call("/api/e2e/scenarios/Hand/run", "POST", {"mode": "dry"}, cookie=p["wes"])
        self.assertNotIn("by_hand", self.platform.store.get_job(run["job"])["params"], "the next run uses it")
        self.call(f"/api/e2e/jobs/{run['job']}/stop", "POST", {}, cookie=p["wes"])
        self.assertEqual(self.call(url, "PUT", {"auto_steps": []}, cookie=p["wes"])[1]["auto"], [], "Manual again")
        for bad in ({}, {"auto_steps": "w1"}, {"auto_steps": [1]}):
            self.assertEqual(self.call(url, "PUT", bad, cookie=p["wes"])[0], 400, bad)
        self.assertEqual(self.call(url, "PUT", {"auto_steps": ["w1"]}, cookie=p["nora"])[0], 404, "no step of theirs")
        self.assertEqual(self.call(url, "PUT", {"auto_steps": ["w1"]}, cookie=p["sue"])[0], 403,
                         "a scenario their persona does not see")

    # ---------------- stage 4: the run of a persona pauses there; Continue by the run's starter ----------------

    def test_a_run_started_by_the_persona_carries_its_manual_part(self):
        admin, p = self.setup_people()
        self.call(f"/api/e2e/scenarios/{quote('Mixed')}/manual/web-user", "PUT",
                  {"steps": ["w1"], "values": [{"name": "Ticket", "required": True}]}, cookie=admin)
        self.platform.settings.save({"scenario.manual_wait_minutes": 5})
        from qeip.auth import ACTOR, PROJECT
        marks = (PROJECT.set("default"), ACTOR.set("wes"))
        try:
            part = self.platform.e2e.manual_part("Mixed", "local")
            self.assertEqual(part, {"steps": ["w1"], "values": [{"name": "Ticket", "required": True}], "within": 300,
                                    "persona": "Web user", "by": "wes"})
            self.assertIsNone(self.platform.e2e.manual_part("Web flow", "local"), "none set for that scenario")
            ACTOR.set("nora")
            self.assertIsNone(self.platform.e2e.manual_part("Mixed", "local"), "no persona: every step runs")
        finally:
            ACTOR.reset(marks[1])
            PROJECT.reset(marks[0])

    def test_only_the_runs_starter_presses_continue_once_with_the_required_values(self):
        _, p = self.setup_people()
        results = self.folder / "Results" / "Mixed-20261109-121212"
        helpers.write(results / "01 w1" / "manual.json", {"step": "w1", "status": "waiting", "by": "wes",
                                                         "persona": "Web user", "within": 300, "asked_at": 1.0,
                                                         "steps": [{"id": "w1", "title": ""}],
                                                         "values": [{"name": "Ticket", "required": True}]})
        job = self.platform.store.create_job("e2e", title="Run scenario Mixed",
                                             params={"e2e_scenario": "Mixed", "mode": "run", "results": str(results)})
        self.platform.store.update_job(job, status="RUNNING")
        status, body = self.call(f"/api/e2e/jobs/{job}/manual", cookie=p["wes"])
        self.assertEqual((status, [w["step"] for w in body["waiting"]]), (200, ["w1"]))
        url = f"/api/e2e/jobs/{job}/continue"
        self.assertEqual(self.call(url, "POST", {"step": "w1", "values": {"Ticket": "T-1"}}, cookie=p["nora"])[0], 403,
                         "only who started the run")
        self.assertEqual(self.call(url, "POST", {"step": "w1", "values": {}}, cookie=p["wes"])[1]["detail"],
                         {"values": "give Ticket"})
        self.assertEqual(self.call(url, "POST", {"step": "w1", "values": {"Ticket": "T-1"}}, cookie=p["wes"]),
                         (200, {"continued": "w1"}))
        self.assertEqual(self.call(url, "POST", {"step": "w1", "values": {"Ticket": "T-2"}}, cookie=p["wes"])[0], 409,
                         "Continue counts once")
        row = self.p_audit("manual_continued")[-1]
        self.assertEqual((row["actor"], row["after"]["values"]), ("wes", ["Ticket"]), "names, not values")
        self.platform.store.update_job(job, status="DONE")
        self.assertEqual(self.call(url, "POST", {"step": "w1"}, cookie=p["wes"])[0], 409, "a finished run takes none")

    def test_a_real_run_pauses_at_the_steps_done_by_hand_and_continue_finishes_it(self):
        """End to end: the run process itself (python -m e2e run), started through the portal by a member whose
        persona does the middle step by hand: it waits, Continue with the value, the run passes and says who did it."""
        import time
        admin, p = self.setup_people()
        helpers.write(self.folder / "Scenarios" / "Hand.json", {"name": "Hand", "steps": [
            {"id": "before", "wait": 0.1}, step("w1", "Web", "Tests/a.robot"), {"id": "after", "wait": 0.1}]})
        self.call(f"/api/e2e/scenarios/Hand/manual/web-user", "PUT",
                  {"steps": ["w1"], "values": [{"name": "Ticket", "required": True}]}, cookie=admin)
        status, refused = self.call("/api/e2e/scenarios/Hand/run", "POST", {"mode": "run"}, cookie=p["nora"])
        self.assertEqual((status, refused["detail"]["check"]["problems"][0]["step"]), (422, "w1"),
                         "no persona: the step runs, so what it needs is checked")
        check = "/api/e2e/scenarios/Hand/check"
        self.assertEqual({x["step"] for x in self.call(check, cookie=p["nora"])[1]["problems"]}, {"w1"})
        self.assertEqual(self.call(check, cookie=p["wes"])[1]["ok"], True,
                         "the page's Check leaves out the step its person does by hand, as the run's start does")
        status, run = self.call("/api/e2e/scenarios/Hand/run", "POST", {"mode": "run"}, cookie=p["wes"])
        self.assertEqual(status, 200, run)
        job, waiting, end = run["job"], [], time.monotonic() + 120
        while not waiting and time.monotonic() < end:
            waiting = self.call(f"/api/e2e/jobs/{job}/manual", cookie=p["wes"])[1].get("waiting") or []
            time.sleep(0.3)
        self.assertTrue(waiting, "\n".join(self.call(f"/api/e2e/jobs/{job}", cookie=admin)[1].get("lines", [])[-30:]))
        self.assertEqual((waiting[0]["step"], waiting[0]["by"], waiting[0]["within"]), ("w1", "wes", 7200))
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}", cookie=p["wes"])[1]["by_hand"],
                         {"steps": ["w1"], "persona": "Web user"}, "the run's page marks the step done by hand")
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}/continue", "POST", {"step": "w1", "values": {"Ticket": "T-9"}},
                                   cookie=p["wes"])[0], 200)
        while time.monotonic() < end:
            j = self.call(f"/api/e2e/jobs/{job}", cookie=p["wes"])[1]
            if j["status"] != "RUNNING":
                break
            time.sleep(0.3)
        self.assertEqual(j["status"], "PASS", "\n".join(j.get("lines", [])[-30:]))
        latest = self.call("/api/e2e/runs?scenario=Hand", cookie=p["wes"])[1]["runs"][0]
        manual = next(s for s in latest["detail"] if s["step"] == "w1")
        self.assertEqual((manual["status"], manual["manual"]["by"], manual["produced"]), ("PASS", "wes", {"Ticket": "T-9"}))

    def test_the_steps_done_by_hand_follow_a_renamed_scenario_and_go_with_a_deleted_one(self):
        admin, p = self.setup_people()
        web = self.call("/api/e2e/scenarios/Mixed/manual", cookie=admin)[1]["personas"]
        web = next(x["id"] for x in web if x["name"] == "Web user")
        values = [{"name": "Ticket", "required": True}]
        self.assertEqual(self.call(f"/api/e2e/scenarios/Mixed/manual/{web}", "PUT", {"steps": ["w1"], "values": values},
                                   cookie=admin)[0], 200)
        opened = self.call("/api/e2e/scenarios/Mixed", cookie=admin)[1]       # renamed as the editor saves it
        status, saved = self.call("/api/e2e/scenarios/Mixed", "PUT", {"scenario": {**opened, "name": "Mixed renamed"},
                                                                     "updated": opened["updated"]}, cookie=admin)
        self.assertEqual((status, saved.get("name")), (200, "Mixed renamed"), saved)
        manual = self.platform.projects.get("default")["manual_steps"]
        self.assertNotIn("Mixed", manual)
        self.assertEqual(manual["Mixed renamed"][web], {"steps": ["w1"], "values": values})
        view = self.call(f"/api/e2e/scenarios/{quote('Mixed renamed')}/manual", cookie=admin)[1]
        self.assertEqual(view["manual"][web]["steps"], ["w1"],
                         "the Done by hand tab of the renamed scenario shows it")
        self.assertEqual(self.p_audit("manual_steps_moved")[-1]["target"], "default/Mixed -> Mixed renamed")
        # an edit that keeps the name moves nothing
        opened = self.call(f"/api/e2e/scenarios/{quote('Mixed renamed')}", cookie=admin)[1]
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Mixed renamed')}", "PUT",
                                   {"scenario": {**opened, "description": "edited"}, "updated": opened["updated"]},
                                   cookie=admin)[0], 200)
        self.assertIn("Mixed renamed", self.platform.projects.get("default")["manual_steps"])
        self.assertEqual(len(self.p_audit("manual_steps_moved")), 1)
        # deleted: the setting goes; a new scenario of that name starts with none
        self.assertEqual(self.call(f"/api/e2e/scenarios/{quote('Mixed renamed')}/delete", "POST", {}, cookie=admin)[0], 200)
        self.assertNotIn("Mixed renamed", self.platform.projects.get("default")["manual_steps"])
        self.assertEqual(self.p_audit("manual_steps_dropped")[-1]["target"], "default/Mixed renamed")
        self.assertEqual(self.call("/api/projects/default/members/wes/persona", "PUT", {"persona": ""}, cookie=admin)[0], 200)
        self.assertEqual(self.call(f"/api/projects/default/personas/{web}/delete", "POST", {}, cookie=admin)[0], 200,
                         "a persona whose only manual steps were in the deleted scenario may go")

    def test_a_step_removed_after_the_setup_is_run_by_no_one_by_hand(self):
        admin, p = self.setup_people()
        web = next(x["id"] for x in self.call("/api/e2e/scenarios/Mixed/manual", cookie=admin)[1]["personas"]
                   if x["name"] == "Web user")
        self.assertEqual(self.call(f"/api/e2e/scenarios/Mixed/manual/{web}", "PUT", {"steps": ["w1"]}, cookie=admin)[0], 200)
        from qeip.auth import ACTOR, PROJECT
        marks = (PROJECT.set("default"), ACTOR.set("wes"))
        try:
            self.assertEqual(self.platform.e2e.manual_part("Mixed", "local")["steps"], ["w1"])
            helpers.write(self.folder / "Scenarios" / "Mixed.json", {"name": "Mixed", "steps": [
                step("w2", "Web", "Tests/a.robot"), step("m1", "Multi", "Apps/office/Tests/o.robot")]})
            self.assertIsNone(self.platform.e2e.manual_part("Mixed", "local"), "w1 is gone: every step runs")
        finally:
            ACTOR.reset(marks[1])
            PROJECT.reset(marks[0])

    def running(self, scenario, results):
        job = self.platform.store.create_job("e2e", title=f"Run scenario {scenario}",
                                             params={"e2e_scenario": scenario, "mode": "run", "results": str(results)})
        self.platform.store.update_job(job, status="RUNNING")
        return job

    def test_a_run_outside_the_persona_is_not_found_by_its_job_number(self):
        _, p = self.setup_people()
        job = self.running("Store flow", self.folder / "Results" / "Store flow-20261109-131313")
        for path, method in ((f"/api/e2e/jobs/{job}", "GET"), (f"/api/e2e/jobs/{job}/manual", "GET"),
                             (f"/api/e2e/jobs/{job}/checkpoints", "GET"), (f"/api/e2e/jobs/{job}/stop", "POST")):
            self.assertEqual(self.call(path, method, {} if method == "POST" else None, cookie=p["wes"])[0], 404,
                             f"{method} {path}: a run the persona does not see")
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}", cookie=p["sue"])[0], 200, "its persona sees it")
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}", cookie=p["nora"])[0], 200, "no persona: every run")

    @staticmethod
    def waits(results, checkpoint="approve", manual="hand", by="sue"):
        """A run folder with a Checkpoint and a step done by hand (started by `by`) both waiting."""
        helpers.write(results / f"01 {checkpoint}" / "checkpoint.json",
                      {"step": checkpoint, "message": "Release?", "within": 60, "on_timeout": "fail", "asked_at": 1.0,
                       "status": "waiting"})
        helpers.write(results / f"02 {manual}" / "manual.json",
                      {"step": manual, "status": "waiting", "by": by, "persona": "", "within": 300, "asked_at": 1.0,
                       "steps": [{"id": manual, "title": ""}], "values": []})
        return results

    def test_a_run_outside_the_persona_takes_no_answer_nor_continue_from_it(self):
        """NEW-325: answering a Checkpoint and pressing Continue are refused, as not found, to a member who holds the
        right to run scenarios but whose persona does not see the run's scenario (a batch: any one of them); nothing
        is written. Who sees it answers."""
        _, p = self.setup_people()
        results = self.waits(self.folder / "Results" / "Store flow-20261109-151515")
        job = self.running("Store flow", results)
        answer = (f"/api/e2e/jobs/{job}/checkpoint", {"step": "approve", "decision": "confirm"})
        go_on = (f"/api/e2e/jobs/{job}/continue", {"step": "hand", "values": {}})
        for path, body in (answer, go_on, (answer[0], {**answer[1], "run": results.name}),
                           (go_on[0], {**go_on[1], "run": results.name})):
            status, said = self.call(path, "POST", body, cookie=p["wes"])
            self.assertEqual((status, said.get("error")), (404, "no such run"), f"{path} {body}")
        self.assertFalse((results / "01 approve" / "decision.json").exists(), "no answer written")
        self.assertFalse((results / "02 hand" / "continue.json").exists(), "no Continue written")
        self.assertEqual(self.call(answer[0], "POST", answer[1], cookie=p["sue"]),
                         (200, {"decided": "confirm", "step": "approve"}), "its persona answers")
        self.assertEqual(json.loads((results / "01 approve" / "decision.json").read_text(encoding="utf-8"))["by"], "sue")
        self.assertEqual(self.call(go_on[0], "POST", go_on[1], cookie=p["sue"]), (200, {"continued": "hand"}))
        # a batch with one scenario the persona sees and one it does not: the whole batch is not found, even for the
        # run folder of the scenario it does see
        web = self.waits(self.folder / "Results" / "Web flow-20261109-161616", by="nora")
        store = self.waits(self.folder / "Results" / "Store flow-20261109-161616", checkpoint="ok", manual="go",
                           by="nora")
        batch = self.platform.store.create_job("e2e", title="Run scenarios", params={
            "e2e_scenarios": ["Web flow", "Store flow"], "mode": "run", "results": str(web),
            "results_all": [str(web), str(store)]})
        self.platform.store.update_job(batch, status="RUNNING")
        for who in ("wes", "sue"):
            for path, body in ((f"/api/e2e/jobs/{batch}/checkpoint", {"step": "approve", "decision": "confirm",
                                                                       "run": web.name}),
                               (f"/api/e2e/jobs/{batch}/checkpoint", {"step": "ok", "decision": "reject"}),
                               (f"/api/e2e/jobs/{batch}/continue", {"step": "hand", "run": web.name}),
                               (f"/api/e2e/jobs/{batch}/continue", {"step": "go"})):
                self.assertEqual(self.call(path, "POST", body, cookie=p[who])[0], 404, f"{who}: {path} {body}")
        self.assertFalse([*web.glob("*/decision.json"), *web.glob("*/continue.json"),
                          *store.glob("*/decision.json"), *store.glob("*/continue.json")], "nothing written")
        self.assertEqual(self.call(f"/api/e2e/jobs/{batch}/checkpoint", "POST", {"step": "ok", "decision": "reject"},
                                   cookie=p["nora"])[0], 200, "no persona: every run")
        self.assertEqual(self.call(f"/api/e2e/jobs/{batch}/continue", "POST", {"step": "hand", "run": web.name},
                                   cookie=p["nora"])[0], 200)
        self.assertTrue((store / "01 ok" / "decision.json").exists() and (web / "02 hand" / "continue.json").exists())

    def test_a_waiting_run_says_so_once_and_again_shortly_before_the_wait_ends(self):
        self.setup_people()
        self.platform.auth.update_user("wes", email="wes@example.com")
        self.platform.alerts.smtp_save({"host": "127.0.0.1", "port": 25, "sender": "qe@example.com", "security": "none"})
        mails = []
        self.platform.alerts.mail = lambda to, subject, lines: mails.append((to, subject, lines)) or ", ".join(to)
        results = self.folder / "Results" / "Mixed-20261109-141414"
        asked = time.time()
        helpers.write(results / "01 w1" / "manual.json", {"step": "w1", "status": "waiting", "by": "wes",
                                                         "persona": "Web user", "within": 7200, "asked_at": asked,
                                                         "steps": [{"id": "w1", "title": "Ship the order"}],
                                                         "values": [{"name": "Ticket", "required": True}]})
        job = self.running("Mixed", results)
        notices = self.platform.e2e.manual_notices
        self.assertEqual(notices(asked + 5), 1, "it says so when it starts waiting")
        self.assertEqual(notices(asked + 60), 0, "once")
        self.assertEqual(notices(asked + 7200 - 16 * 60), 0, "no reminder yet")
        self.assertEqual(notices(asked + 7200 - 10 * 60), 1, "the reminder, 15 minutes before the end at most")
        self.assertEqual(notices(asked + 7200 - 60), 0, "once")
        self.assertEqual([m[0] for m in mails], [["wes@example.com"]] * 2, "to the person who started the run")
        self.assertIn("is waiting for the steps done by hand", mails[0][1])
        self.assertIn("Steps to do by hand: Ship the order", mails[0][2])
        self.assertIn("Press Continue by", mails[1][2][3])
        self.assertIn("still waits", mails[1][1])
        events = self.platform.store.rows("events", {"kind": "manual_waiting"}, order="id")
        self.assertEqual([(e["severity"], e["ref"]["job"]) for e in events], [("info", job), ("warn", job)])
        helpers.write(results / "01 w1" / "manual.json", {"step": "w1", "status": "continued", "by": "wes",
                                                         "within": 7200, "asked_at": asked})
        self.platform.store.update_job(job, status="DONE")
        self.assertEqual(notices(asked + 7300), 0, "nothing for a run no longer waiting")

    def p_audit(self, action):
        return self.platform.store.rows("audit", {"action": action}, order="id")


if __name__ == "__main__":
    unittest.main()
