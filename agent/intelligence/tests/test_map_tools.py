"""
FEA-03, FEA-04, FEA-05: the tests that cover a page, the path between two pages and the comparison of two crawls
(qeip/map_tools.py), and their routes. A fake crawl in a throwaway repository, as test_app_data.py.
"""

import unittest

import helpers
from qeip.map_tools import MapTools
import test_app_data
from test_app_data import make_crawl

_DATA = test_app_data.AppDataTests.data


def pages(paths, root, spec, titles=None):
    """spec: {folder: [pages it links to]}; every page has a site.json entry and a report."""
    import json
    site = []
    for folder in spec:
        site.append({"name": folder, "folder": folder, "url": f"https://demo.example.com/{folder}", "status": "crawled",
                     "states": 1, "page_type": "t"})
        helpers.write(root / folder / "crawl_report.json", {"page": folder, "finished": True, "states": 1, "page_type": "t",
                                                            "entry_url": f"https://demo.example.com/{folder}"})
        helpers.write(root / folder / "states.json", [{"n": 1, "state_id": "s", "title": (titles or {}).get(folder, folder.title())}])
    helpers.write(root / "site.json", site)
    helpers.write(root / "run_summary.json", {"pages": len(spec)})
    helpers.write(root / "page_summary.json", {f: {"links_to": t, "links": len(t), "actions": {"ok": 1}} for f, t in spec.items()})


