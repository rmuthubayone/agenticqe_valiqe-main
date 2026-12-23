"""
The Scenario Builder edition (python -m e2e serve: VALIQE with only the builder's screens, qeip/editions.py) with
VALIQE's sign-in, roles and administration: off until the first administrator; then the builder's routes need
VALIQE's permissions, run results need a session, and administrators configure the folder's frameworks
(frameworks.json, checked before it is written, e2e/folder_admin.py) and its settings (config.json); every change
is in VALIQE's one audit trail.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import os
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip import auth as auth_mod


def framework(root):
    helpers.write(root / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
    helpers.write(root / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
    return root


class StandaloneAccessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        framework(work / "Web-Framework")
        framework(work / "Shop-Framework")              # next to the scenario folder, not used yet
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"Comment": "kept", "frameworks": {"Web": {"path": "../Web-Framework"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": []})
        helpers.write(self.folder / "Results" / "Flow-20261109-101010" / "log.html", "<html>log</html>")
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

    def call(self, path, method="GET", body=None, cookie=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                text = resp.read()
                return resp.status, (text if raw else json.loads(text)), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()), None

    def test_notification_channels_of_the_folder(self):
        # the notify package takes webhooks on its services' hosts only: this local one is added for the test
        from unittest import mock
        patch = mock.patch.dict(os.environ, {"NOTIFY_WEBHOOK_HOSTS": "127.0.0.1"})
        patch.start()
        self.addCleanup(patch.stop)
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        viewer = self.user(admin, "vic", "viewer")
        patch = mock.patch.dict(os.environ, {"QEIP_ALLOW_HTTP_WEBHOOKS": "1"})     # this local hook is plain http
        patch.start()
        self.addCleanup(patch.stop)
        hook = "http://127.0.0.1:9/workflows/x/invoke?sig=SECRET999"
        status, body, _ = self.call("/api/notifications", "PUT", {"channels": [{"service": "teams", "name": "QE", "url": hook,
                                                                      "when": "failures"}],
                                                         "link_base": "https://builder.example.com"}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertNotIn("SECRET", json.dumps(body))
        self.assertEqual((body["link_base"], body["options"]["results"]), ("https://builder.example.com", {"scenario": "Scenario runs"}))
        self.assertEqual(self.call("/api/notifications", cookie=viewer)[0], 403)
        self.assertIn("SECRET", (self.folder / ".access" / "notifications.json").read_text(encoding="utf-8"))
        notifications = self.platform.notifications          # VALIQE's notifications, a finish hook of its run queue
        self.assertIn(notifications.after_job, self.platform.runner._hooks["e2e"])
        self.assertEqual(notifications.port, self.builder.server.server_address[1])
        rows = self.call("/api/audit?kind=config&q=notifications_saved", cookie=admin)[1]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("SECRET", json.dumps(rows))
        sent = []
        notifications.poster = lambda url, message, **kw: sent.append(message) or 202
        notifications.background = False
        results = self.folder / "Results" / "Flow-20261109-111111"
        helpers.write(results / "run.json", {"failed_steps": 1, "rows": [{"steps": [
            {"id": "s1", "framework": "Web", "status": "FAIL", "reason": "boom"}]}]})
        job = self.platform.store.create_job("e2e", title="Run scenario Flow",
                                             params={"e2e_scenario": "Flow", "mode": "run", "results": str(results)})
        self.platform.store.update_job(job, status="FAILED", started_at=1.0, ended_at=2.0)
        self.platform.e2e.finish_run(self.platform.store.get_job(job))
        notifications.after_job(self.platform.store.get_job(job))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["attachments"][0]["content"]["actions"][0]["url"], f"https://builder.example.com/#/runs/{job}")
        # UX-19: the message says what failed, not only that a step failed
        self.assertIn("Step 1 s1 failed: boom", json.dumps(sent[0]))

    def user(self, admin, name, role):
        self.assertEqual(self.call("/api/users", "POST", {"name": name, "password": "first pass 1", "project": "default",
                                                          "role": role}, cookie=admin)[0], 200)
        _, _, c = self.call("/api/login", "POST", {"name": name, "password": "first pass 1"})
        cookie = c.split(";")[0]
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1", "password": f"{name} own pass"},
                                   cookie=cookie)[0], 200)
        return cookie

    def test_open_until_the_first_administrator_then_by_role(self):
        self.assertEqual(self.call("/api/e2e/scenarios")[0], 200, "open on this machine until an administrator exists")
        self.assertEqual(self.call("/api/e2e/results/Flow-20261109-101010/log.html", raw=True)[0], 200)
        status, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        admin = c.split(";")[0]
        self.assertTrue((self.folder / ".access" / "qeip.sqlite").is_file(), "the edition's data is the folder's .access")
        session = self.call("/api/session", cookie=admin)[1]["user"]
        self.assertEqual((session["project_name"], session["platform_admin"]), ("E2E", True), "the folder is the project")

        self.assertEqual(self.call("/api/e2e/scenarios")[0], 401)
        self.assertEqual(self.call("/api/e2e/results/Flow-20261109-101010/log.html", raw=True)[0], 401, "run results need a session")
        viewer = self.user(admin, "vic", "viewer")
        runner = self.user(admin, "rex", "executor")
        self.assertEqual(self.call("/api/e2e/scenarios", cookie=viewer)[0], 200)
        self.assertEqual(self.call("/api/e2e/state", "POST", {"scenario": {}}, cookie=viewer)[0] in (401, 403), False)
        self.assertEqual(self.call("/api/e2e/fields", "PUT", {"same fields": []}, cookie=viewer)[0], 403)
        self.assertEqual(self.call("/api/e2e/scenarios", "POST", {"name": "New"}, cookie=runner)[0], 403, "an executor makes nothing")
        self.assertEqual(self.call("/api/e2e/scenarios", "POST", {"name": "New"}, cookie=admin)[0], 200)
        self.assertEqual(self.call("/api/e2e/admin/frameworks", cookie=viewer)[0], 403, "administration is the administrators'")
        self.assertEqual(self.call("/api/users", cookie=runner)[0], 403)
        self.assertEqual(self.call("/api/roles", "POST", {"name": "Author", "copy_of": "viewer"}, cookie=admin)[0], 200)

        rows = self.call("/api/audit?kind=config", cookie=admin)[1]
        self.assertIn(("scenario_created", "New", "ann"), [(r["action"], r["target"], r["actor"]) for r in rows])

    def test_every_scenarios_last_run_is_found_past_the_newest_30(self):
        """BUG-47: a scenario run before the folder's newest 30 runs still shows its last run."""
        import os
        import time as time_mod
        results = self.folder / "Results"
        now = time_mod.time()
        for n in range(36):
            name = "Old Flow" if n == 0 else "Busy Flow"
            run = results / f"{name}-202611{n:02d}"
            helpers.write(run / "run.json", {"scenario": name, "file": f"{name}.json", "started": f"2026-11-{n:02d}",
                                             "rows": [], "failed_steps": 0})
            os.utime(run, (now - 1000 + n, now - 1000 + n))
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        self.assertEqual(len(self.call("/api/e2e/runs", cookie=admin)[1]["runs"]), 30)
        latest = self.call("/api/e2e/runs?latest=1", cookie=admin)[1]["runs"]
        self.assertEqual(sorted(r["scenario"] for r in latest), ["Busy Flow", "Old Flow"])

    def test_a_save_over_someone_elses_newer_save_is_refused(self):
        """BUG-45: the frameworks and the same fields are saved only over the version the page read."""
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        first = self.call("/api/e2e/admin/frameworks", cookie=admin)[1]["version"]
        body = {"frameworks": {"Web": {"path": "../Web-Framework"}}}
        status, saved, _ = self.call("/api/e2e/admin/frameworks", "PUT", {**body, "version": first}, cookie=admin)
        self.assertEqual(status, 200, saved)
        status, refused, _ = self.call("/api/e2e/admin/frameworks", "PUT", {**body, "version": first}, cookie=admin)
        self.assertEqual(status, 409, "a second page still holding the first version")
        self.assertIn("changed by someone else", refused["error"] if isinstance(refused, dict) and "error" in refused else str(refused))
        status, _, _ = self.call("/api/e2e/admin/frameworks", "PUT", {**body, "version": saved["version"]}, cookie=admin)
        self.assertEqual(status, 200)

        fields = self.call("/api/e2e/fields", cookie=admin)[1]
        groups = {"groups": [{"name": "Order", "fields": ["Order", "Order Number"]}]}
        status, saved, _ = self.call("/api/e2e/fields", "PUT", {**groups, "version": fields["version"]}, cookie=admin)
        self.assertEqual(status, 200, saved)
        status, _, _ = self.call("/api/e2e/fields", "PUT", {**groups, "version": fields["version"]}, cookie=admin)
        self.assertEqual(status, 409)
        self.assertFalse(list(self.folder.glob("*.tmp*")) + list(self.folder.glob(".*.tmp*")), "no temporary file left")

    def test_saving_the_frameworks_keeps_what_the_form_does_not_show(self):
        """BUG-41: a Playwright framework saved from the Frameworks screen stays Playwright."""
        helpers.write(self.folder / "frameworks.json", {"Comment": "kept", "frameworks": {
            "Web": {"path": "../Web-Framework", "type": "playwright", "robot_options": ["--dryrun"]}}})
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        status, body, _ = self.call("/api/e2e/admin/frameworks", "PUT",
                                    {"frameworks": {"Web": {"path": "../Web-Framework"}}}, cookie=admin)
        self.assertEqual(status, 200, body)
        written = json.loads((self.folder / "frameworks.json").read_text(encoding="utf-8"))["frameworks"]["Web"]
        self.assertEqual(written.get("type"), "playwright", "the type is kept")
        self.assertNotIn("robot_options", written, "a setting the form shows and left empty is removed")

    def test_framework_configuration_and_folder_settings(self):
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        fw = self.call("/api/e2e/admin/frameworks", cookie=admin)[1]
        self.assertEqual([(f["name"], f["found"]) for f in fw["frameworks"]], [("Web", True)])
        self.assertEqual([f["path"] for f in fw["found"]], ["../Shop-Framework"], "framework folders next to it, not used yet")
        # NEW-220: a folder not used yet keeps its own name (no naming rule), each row names its family
        self.assertEqual([f["name"] for f in fw["found"]], ["Shop-Framework"])
        self.assertEqual([f["kind"] for f in fw["frameworks"]], ["robot"])
        self.assertTrue(all(g["python"] for g in fw["families"] if g["id"] == "robot"))
        # NEW-207: which families' steps take the extra run options, in the family maps' words
        self.assertEqual([g["label"] for g in fw["families"] if g["run_options"]], ["Robot Framework"])

        bad = {"frameworks": {"Web": {"path": "../Web-Framework", "keyword_steps": {"setup": "X"}}}}
        status, body, _ = self.call("/api/e2e/admin/frameworks", "PUT", bad, cookie=admin)
        self.assertEqual(status, 400, "checked as the builder reads it")
        self.assertNotIn("setup", (self.folder / "frameworks.json").read_text(encoding="utf-8"), "nothing written")

        good = {"ignore": ["Data.resource"], "frameworks": {
            "Web": {"path": "../Web-Framework", "keyword_steps": {"resources": ["Resources/Common.resource"], "suite_setup": "Open It"}},
            "Shop": {"path": "../Shop-Framework", "robot_options": ["--loglevel", "DEBUG"]}}}
        status, body, _ = self.call("/api/e2e/admin/frameworks", "PUT", good, cookie=admin)
        self.assertEqual(status, 200, body)
        written = json.loads((self.folder / "frameworks.json").read_text(encoding="utf-8"))
        self.assertEqual((written["Comment"], sorted(written["frameworks"]), written["ignore"]), ("kept", ["Shop", "Web"], ["Data.resource"]))
        self.assertEqual(sorted(self.call("/api/e2e/library", cookie=admin)[1]["frameworks"]), ["Shop", "Web"],
                         "the builder's library reads the new frameworks")
        self.assertTrue(list((self.folder / ".access" / "backups" / "scenario-folders" / "E2E").glob("frameworks.*.json")),
                        "the old file kept, in VALIQE's backups")

        status, body, _ = self.call("/api/e2e/admin/settings", "PUT", {"changes": {"TEST_DATA_FORMAT": "excel",
                                                                               "SIGN_IN.idle_minutes": 30}}, cookie=admin)
        self.assertEqual(status, 200, body)
        config = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["TEST_DATA_FORMAT"], "excel")
        self.assertEqual(self.platform.settings.get("auth.idle_minutes"), 30, "the sign-in rules are VALIQE's")
        self.assertEqual(self.call("/api/e2e/context", cookie=admin)[1]["test_data_format"], "excel")
        self.assertEqual(self.call("/api/e2e/admin/settings", "PUT", {"changes": {"TEST_DATA_FORMAT": "csv"}}, cookie=admin)[0], 400)
        actions = [r["action"] for r in self.call("/api/audit?kind=config", cookie=admin)[1]]
        self.assertTrue({"frameworks_saved", "settings_saved"} <= set(actions))


if __name__ == "__main__":
    unittest.main()
