"""
NEW-326: a Test engineer chooses a sign-in identity on the crawl form, over the real server with sign-in on.

The form takes the identities' names from the project's application list (/api/context, names only, every member of
the project); the full identity route keeps the sign-in secrets permission; a crawl (and a sign-in) names an identity
of its own application, and the application is the request's project's. Misuse per way in: a Viewer, a person of
another project, an identity name of another project's application sent in the crawl request, and the answer read
field by field for anything secret.

Run (agent/intelligence/tests):
    python -m unittest test_crawl_identities
"""

import json
import unittest

import helpers
from test_auth import PortalCase

SECRET_BITS = ("a@b.c", "${secret:", "secrets.json", "hunter22", "password", "login_url", "session")


class CrawlIdentityTests(PortalCase):
    def setUp(self):
        super().setUp()
        # a second project with its own application and identity
        helpers.write(self.paths.crawl_configs / "shop.json", {
            "app": "shop", "start_url": "https://shop.example.com/",
            "identities": {"clerk": {"login": [{"type": "fill", "value": "${secret:clerk.pw}"}],
                                     "signed_in": {"text": "Hi"}}}})
        self.admin = self.first_admin()
        status, body, _ = self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.p.projects.update("team-b", apps=["shop"])
        self.eve = self.add_user(self.admin, "eve", "test_engineer")
        self.vic = self.add_user(self.admin, "vic", "viewer")
        self.bob = self.add_user(self.admin, "bob", "test_engineer", project="team-b")

    def test_the_engineer_gets_the_names_of_their_projects_identities_and_nothing_else(self):
        status, ctx, _ = self.call("/api/context", cookie=self.eve)
        self.assertEqual(status, 200, ctx)
        rows = {a["app"]: a for a in ctx["apps"]}
        self.assertNotIn("shop", rows, "another project's application is not listed")
        self.assertEqual(rows["demo"]["identities"], ["buyer", "manual"])
        self.assertTrue(all(isinstance(n, str) for n in rows["demo"]["identities"]), "names only, never an object")
        text = json.dumps(ctx)
        for bit in SECRET_BITS:
            self.assertNotIn(bit, text, f"nothing secret in what the form reads: {bit}")
        # the full identity details keep the sign-in secrets permission
        self.assertEqual(self.call("/api/apps/demo/identities", cookie=self.eve)[0], 403)
        self.assertEqual(self.call("/api/apps/demo/identities", cookie=self.admin)[0], 200)

    def test_a_crawl_with_a_chosen_identity_starts_for_whoever_may_start_a_crawl(self):
        status, body, _ = self.call("/api/crawl", "POST", {"app": "demo", "identity": "buyer"}, cookie=self.eve)
        self.assertEqual(status, 200, body)
        job = self.p.store.get_job(body["jobs"][0])
        self.assertEqual((job["params"]["identity"], job["command"][job["command"].index("--identity") + 1]),
                         ("buyer", "buyer"))

    def test_an_identity_of_another_projects_application_is_refused(self):
        before = len(self.p.store.rows("jobs", {"kind": "crawl"}, limit=50))
        status, body, _ = self.call("/api/crawl", "POST", {"app": "demo", "identity": "clerk"}, cookie=self.eve)
        self.assertEqual(status, 400, body)
        self.assertIn("no identity", json.dumps(body))
        status, body, _ = self.call("/api/sign-in", "POST", {"app": "demo", "identity": "clerk"}, cookie=self.eve)
        self.assertEqual(status, 400, body)
        status, body, _ = self.call("/api/crawl", "POST", {"app": "shop", "identity": "clerk"}, cookie=self.eve)
        self.assertEqual((status, body.get("detail")), (403, {"project": "other"}), body)
        self.assertEqual(len(self.p.store.rows("jobs", {"kind": "crawl"}, limit=50)), before, "no crawl was queued")

    def test_a_viewer_neither_reads_the_identities_nor_crawls_with_one(self):
        self.assertEqual(self.call("/api/apps/demo/identities", cookie=self.vic)[0], 403)
        self.assertEqual(self.call("/api/crawl", "POST", {"app": "demo", "identity": "buyer"}, cookie=self.vic)[0], 403)
        self.assertEqual(self.call("/api/sign-in", "POST", {"app": "demo", "identity": "buyer"}, cookie=self.vic)[0], 403)

    def test_a_person_of_another_project_gets_only_their_own(self):
        rows = {a["app"]: a for a in self.call("/api/context", cookie=self.bob)[1]["apps"]}
        self.assertEqual(list(rows), ["shop"])
        self.assertEqual(rows["shop"]["identities"], ["clerk"])
        self.assertEqual(self.call("/api/context", cookie=self.bob, project="default")[0], 403,
                         "not a member of the other project")
        status, body, _ = self.call("/api/crawl", "POST", {"app": "demo", "identity": "buyer"}, cookie=self.bob)
        self.assertEqual((status, body.get("detail")), (403, {"project": "other"}), body)
        self.assertEqual(self.call("/api/crawl", "POST", {"app": "demo", "identity": "buyer"}, cookie=self.bob,
                                   project="default")[0], 403)
        self.assertEqual(self.call("/api/apps/shop/identities", cookie=self.bob)[0], 403, "an engineer there too")
        status, body, _ = self.call("/api/crawl", "POST", {"app": "shop", "identity": "clerk"}, cookie=self.bob)
        self.assertEqual(status, 200, body)


if __name__ == "__main__":
    unittest.main()