class MapToolTests(unittest.TestCase):
    data = _DATA

    def tools(self, paths, scenarios=None):
        return MapTools(self.data(paths), scenarios)

    def build(self, paths):
        make_crawl(paths)
        root = paths.crawl_out / "demo"
        # home -> shoes -> cart; home -> help; every page links to help (the footer); cart <-> nothing else
        pages(paths, root, {"home": ["shoes", "help", "about"], "shoes": ["cart", "help", "about"], "cart": ["help", "about"],
                            "help": [], "about": [], "lonely": []})
        helpers.write(paths.generated / "t1" / "run_report.json", {"step_states": [
            {"step": 1, "page": "home", "n": 1, "scan": "x"}, {"step": 2, "page": "cart", "n": 1, "scan": "y"}]})
        helpers.write(paths.generated / "t1" / "test_case.checks.json", {"steps": [
            {"step": 1, "description": "Open home"}, {"step": 2, "description": "Pay"}]})

    def test_tests_covering_a_page_with_their_steps_and_scenarios(self):
        with helpers.temp_repo() as paths:
            self.build(paths)
            t = self.tools(paths, lambda: [{"name": "Pay flow", "calls": [("f", "T1")]}, {"name": "Other", "calls": [("f", "zzz")]}])
            got = t.page_tests("demo", None, "cart")
            self.assertEqual([(r["test"], [s["description"] for s in r["steps"]]) for r in got["tests"]], [("t1", ["Pay"])])
            self.assertEqual(got["tests"][0]["href"], "#/exec/results/t1")
            self.assertEqual([(s["name"], s["via"]) for s in got["scenarios"]], [("Pay flow", ["t1"])])
            self.assertEqual(t.page_tests("demo", None, "help")["tests"], [], "no test acts on it")
            with self.assertRaises(KeyError):
                t.page_tests("demo", None, "../nope")

    def test_kpi_c_a_renamed_page_keeps_its_tests_by_state_id(self):
        with helpers.temp_repo() as paths:
            self.build(paths)
            root = paths.crawl_out / "demo"
            helpers.write(root / "cart" / "states.json", [{"n": 1, "state_id": "cart-1", "title": "Cart"}])
            helpers.write(paths.generated / "t1" / "run_report.json", {"step_states": [
                {"step": 1, "page": "home", "n": 1, "scan": "x", "state_id": "s"},
                {"step": 2, "page": "basket", "n": 1, "scan": "y", "state_id": "cart-1"}]})
            got = self.tools(paths).page_tests("demo", None, "cart")
            self.assertEqual([(r["test"], [s["state"] for s in r["steps"]]) for r in got["tests"]], [("t1", [1])],
                             "the test's route names the old page folder basket")

    def test_path_prefers_links_that_are_not_site_wide_and_falls_back(self):
        with helpers.temp_repo() as paths:
            self.build(paths)
            t = self.tools(paths)
            got = t.path("demo", None, "home", "cart")
            self.assertEqual([h["to"] for h in got["hops"]], ["shoes", "cart"], "through the page, not the footer")
            self.assertTrue(got["found"] and "follow the link" in got["hops"][0]["action"])
            self.assertEqual(t.path("demo", None, "home", "lonely")["found"], False)
            self.assertEqual(t.path("demo", None, "home", "help")["length"], 1, "a footer link is the fallback")
            with self.assertRaises(KeyError):
                t.path("demo", None, "home", "nowhere")

    def test_compare_two_crawls_lists_added_removed_and_changed(self):
        with helpers.temp_repo() as paths:
            old = paths.crawl_out / "demo_old"
            pages(paths, old, {"home": ["a"], "a": [], "gone": []}, {"home": "Home"})
            new = paths.crawl_out / "demo"
            pages(paths, new, {"home": ["a", "fresh"], "a": [], "fresh": []}, {"home": "Welcome"})
            ids = {x["id"].rsplit("/", 1)[-1]: x["id"] for x in self.data(paths).sources("demo")}
            got = self.tools(paths).compare("demo", ids["demo_old"], ids["demo"])
            kinds = {(r["kind"], r["name"]) for r in got["rows"]}
            self.assertEqual(kinds, {("added", "fresh"), ("removed", "gone"), ("changed", "home")})
            changed = next(r for r in got["rows"] if r["kind"] == "changed")
            self.assertEqual({(w["field"], w["before"], w["after"]) for w in changed["what"]}, {("title", "Home", "Welcome"), ("links", 1, 2)})
            self.assertEqual(got["counts"], {"added": 1, "removed": 1, "changed": 1})
            self.assertEqual(got["same"], 1)

    def test_the_routes_need_the_discovery_view_permission(self):
        from qeip.permissions import rule_for
        for path in ("/api/appmap/{app}/page/{folder}/tests", "/api/appmap/{app}/path", "/api/appmap/{app}/compare"):
            self.assertEqual(rule_for("GET", path), "disc.view", path)

    def test_the_routes_answer_over_the_platform(self):
        from qeip.api import Platform
        with helpers.temp_repo() as paths:
            self.build(paths)
            p = Platform(paths, start_threads=False)
            try:
                from qeip.api import register_routes
                from qeip.web import Router
                router = Router()
                register_routes(router, p)
                tools = p.map_tools
                self.assertEqual(tools.path("demo", None, "home", "shoes")["length"], 1)
            finally:
                p.close()



import test_auth  # noqa: E402


class MapToolsAcrossProjects(test_auth.PortalCase):
    """A member of another project gets none of this project's pages through path, compare or tests covering a page."""

    def test_another_projects_member_is_refused_or_finds_nothing(self):
        MapToolTests.build(None, self.paths)
        admin = self.first_admin()
        self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        other = self.add_user(admin, "tess", "test_engineer", project="team-b")
        own = self.add_user(admin, "ed", "test_engineer")
        routes = ("/api/appmap/demo/path?from=home&to=cart", "/api/appmap/demo/compare",
                  "/api/appmap/demo/page/home/tests")
        status, body, _ = self.call(routes[0], cookie=own)
        self.assertEqual(status, 200, body)                                 # the project's own member reaches it
        for route in routes:
            self.assertEqual(self.call(route, cookie=other, project="default")[0], 403, route)   # not a member there
            status, body, _ = self.call(route, cookie=other, project="team-b")
            self.assertIn(status, (400, 403, 404), (route, body))         # their project has no such application
            self.assertNotIn("cart", str(body), route)


if __name__ == "__main__":
    unittest.main()
