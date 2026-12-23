"""
NEW-217: on the Application map a person selects two screens and says they are not one type, or one type (one
screen: a type of its own). It is saved to the crawl settings' corrections (the same store and checks as the Crawl
settings screen, the same right: disc.config, within the person's project), and the crawl's page types are worked out
again at once from its stored scans - kept in the portal's own data, never written into the crawl folder - so the map,
its page list, KPIs and a build show them.

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_map_type_fixes.py -v
"""

import hashlib
import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
from qeip import auth as auth_mod
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server

REAL_SRC = Path(__file__).resolve().parents[2] / "src"
URL = "https://demo.example.com"
KINDS = ["button|button|form", "textbox|input|form"]      # one component library: every form has these kinds
# (folder, URL path, its structure): forms alike in control kinds, unlike in their controls' names
PAGES = [("login", "/login", ["l1", "l2"]), ("transfer", "/transfer", ["t1", "t2"]),
         ("calculator", "/calculator", ["c1", "c2"]), ("acc-a", "/accounts/1001", ["a1", "a2"]),
         ("acc-b", "/accounts/2002", ["a1", "a2"])]


def make_crawl(paths):
    """A crawl whose forms the control kinds alone put in one type, with a test run's snapshot of the transfer page."""
    root = paths.crawl_out / "demo"
    site = []
    for folder, path, structure in PAGES:
        helpers.write(root / folder / "crawl_report.json", {
            "page": folder, "label": f"demo_{folder}", "entry_url": URL + path, "finished": True, "states": 1,
            "page_type": "demo_login", "page_signature": KINDS, "page_structure": structure, "light": False})
        site.append({"url": URL + path, "template": "/accounts/*" if folder.startswith("acc") else path,
                     "name": folder, "folder": folder, "status": "crawled", "page_type": "demo_login"})
    helpers.write(root / "captured-t1-2" / "crawl_report.json", {
        "page": "captured-t1-2", "label": "captured-t1-2", "entry_url": URL + "/transfer", "finished": True,
        "page_type": "demo_login", "page_signature": KINDS, "page_structure": ["t1", "t2"],
        "captured": {"test": "t1", "step": 2}})
    helpers.write(root / "site.json", site)
    helpers.write(root / "run_summary.json", {"pages": len(PAGES)})
    helpers.write(root / "page_types.json", {"demo_login": {"name": "Entry Form", "code_name": "Login",
                                                            "model_name": "Entry Form"}})
    return root


def snapshot(folder):
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
            for p in sorted(Path(folder).rglob("*")) if p.is_file()}


class MapTypeFixTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        # the crawl pipeline the types are worked out with, in a process of its own: the real one, read only (as
        # test_page_scans.make_repo(real_src=True)); the copy's stubs are not it
        self.paths.src = REAL_SRC
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        helpers.write(self.paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        self.crawl = make_crawl(self.paths)
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.p = Platform(self.paths, start_threads=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, cookie=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Requested-With": "test", **({"Content-Type": "application/json"} if data else {}),
                   **({"Cookie": cookie} if cookie else {})}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def sign_in(self, name, password):
        req = urllib.request.Request(self.base + "/api/login", data=json.dumps({"name": name, "password": password})
                                     .encode(), method="POST", headers={"Content-Type": "application/json",
                                                                        "X-Requested-With": "test"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.headers.get("Set-Cookie").split(";")[0]

    def people(self):
        """ann: the platform administrator; vic: a viewer of the Default project (demo's); bob: Team B's (shop)."""
        self.assertEqual(self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})[0], 200)
        ann = self.sign_in("ann", "a long secret 1")
        self.assertEqual(self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=ann)[0], 200)
        self.assertEqual(self.call("/api/projects/team-b", "PUT", {"apps": ["shop"]}, cookie=ann)[0], 200)
        for name, project, role in (("vic", "default", "viewer"), ("bob", "team-b", "project_admin")):
            status, body = self.call("/api/users", "POST", {"name": name, "password": "first pass 1",
                                                            "project": project, "role": role}, cookie=ann)
            self.assertEqual(status, 200, body)
        return ann, self.sign_in("vic", "first pass 1"), self.sign_in("bob", "first pass 1")

    def in_project(self, pid="default"):
        """What a request of the project sees (auth.PROJECT): the corrected types are kept by project."""
        token = auth_mod.PROJECT.set(pid)
        self.addCleanup(auth_mod.PROJECT.reset, token)

    def corrections(self):
        return (self.p.apps.raw_config("demo").get("site") or {}).get("page_types") or {}

    def types_on_the_map(self, cookie):
        status, body = self.call("/api/appmap/demo?limit=50", cookie=cookie)
        self.assertEqual(status, 200, body)
        return {r["folder"]: (r["page_type"], r["type_name"], r["type_corrected"]) for r in body["pages"]}, body

    def test_two_screens_said_not_one_type_retype_the_crawl_without_writing_into_it(self):
        ann, _, _ = self.people()
        before = snapshot(self.crawl)
        self.assertEqual(self.types_on_the_map(ann)[0]["transfer"], ("demo_login", "Entry Form", False))
        status, body = self.call("/api/appmap/demo/types", "POST",
                                 {"pages": ["login", "transfer"], "say": "apart"}, cookie=ann)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["saved"], [f"{URL}/login {URL}/transfer"])
        self.assertEqual(body["retyped"], {"done": True, "types_before": 1, "types_after": 4, "moved": 5}, body)
        self.assertEqual(self.corrections()["not_one_type"], [f"{URL}/login {URL}/transfer"],
                         "saved where the Crawl settings screen keeps them: the next crawl learns from them")
        self.assertEqual(snapshot(self.crawl), before, "not one file of the crawl folder written")
        shown, page = self.types_on_the_map(ann)
        self.assertEqual(shown["transfer"], ("demo_transfer", "Transfer", True))
        self.assertEqual(shown["calculator"], ("demo_calculator", "Calculator", True),
                         "an unlike form nobody corrected is split too: the correction chose the finer look")
        self.assertEqual(shown["captured-t1-2"][0], "demo_transfer", "a snapshot takes its crawled page's type")
        self.assertEqual(shown["login"], ("demo_login", "Login", False),
                         "a type that lost most of its pages drops the name the model gave it for them")
        self.assertEqual(len(page["page_types"]), 4, "the map's count of page types (its KPI)")
        detail = self.call("/api/appmap/demo/page/transfer", cookie=ann)[1]
        self.assertEqual((detail["page_type"], detail["type_name"]), ("demo_transfer", "Transfer"))
        self.in_project()
        kinds = {row["type"] for row in self.p.insights.kpis("demo")["rows"]["page_types"]}
        self.assertTrue({"demo_transfer", "demo_calculator", "demo_login"} <= kinds, "the KPIs' coverage by page type")
        graph = self.p.e2e.crawl.graph("demo", wait=True)        # the Scenario Builder's crawl checks
        self.assertEqual((graph["names"].get("demo_transfer"), graph["names"].get("demo_login")),
                         ("Transfer", "Login"), "the crawl graph names the corrected types")
        audit = self.p.store.rows("audit", {"action": "config_saved"})
        self.assertTrue(any(r["actor"] == "ann" and r["target"] == "crawl_config:demo" for r in audit))
        # said again the other way: the earlier line is replaced, not kept beside it
        status, body = self.call("/api/appmap/demo/types", "POST",
                                 {"pages": ["transfer", "login"], "say": "together"}, cookie=ann)
        self.assertEqual(status, 200, body)
        self.assertEqual((self.corrections().get("not_one_type"), self.corrections()["one_type"]),
                         ([], [f"{URL}/transfer {URL}/login"]))
        self.assertEqual(self.types_on_the_map(ann)[0]["transfer"][0], "demo_login", "one type again")
        self.assertEqual(snapshot(self.crawl), before)

    def test_a_journey_s_page_is_named_by_its_address_pattern(self):
        """NEW-232: a page a journey's steps reach is listed at the URL the journey starts from, with an address
        pattern of its own (reach:<name>): a correction names it by that pattern - never by its start URL, which
        is another page's - and the types are worked out again with it."""
        ann, _, _ = self.people()
        helpers.write(self.crawl / "checkout" / "crawl_report.json", {
            "page": "checkout", "label": "demo_checkout", "entry_url": URL + "/login", "finished": True, "states": 1,
            "page_type": "demo_login", "page_signature": KINDS, "page_structure": ["k1", "k2"], "light": False,
            "journey": {"name": "pay", "checkpoint": "checkout", "steps": 2}})
        site = json.loads((self.crawl / "site.json").read_text(encoding="utf-8"))
        site.append({"url": URL + "/login", "template": "reach:checkout", "name": "checkout", "folder": "checkout",
                     "status": "crawled", "page_type": "demo_login"})
        helpers.write(self.crawl / "site.json", site)
        before = snapshot(self.crawl)
        status, body = self.call("/api/appmap/demo/types", "POST",
                                 {"pages": ["checkout", "transfer"], "say": "apart"}, cookie=ann)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["saved"], [f"reach:checkout {URL}/transfer"])
        self.assertEqual(body["retyped"]["moved"], 1, body)
        shown = self.types_on_the_map(ann)[0]
        self.assertNotEqual(shown["checkout"][0], "demo_login", "the journey's page left the type it was split from")
        self.assertEqual((shown["login"][0], shown["transfer"][0]), ("demo_login", "demo_login"),
                         "the page at its start URL is not the one corrected")
        self.assertEqual(snapshot(self.crawl), before, "not one file of the crawl folder written")

    def test_its_own_type_on_one_screen(self):
        ann, _, _ = self.people()
        status, body = self.call("/api/appmap/demo/types", "POST", {"pages": ["calculator"], "say": "own"},
                                 cookie=ann)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["saved"], [f"{URL}/calculator {URL}/login"], "kept apart from its type's first page")
        self.assertEqual(self.types_on_the_map(ann)[0]["calculator"][0], "demo_calculator")

    def test_a_bad_pair_is_refused_and_nothing_is_saved(self):
        ann, _, _ = self.people()
        for body, why in (({"pages": ["login"], "say": "apart"}, "two different screens"),
                          ({"pages": ["login", "login"], "say": "apart"}, "two different screens"),
                          ({"pages": ["acc-a", "acc-b"], "say": "apart"}, "one address pattern"),
                          ({"pages": ["login", "captured-t1-2"], "say": "apart"}, "snapshot"),
                          ({"pages": ["login", "nowhere"], "say": "apart"}, "not a crawled page"),
                          ({"pages": ["login", "transfer"], "say": "maybe"}, "apart, together or own")):
            status, answer = self.call("/api/appmap/demo/types", "POST", body, cookie=ann)
            self.assertEqual(status, 400, (body, answer))
            self.assertIn(why, json.dumps(answer), body)
        self.assertEqual(self.corrections(), {}, "nothing saved")
        self.assertFalse(self.p.app_data.type_fixes.file(self.crawl).exists(), "nothing worked out")

    def test_the_rights_and_the_project_of_the_crawl_settings(self):
        """Misuse, one per way in: a viewer (no disc.config), another project's member, a crawl of another
        application named as the source, and the Crawl settings screen's own save (its right, and it retypes too)."""
        ann, vic, bob = self.people()
        body = {"pages": ["login", "transfer"], "say": "apart"}
        self.assertEqual(self.call("/api/appmap/demo/types", "POST", body, cookie=vic)[0], 403, "a viewer")
        self.assertEqual(self.call("/api/appmap/demo/types", "POST", body, cookie=bob)[0], 403,
                         "another project's application")
        helpers.write(self.paths.crawl_out / "shop" / "site.json", [])
        status, _ = self.call("/api/appmap/demo/types", "POST", dict(body, source="agent/output/crawl/shop"),
                              cookie=ann)
        self.assertEqual(status, 404, "a crawl of another application is not this application's")
        self.assertEqual(self.corrections(), {})
        self.assertEqual(self.call("/api/apps/demo/config", "PUT", {"changes": {
            "site.page_types.not_one_type": [f"{URL}/login {URL}/transfer"]}}, cookie=vic)[0], 403)
        status, answer = self.call("/api/apps/demo/config", "PUT", {"changes": {
            "site.page_types.not_one_type": [f"{URL}/login {URL}/transfer"]}}, cookie=ann)
        self.assertEqual(status, 200, answer)
        self.assertIn("retyped", answer, "a correction entered on the Crawl settings screen retypes the crawl too")
        fixes = self.p.app_data.type_fixes
        self.in_project()
        for _ in range(240):
            if fixes.kept(self.crawl):
                break
            threading.Event().wait(0.5)
        self.assertEqual(self.types_on_the_map(ann)[0]["transfer"][0], "demo_transfer")
        self.assertIn("by_project", fixes.file(self.crawl).parts, "kept in the project's own data")

    def test_a_build_reads_the_corrected_types(self):
        ann, _, _ = self.people()
        self.in_project()
        self.assertEqual(self.p.commands.type_fixes.env(self.crawl), {}, "no correction: nothing for a build")
        self.assertEqual(self.call("/api/appmap/demo/types", "POST", {"pages": ["login", "transfer"], "say": "apart"},
                                   cookie=ann)[0], 200)
        env = self.p.commands.type_fixes.env(self.crawl)
        file = Path(env["QE_CORRECTED_TYPES"])
        kept = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual(kept["types"]["transfer"], "demo_transfer")
        self.assertNotIn(self.crawl, file.parents, "the portal's own data, not the crawl")
        self.assertIn("by_project", file.parts, "kept by project")
        auth_mod.PROJECT.set("team-b")
        self.assertEqual(self.p.commands.type_fixes.env(self.crawl), {}, "another project has none of them")
        auth_mod.PROJECT.set("default")
        title, argv, build_env, params = self.p.commands.build(
            {"app": "demo", "tests": "all", "framework_kind": "robot", "scans_dir": str(self.crawl)})[0]
        self.assertEqual(build_env.get("QE_CORRECTED_TYPES"), str(file), "the build job is given the file")

    def test_the_corrections_outlive_a_change_of_the_crawl(self):
        """NEW-234: a page crawled since, the crawl's folders named again, a page crawled differently: the kept
        types are worked out again from the corrections kept with them (their URL templates) and kept in the
        portal's own data - never in the crawl folder; another project still has none of them (misuse)."""
        ann, _, bob = self.people()
        self.assertEqual(self.call("/api/appmap/demo/types", "POST", {"pages": ["login", "transfer"], "say": "apart"},
                                   cookie=ann)[0], 200)
        self.assertEqual(self.call("/api/appmap/demo?limit=50", cookie=bob)[0], 403, "another project's map")
        self.in_project()
        fixes = self.p.app_data.type_fixes
        file = fixes.file(self.crawl)

        def changed(change):
            """The crawl changed as `change` does; the map read until the types are worked out again."""
            change()
            before = snapshot(self.crawl)
            self.assertTrue(fixes.env(self.crawl), "a build is given the file meanwhile: it works them out itself")
            for _ in range(240):
                kept = fixes.kept(self.crawl)
                if kept:
                    break
                threading.Event().wait(0.25)
            self.assertEqual(snapshot(self.crawl), before, "not one file of the crawl folder written")
            self.assertEqual(json.loads(file.read_text(encoding="utf-8"))["stamp"],
                             fixes._pipeline().crawl_stamp(self.crawl), "kept in their place for the crawl as it is")
            self.assertNotIn(self.crawl, file.parents)
            return self.types_on_the_map(ann)[0]

        def new_page():
            helpers.write(self.crawl / "savings" / "crawl_report.json", {
                "page": "savings", "label": "demo_savings", "entry_url": URL + "/savings", "finished": True,
                "states": 1, "page_type": "demo_login", "page_signature": KINDS, "page_structure": ["c1", "c2"],
                "light": False})
            site = json.loads((self.crawl / "site.json").read_text(encoding="utf-8"))
            site.append({"url": URL + "/savings", "template": "/savings", "name": "savings", "folder": "savings",
                         "status": "crawled", "page_type": "demo_login"})
            helpers.write(self.crawl / "site.json", site)

        shown = changed(new_page)
        self.assertEqual(shown["transfer"][0], "demo_transfer")
        self.assertEqual(shown["savings"][0], "demo_calculator", "the new page typed by the same rules")

        def renamed():
            (self.crawl / "transfer").rename(self.crawl / "money-transfer")
            site = json.loads((self.crawl / "site.json").read_text(encoding="utf-8"))
            next(e for e in site if e["folder"] == "transfer").update(folder="money-transfer", name="money-transfer")
            helpers.write(self.crawl / "site.json", site)

        shown = changed(renamed)
        self.assertNotIn(shown["money-transfer"][0], ("demo_login", None), "the renamed page keeps its own type")

        def crawled_again():
            report = self.crawl / "money-transfer" / "crawl_report.json"
            known = json.loads(report.read_text(encoding="utf-8"))
            helpers.write(report, {**known, "page_structure": ["t1", "t2", "t3"]})

        shown = changed(crawled_again)
        self.assertNotIn(shown["money-transfer"][0], ("demo_login", None), "crawled again: still told apart")
        kept = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual(kept["rule_set"]["apart"], [["/login", "/transfer"]], "kept by URL template")
        auth_mod.PROJECT.set("team-b")
        self.assertEqual((fixes.kept(self.crawl), fixes.env(self.crawl)), (None, {}), "another project: none")
        self.assertEqual(self.p.app_data.corrected_types(self.p.app_data.source("demo")), {},
                         "another project's request reads none of them")
        auth_mod.PROJECT.set("default")


    def test_every_reader_of_a_page_type_shows_the_corrected_type(self):
        """NEW-223: the step words' pages, a page's earlier versions (with and without history.json) and a page scan's
        compare with the crawl read a page's type through the one reader (AppData.corrected_types), as the map does."""
        from qeip.commands import load_pipeline_module
        ann, _, _ = self.people()
        self.in_project()
        cr = load_pipeline_module(REAL_SRC / "crawler.py")
        control = {"key": "send", "element": {"tag": "button", "role": "button", "accessibleName": "Send",
                                              "selectors": [{"selector": "#send", "kind": "id", "unique": True}]}}
        helpers.write(self.crawl / "transfer" / "states.json", [{"n": 1, "state_id": "s1", "scan": "scans/1.scan.json"}])
        helpers.write(self.crawl / "transfer" / "scans" / "1.scan.json",
                      {"meta": {"url": URL + "/transfer"}, "elements": [control]})
        history = self.crawl.parent / "demo.history" / "transfer"
        helpers.write(history / "20261009-214210-01" / "crawl_report.json", {"states": 1, "page_type": "demo_login"})
        helpers.write(history / "20261010-101010-01" / "history.json",
                      {"archived_at": "2026-10-10T10:10:10", "reason": "crawled again", "page_type": "demo_login"})
        def words():                         # made in the background, as a request asks for them
            for _ in range(300):
                got = self.p.step_words.words("demo")
                if got["status"] == "ready":
                    return {p["name"]: p["type"] for p in got["pages"]}
                threading.Event().wait(0.1)
            self.fail("the step words were never made")

        def graph():                         # the crawl graph, made in the background too
            for _ in range(300):
                got = self.p.e2e.crawl.graph("demo")
                if got is not None:
                    return got
                threading.Event().wait(0.1)
            self.fail("the crawl graph was never made")

        versions = lambda: [(v["page_type"], v["type_name"]) for v in self.p.page_scans.history("demo", "transfer")["versions"]]
        self.assertEqual(words()["transfer"], "demo_login")
        self.assertEqual(versions(), [("demo_login", "Entry Form")] * 2)

        self.assertEqual(self.call("/api/appmap/demo/types", "POST", {"pages": ["login", "transfer"], "say": "apart"},
                                   cookie=ann)[0], 200)
        self.assertEqual(words()["transfer"], "demo_transfer", "the step words' pages, listed again on a correction")
        self.assertEqual(graph()["names"].get("demo_transfer"), "Transfer",
                         "a crawl graph made in the background reads the request's project's corrections")
        self.assertEqual(versions(), [("demo_transfer", "Transfer")] * 2, "the page's earlier versions")
        self.assertTrue(all(v["type_corrected"] for v in self.p.page_scans.history("demo", "transfer")["versions"]))
        item = self.p.page_scans.new_item("demo", "default", URL + "/transfer")
        staging = self.p.page_scans.staging(item["id"])
        cr.write_scan_page(staging / "page", {"meta": {"url": URL + "/transfer", "title": "Demo"}, "elements": [control]},
                           URL + "/transfer", "page", "demo_page", screenshot=b"png", config={"app": "demo", "start_url": URL})
        self.p.page_scans.finish_scan_job({"id": "j1", "status": "DONE", "params": {"staging": str(staging)}})
        match = self.p.page_scans.get(item["id"])["match"]
        self.assertEqual((match["kind"], match["folder"], match["page_type"]), ("known", "transfer", "demo_transfer"),
                         "a page scan's compare with the crawl")
        src = self.p.app_data.source("demo")
        auth_mod.PROJECT.set("team-b")       # misuse: another project's request reads none of them
        self.assertEqual(self.p.app_data.corrected_types(src), {})
        self.assertEqual(self.p.app_data.corrected_type(src, "transfer", "demo_login"), "demo_login")
        auth_mod.PROJECT.set("default")


