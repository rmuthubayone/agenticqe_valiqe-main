"""
DEC-07 (review): the scenario folder's settings (config.json) are reachable in the full VALIQE portal, under
Platform settings > Automation Scenario Builder > Folder settings, with the one field list and the one save of the
Scenario Builder edition (e2e/folder_admin.py, /api/e2e/admin/settings); a message that sends an administrator to the
field names the screen of the edition it is in (config/editions.json, "folder_settings").

Checks:
    the portal's Platform settings page holds the Folder settings panel (the same route, filtered to the folder's fields)
    a save through the route changes API_HOSTS, and a run that was refused then passes the check
    only platform administrators read and change them (403 for others), and a save is audited
    each edition's message names its own place; a suite's refusal names the scenario
    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_folder_settings_portal -v
"""
import json
import unittest

import helpers
from test_one_builder import Installation  # noqa: E402  (sets E2E_PROJECT before the e2e package is first imported)

from e2e import api_steps  # noqa: E402

PORTAL_PATH = "Platform settings > Automation Scenario Builder > Folder settings > Runs (Hosts API steps may call)"
BUILDER_PATH = "Administration > Folder settings > Runs (Hosts API steps may call)"
API = {"name": "Api", "steps": [{"id": "call", "api": {"url": "http://api.example.test/x"}}]}


