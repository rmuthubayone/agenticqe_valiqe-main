"""
FEA-10: the global search over the real server: one query finds applications, pages, test cases, jobs and settings
by name across the projects the person may open, grouped; a person never gets another project's items, nor what
their role there does not show.

Run (agent/intelligence/tests):
    python -m unittest test_global_search -v
"""

import unittest
from unittest import mock

import helpers
import test_auth
from qeip.auth import PROJECT


class GlobalSearchTests(test_auth.PortalCase):
    def setup_people(self):
        admin = self.first_admin()
        self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        self.viewer = self.add_user(admin, "vic", "viewer")
        self.engineer = self.add_user(admin, "ed", "test_engineer")
        self.other = self.add_user(admin, "tess", "test_engineer", project="team-b")
        self.admin = admin
        mark = PROJECT.set("default")
        try:
            self.p.store.create_job("run", title="Alpha nightly run", command=["x"])
        finally:
            PROJECT.reset(mark)
        mark = PROJECT.set("team-b")
        try:
            self.p.store.create_job("run", title="Zebra nightly run", command=["x"])
        finally:
            PROJECT.reset(mark)

    def search(self, q, cookie, project=None):
        status, body, _ = self.call(f"/api/search?q={q}", cookie=cookie, project=project)
        self.assertEqual(status, 200, body)
        return {g["group"]: [i["label"] for i in g["items"]] for g in body["groups"]}

    def test_results_are_grouped_and_stay_in_the_projects_the_person_may_open(self):
        self.setup_people()
        self.assertEqual(self.search("nightly", self.engineer), {"Jobs": ["Alpha nightly run"]}, "Default's only")
        self.assertEqual(self.search("nightly", self.other, "team-b"), {"Jobs": ["Zebra nightly run"]}, "Team B's only")
        both = self.search("nightly", self.admin)
        self.assertEqual(sorted(both["Jobs"]), ["Alpha nightly run", "Zebra nightly run"], "a platform administrator opens both")
        self.assertEqual(self.search("zebra", self.engineer), {}, "nothing of another project, whatever the query")
        self.assertEqual(self.search("alpha", self.other, "team-b"), {})

    def test_a_role_shows_only_what_it_lets_the_person_see(self):
        self.setup_people()
        helpers.write(self.paths.agent / "input" / "test_cases" / "shopping-cart" / "test_case.json", {"objective": "x", "steps": []})
        self.assertIn("Test cases", self.search("shopping", self.viewer), "a viewer reads test cases")
        settings = self.search("timeout", self.engineer)
        self.assertNotIn("Settings", settings, "a test engineer is no project administrator")
        self.assertNotIn("Settings", self.search("timeout", self.viewer))
        admin_found = self.search("timeout", self.admin)
        self.assertIn("Settings", admin_found, "a project administrator finds the project's settings")

    def test_a_result_link_carries_an_id_with_slash_question_mark_hash_percent_and_space(self):
        self.setup_people()
        name = "Pay/Refund? #50% off"
        with (mock.patch.object(self.p.app_data, "tests_by_app", return_value={"": [name]}),
              mock.patch.object(self.p.e2e, "keyword_steps", return_value=[{"name": name}])):
            status, body, _ = self.call("/api/search?q=Refund", cookie=self.admin)
        self.assertEqual(status, 200, body)
        links = {g["group"]: [i["href"] for i in g["items"] if i["label"] == name] for g in body["groups"]}
        self.assertEqual(helpers.parse_hash(links["Test cases"][0]), ["build", "cases", name])
        self.assertEqual(helpers.parse_hash(links["Scenarios"][0]), ["asb", "scenario", name])

    def test_a_short_query_and_no_session(self):
        self.setup_people()
        status, body, _ = self.call("/api/search?q=a", cookie=self.engineer)
        self.assertEqual((status, body["groups"]), (200, []))
        self.assertEqual(self.call("/api/search?q=nightly")[0], 401, "no session")

    def test_a_person_of_no_project_gets_nothing(self):
        self.setup_people()
        status, body, _ = self.call("/api/search?q=nightly", cookie=self.other, project="default")
        self.assertIn(status, (200, 403))
        if status == 200:
            self.assertEqual({i["label"] for g in body["groups"] for i in g["items"]}, {"Zebra nightly run"},
                             "asking for a project they are not in changes nothing they may see")


if __name__ == "__main__":
    unittest.main()