class RetypeWhileRunningTests(unittest.TestCase):
    def test_a_correction_said_while_the_types_are_worked_out_is_worked_out_after(self):
        """The Crawl settings screen's save starts the work in the background; a correction said on the map while it
        runs must get an answer from a run that read it, not the earlier run's."""
        from types import SimpleNamespace
        from qeip.page_type_fixes import PageTypeFixes
        with helpers.temp_repo() as paths:
            fixes = PageTypeFixes(paths, SimpleNamespace())
            first_runs, release, runs = threading.Event(), threading.Event(), []

            def slow(app, folder, file):
                runs.append(len(runs) + 1)
                if len(runs) == 1:
                    first_runs.set()
                    release.wait(30)
                return {"run": len(runs)}

            fixes._retype = slow
            self.assertEqual(fixes.retype("demo", paths.crawl_out / "demo", wait_s=0), {"done": False})
            self.assertTrue(first_runs.wait(30))
            answer = {}
            later = threading.Thread(target=lambda: answer.update(fixes.retype("demo", paths.crawl_out / "demo")))
            later.start()
            threading.Event().wait(0.3)
            release.set()
            later.join(30)
            self.assertEqual((answer, runs), ({"done": True, "run": 2}, [1, 2]),
                             "the later correction's answer comes from a second run")


if __name__ == "__main__":
    unittest.main()
