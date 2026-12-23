"""
Personas (projects.py): a project's administrators make personas (each naming applications of the project) and
give each member at most one; ordinary members cannot. Over the real server.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.intelligence.tests.test_personas -v
"""

import unittest

import test_projects


_Base = test_projects.ProjectTests
del test_projects


class PersonaTests(unittest.TestCase):
    setUp, tearDown, call, sign_in, team_b, admin_and_bob = (
        _Base.setUp, _Base.tearDown, _Base.call, _Base.sign_in, _Base.team_b,
        _Base.admin_and_bob)

    def make(self, cookie, name="Store user", apps=("shop",)):
        return self.call("/api/projects/team-b/personas", "POST", {"name": name, "apps": list(apps)}, cookie=cookie)

    def test_an_administrator_makes_a_persona_and_gives_it_to_one_member(self):
        admin, _ = self.admin_and_bob()
        status, body, _ = self.make(admin)
        self.assertEqual(status, 200, body)
        pid = body["created"]
        self.assertEqual(body["personas"][pid], {"name": "Store user", "apps": ["shop"]})
        status, body, _ = self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": pid}, cookie=admin)
        self.assertEqual((status, body["member_personas"]), (200, {"bob": pid}))
        self.assertEqual(self.p.projects.persona_of("team-b", "bob"), {"id": pid, "name": "Store user", "apps": ["shop"]})
        self.assertEqual(self.p.projects.persona_of("team-b", "ann"), None, "no persona: sees everything, as before")
        self.assertEqual(self.p.projects.persona_of("default", "bob"), None, "personas are per project")

        second = self.make(admin, "Back office")[1]["created"]
        self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": second}, cookie=admin)
        self.assertEqual(self.p.projects.persona_of("team-b", "bob")["id"], second, "one persona: the new one replaces it")
        self.assertEqual(self.p.store.rows("audit", {"action": "member_persona_set"})[-1]["target"], "team-b/bob")

    def test_what_is_refused(self):
        admin, bob = self.admin_and_bob()
        self.assertEqual(self.make(bob)[0], 403, "a test engineer does not manage personas")
        self.assertEqual(self.make(admin, apps=("demo",))[1]["detail"], {"apps": "choose from the project's applications"})
        self.assertEqual(set(self.make(admin, name="x", apps=())[1]["detail"]), {"name", "apps"})
        pid = self.make(admin)[1]["created"]
        self.assertEqual(self.make(admin, name="store USER")[1]["detail"]["name"],
                         "a persona with that name exists in this project")
        self.assertEqual(self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": pid}, cookie=bob)[0], 403)
        self.assertIn("persona", self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": "nope"},
                                           cookie=admin)[1]["detail"])
        self.assertIn("name", self.call("/api/projects/team-b/members/ann/persona", "PUT", {"persona": pid},
                                        cookie=admin)[1]["detail"], "only a member holds a persona")

        self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": pid}, cookie=admin)
        status, body, _ = self.call(f"/api/projects/team-b/personas/{pid}/delete", "POST", {}, cookie=admin)
        self.assertEqual(status, 400)
        self.assertIn("bob", body["detail"]["persona"], "held: give the member another persona first")
        self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": None}, cookie=admin)
        self.assertEqual(self.call(f"/api/projects/team-b/personas/{pid}/delete", "POST", {}, cookie=admin)[0], 200)

    def test_a_project_owner_manages_personas_and_a_removed_member_loses_theirs(self):
        admin, bob = self.admin_and_bob()
        self.call("/api/projects/team-b/members/bob", "PUT", {"role": "project_admin"}, cookie=admin)
        status, body, _ = self.make(bob)
        self.assertEqual(status, 200, "a project owner manages their own project's personas")
        pid = body["created"]
        self.assertEqual(self.call(f"/api/projects/team-b/personas/{pid}", "PUT", {"name": "Shop floor"},
                                   cookie=bob)[1]["personas"][pid]["name"], "Shop floor")
        self.call("/api/projects/team-b/members/bob/persona", "PUT", {"persona": pid}, cookie=admin)
        self.call("/api/projects/team-b/members/bob/remove", "POST", {}, cookie=admin)
        self.assertEqual(self.p.projects.get("team-b")["member_personas"], {})


del _Base    # else the runner finds ProjectTests here and runs its tests too


if __name__ == "__main__":
    unittest.main()
