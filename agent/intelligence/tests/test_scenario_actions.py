"""Export, Copy and Delete of a scenario are their own permission (asb.manage; owner, 15 Dec): a role that builds
scenarios can be left without them. The three routes refuse such a role while saving still works, a custom role
saved before the permission existed keeps the three until an administrator takes them away, and the ready-made
roles are as before (the Test engineer holds them, the Executor and the Viewer do not).

Run:  python -m unittest test_scenario_actions      (from agent/intelligence/tests)
"""
import unittest

import helpers  # noqa: F401  (puts the platform on the path)
from qeip.permissions import ADDED, BUILTIN_ROLES, CATALOG, rule_for
from test_identity import Server

ROUTES = (("POST", "/api/e2e/scenarios/Any/copy", {}), ("POST", "/api/e2e/scenarios/Any/delete", {}),
          ("GET", "/api/e2e/scenarios/Any/export", None))


class TheCatalog(unittest.TestCase):
    def test_the_three_actions_need_their_own_permission_and_saving_does_not(self):
        for method, pattern in (("POST", "/api/e2e/scenarios/{name}/copy"), ("POST", "/api/e2e/scenarios/{name}/delete"),
                                ("GET", "/api/e2e/scenarios/{name}/export")):
            self.assertEqual(rule_for(method, pattern), "asb.manage", pattern)
        for method, pattern in (("POST", "/api/e2e/scenarios"), ("PUT", "/api/e2e/scenarios/{name}"),
                                ("POST", "/api/e2e/scenarios/import")):
            self.assertEqual(rule_for(method, pattern), "asb.scenario", pattern)
        self.assertEqual(rule_for("GET", "/api/e2e/scenarios/{name}"), "asb.view")

    def test_ready_made_roles_are_as_before(self):
        self.assertIn("asb.manage", BUILTIN_ROLES["test_engineer"]["permissions"])
        self.assertIn("asb.manage", BUILTIN_ROLES["project_admin"]["permissions"])
        for role in ("executor", "viewer"):
            self.assertNotIn("asb.manage", BUILTIN_ROLES[role]["permissions"])
        self.assertEqual(ADDED[CATALOG]["asb.manage"], ("asb.scenario",))


class OlderAccessTokens(unittest.TestCase):
    def test_only_a_token_that_could_change_scenarios_is_offered_the_three(self):
        from qeip.access_tokens import AccessTokens
        import time
        allowed = BUILTIN_ROLES["test_engineer"]["permissions"]
        row = lambda perms, catalog: {"permissions": perms, "catalog": catalog, "expires_at": time.time() + 60}
        self.assertEqual(AccessTokens.could_add(row(["asb.view", "asb.scenario"], 2), allowed), ["asb.manage"])
        self.assertEqual(AccessTokens.could_add(row(["exec.view", "exec.run", "exec.logs"], 2), allowed), [])
        self.assertEqual(AccessTokens.could_add(row(["asb.view", "asb.scenario"], CATALOG), allowed), [])
        self.assertEqual(AccessTokens.could_add(row(["asb.view", "asb.scenario"], 2), ["asb.view", "asb.scenario"]), [],
                         "an owner who does not hold it cannot add it")


class TheRoutes(Server):
    def setUp(self):
        super().setUp()
        # "old": saved before the permission existed; "builder": saved since, given no asb.manage; "reader": views only
        self.p.store.doc_put("roles", {
            "old": {"name": "Old author", "description": "", "permissions": ["asb.view", "asb.scenario"], "catalog": 2},
            "builder": {"name": "Builder", "description": "", "permissions": ["asb.view", "asb.scenario", "asb.run"],
                        "catalog": CATALOG},
            "reader": {"name": "Reader", "description": "", "permissions": ["asb.view"], "catalog": 2}})
        for name, role in (("otto", "old"), ("bea", "builder"), ("rex", "reader"), ("tess", "test_engineer"),
                           ("eve", "executor")):
            self.add_user(name, role)
        self.who = {n: self.chosen_password(n) for n in ("otto", "bea", "rex", "tess", "eve")}

    def refused(self, name):
        return [self.call(path, method, body, cookie=self.who[name])[0] for method, path, body in ROUTES]

    def test_a_role_without_the_permission_is_refused_all_three_and_still_saves(self):
        self.assertNotIn("asb.manage", self.p.roles.permissions("builder"))
        self.assertEqual(self.refused("bea"), [403, 403, 403])
        self.assertEqual(self.refused("rex"), [403, 403, 403])
        self.assertEqual(self.refused("eve"), [403, 403, 403])
        # the same person may still save a scenario: the answer is the builder's, not a refusal of the permission
        status, _, _ = self.call("/api/e2e/scenarios", "POST", {}, cookie=self.who["bea"])
        self.assertNotIn(status, (401, 403))

    def test_a_role_saved_before_the_permission_and_the_test_engineer_keep_the_three(self):
        self.assertIn("asb.manage", self.p.roles.permissions("old"))
        self.assertNotIn("asb.manage", self.p.roles.permissions("reader"), "it comes only with building scenarios")
        for name in ("otto", "tess"):
            self.assertNotIn(403, self.refused(name), name)
            self.assertNotIn(401, self.refused(name), name)

    def test_an_administrator_takes_the_three_away_from_a_role_and_it_stays_so(self):
        status, _, _ = self.call("/api/roles/old", "PUT", {"name": "Old author", "description": "",
                                                           "permissions": ["asb.view", "asb.scenario"]}, cookie=self.admin)
        self.assertEqual(status, 200)
        self.assertNotIn("asb.manage", self.p.roles.permissions("old"))
        self.assertEqual(self.refused("otto"), [403, 403, 403])


if __name__ == "__main__":
    unittest.main()