class FolderSettingsInPortal(Installation):
    def setUp(self):
        super().setUp()
        self.simple_folder()
        helpers.write(self.folder / "Scenarios" / "Api.json", API)
        helpers.write(self.folder / "Scenarios" / "Other.json",
                      {"name": "Other", "steps": [{"id": "c", "api": {"url": "http://other.example.test/x"}}]})

    def admin_and_viewer(self, client):
        _, _, c = client.call("/api/users", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        status = client.call("/api/users", {"name": "vic", "password": "first pass 1", "project": "default",
                                            "role": "viewer"}, cookie=admin)[0]
        self.assertEqual(status, 200)
        _, _, c = client.call("/api/login", {"name": "vic", "password": "first pass 1"})
        viewer = c.split(";")[0]
        client.call("/api/account/password", {"current": "first pass 1", "password": "vic own pass 22"}, cookie=viewer)
        return admin, viewer

    def test_the_portals_settings_page_has_the_folder_settings_panel_on_the_one_route(self):
        source = (helpers.PLATFORM / "ui" / "js" / "views" / "admin.js").read_text(encoding="utf-8")
        self.assertIn("Automation Scenario Builder › Folder settings", source)
        self.assertIn('api("/api/e2e/admin/settings"', source)
        self.assertEqual(source.count('"/api/e2e/admin/settings"'), 2)       # read and save: no copy of the fields
        self.assertNotIn("Hosts API steps may call", source)
        platform, server, client = self.start("valiqe")
        status, body, _ = client.call("/api/e2e/admin/settings")
        self.assertEqual(status, 200)
        field = next(f for f in body["fields"] if f["key"] == "API_HOSTS")
        self.assertEqual((field["label"], field["group"]), ("Hosts API steps may call", "Runs"))

    def test_a_save_through_the_route_lets_a_refused_run_pass_the_check(self):
        platform, server, client = self.start("valiqe")
        admin, viewer = self.admin_and_viewer(client)
        status, refused, _ = client.call("/api/e2e/scenarios/Api/run", {"mode": "dry", "environment": "qa"}, cookie=admin)
        self.assertEqual(status, 422)
        self.assertEqual(refused["error"],
                         "No servers are listed yet for API steps in the environment 'qa': this run calls "
                         f"api.example.test. Nothing was run. An administrator adds it in {PORTAL_PATH}.")
        status, saved, _ = client.call("/api/e2e/admin/settings", {"changes": {"API_HOSTS": {"qa": "api.example.test"}}},
                                       method="PUT", cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads((self.folder / "config.json").read_text(encoding="utf-8"))["API_HOSTS"],
                         {"qa": "api.example.test"})
        status, started, _ = client.call("/api/e2e/scenarios/Api/run", {"mode": "dry", "environment": "qa"}, cookie=admin)
        self.assertEqual(status, 200, started)
        done = self.wait(client, started["job"], admin)
        self.assertEqual(done["status"], "PASS", done)
        # another environment's list does not apply
        status, other, _ = client.call("/api/e2e/scenarios/Api/run", {"mode": "dry", "environment": "uat"}, cookie=admin)
        self.assertEqual(status, 422)
        self.assertIn("the environment 'uat'", other["error"])
        rows = client.call("/api/audit?kind=config", cookie=admin)[1]
        self.assertIn("settings_saved", [r["action"] for r in rows])

    def test_only_a_platform_administrator_reads_or_changes_them(self):
        platform, server, client = self.start("valiqe")
        admin, viewer = self.admin_and_viewer(client)
        self.assertEqual(client.call("/api/e2e/admin/settings", cookie=viewer)[0], 403)
        status = client.call("/api/e2e/admin/settings", {"changes": {"API_HOSTS": {"*": "evil.example.test"}}},
                             method="PUT", cookie=viewer)[0]
        self.assertEqual(status, 403)
        self.assertEqual(client.call("/api/e2e/admin/settings", {"changes": {"API_HOSTS": {"*": "x"}}}, method="PUT")[0], 401)
        self.assertFalse((self.folder / "config.json").is_file() and "API_HOSTS" in json.loads(
            (self.folder / "config.json").read_text(encoding="utf-8")))

    def test_each_editions_message_names_its_own_screen(self):
        found = {"qa": ["api.example.test"]}
        self.assertIn(PORTAL_PATH, api_steps.not_allowed_message(found, "run", {"qa": True}, "valiqe"))
        self.assertIn(BUILDER_PATH, api_steps.not_allowed_message(found, "run", {"qa": True}, "scenario_builder"))
        self.assertNotIn("Platform settings", api_steps.not_allowed_message(found, "step", None, "scenario_builder"))
        self.assertIn(PORTAL_PATH, api_steps.not_allowed_message(found, "redirect", None, "an unknown edition"))
        platform, server, client = self.start("scenario_builder")
        status, refused, _ = client.call("/api/e2e/scenarios/Api/run", {"mode": "dry", "environment": "qa"})
        self.assertEqual(status, 422)
        self.assertIn(BUILDER_PATH, refused["error"])
        self.assertNotIn("Platform settings", refused["error"])

    def test_a_suite_refusal_names_the_scenario_that_was_refused(self):
        from qeip.web import ApiError
        platform, server, client = self.start("valiqe")
        with self.assertRaises(ApiError) as refused:         # a schedule's several scenarios (run_many)
            platform.e2e.run_many(["Other", "Api"], {"mode": "dry", "environment": "qa"})
        self.assertEqual(refused.exception.status, 422)
        self.assertTrue(refused.exception.message.startswith("Scenario 'Other': "), refused.exception.message)
        self.assertIn("other.example.test", refused.exception.message)
        self.assertNotIn("api.example.test", refused.exception.message)


    def test_a_matrix_and_a_start_from_a_step_are_refused_with_the_same_message(self):
        platform, server, client = self.start("valiqe")
        out = platform.e2e.run_matrix("Api", {"mode": "dry", "environments": ["qa", "uat"]})
        self.assertEqual([e["job"] for e in out["matrix"]], [None, None])
        for entry in out["matrix"]:
            self.assertIn(f"the environment '{entry['environment']}'", entry["error"])
            self.assertIn(PORTAL_PATH, entry["error"])
        status, refused, _ = client.call("/api/e2e/scenarios/Api/run", {"mode": "dry", "from": "call"})
        self.assertEqual(status, 422)                               # starting from a step still checks that step
        self.assertIn("api.example.test", refused["error"])


if __name__ == "__main__":
    unittest.main()
