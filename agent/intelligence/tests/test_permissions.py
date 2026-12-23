"""
Permissions (permissions.py): every API route has a rule (default deny), the
ready-made roles hold what the plan gives them, and the Scenario Builder's
actions need the permission named for them.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.permissions import BUILTIN_ROLES, PERMISSION_IDS, RULES, rule_for
from qeip.web import Router


class PermissionTests(unittest.TestCase):
    def test_live_sap_sessions_need_sap_automation(self):
        from qeip.permissions import rule_for
        self.assertEqual(rule_for("GET", "/api/sap-spy/tree"), "disc.sap")
        self.assertEqual(rule_for("GET", "/api/sap-spy/events"), "disc.sap")
        self.assertEqual(rule_for("GET", "/api/sap-spy/recordings"), "disc.view", "saved recordings stay readable")

    def test_every_route_has_a_rule(self):
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                router = Router()
                register_routes(router, p)
                routes = [(m, pattern) for m, _, _, pattern in router.routes]
            finally:
                p.close()
        self.assertGreater(len(routes), 200)
        missing = [f"{m} {pattern}" for m, pattern in routes if rule_for(m, pattern) is None]
        self.assertEqual(missing, [], "routes without a permission rule are refused to everyone")
        named = {need for _, _, need in RULES} - {"open", "signed", "member", "platform", "job"}
        self.assertEqual(named - set(PERMISSION_IDS), set(), "rules name only known permissions")

    def test_ready_made_roles(self):
        views = {p for p in PERMISSION_IDS if p.endswith(".view")}
        self.assertEqual(set(BUILTIN_ROLES["viewer"]["permissions"]), views)
        # owner 9 Dec: the Automation Scenario Builder only - its scenarios run, nothing changed, no other menu
        self.assertEqual(set(BUILTIN_ROLES["executor"]["permissions"]), {"asb.view", "asb.run", "asb.testdata", "exec.logs"})
        engineer = set(BUILTIN_ROLES["test_engineer"]["permissions"])
        self.assertTrue({"asb.scenario", "asb.testdata", "build.cases"} <= engineer)
        self.assertFalse({"project.manage", "project.secrets"} & engineer)
        self.assertEqual(set(BUILTIN_ROLES["project_admin"]["permissions"]), set(PERMISSION_IDS))

    def test_scenario_builder_rules(self):
        cases = {
            ("GET", "/api/e2e/scenarios"): "asb.view",
            ("POST", "/api/e2e/state"): "asb.view",
            ("POST", "/api/e2e/duplicates"): "asb.view",
            ("POST", "/api/e2e/scenarios"): "asb.scenario",
            ("PUT", "/api/e2e/scenarios/{name}"): "asb.scenario",
            # owner 15 Dec: taking a scenario out, copying and deleting it are their own permission
            ("POST", "/api/e2e/scenarios/{name}/delete"): "asb.manage",
            ("POST", "/api/e2e/scenarios/{name}/copy"): "asb.manage",
            ("GET", "/api/e2e/scenarios/{name}/export"): "asb.manage",
            ("POST", "/api/e2e/scenarios/import"): "asb.scenario",
            ("PUT", "/api/e2e/scenarios/{name}/testdata"): "asb.testdata",
            ("POST", "/api/e2e/scenarios/{name}/testdata/upload"): "asb.testdata",
            ("POST", "/api/e2e/scenarios/{name}/run"): "asb.run",
            ("POST", "/api/e2e/jobs/{job_id}/stop"): "asb.run",
            ("POST", "/api/e2e/jobs/{job_id}/checkpoint"): "asb.run",
            ("PUT", "/api/e2e/fields"): "asb.fields",
            ("GET", "/api/e2e/results/{rel:path}"): "asb.view",
            ("PUT", "/api/users/{name}"): "platform",
            ("POST", "/api/users/{name}/archive"): "platform",          # GAP-90: people are archived, never erased
            ("POST", "/api/users/{name}/restore"): "platform",
            ("PUT", "/api/projects/{pid}/members/{name}"): "project.manage",
            ("GET", "/api/apps/{app}/identities"): "project.secrets",
            ("POST", "/api/jobs/{job_id}/cancel"): "job",
            ("GET", "/api/session"): "open",
        }
        for (method, pattern), need in cases.items():
            self.assertEqual(rule_for(method, pattern), need, f"{method} {pattern}")


if __name__ == "__main__":
    unittest.main()
