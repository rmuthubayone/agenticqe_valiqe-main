"""
Application portfolio (4.1.1) and application map (4.3.2) tests on a fake
crawl output in a throwaway mini repository.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import unittest
from pathlib import Path

import helpers
from qeip.agent_config import AgentConfig
from qeip.app_data import AppData
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.config import Settings
from qeip.store import Store

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def make_crawl(paths):
    root = paths.crawl_out / "demo"
    helpers.write(root / "run_summary.json", {"pages": 3, "pages_finished": 2, "states": 3, "wall_minutes": 4.5})
    helpers.write(root / "site.json", [
        {"name": "home", "folder": "home", "url": "https://demo.example.com/", "status": "crawled",
         "states": 2, "transitions": 5, "page_type": "home"},
        {"name": "cart", "folder": "cart", "url": "https://demo.example.com/cart", "status": "failed",
         "reason": "timeout", "states": 1, "transitions": 0, "page_type": "cart"},
        {"name": "skipped-one", "folder": "x", "url": "https://demo.example.com/x", "status": "skipped"},
        {"name": "home", "folder": "home", "url": "https://demo.example.com/?ref=1", "status": "crawled",
         "states": 2, "transitions": 5, "page_type": "home"}])
    home = root / "home"
    helpers.write(home / "crawl_report.json", {"page": "home", "entry_url": "https://demo.example.com/",
                                                "coverage": {"complete": True}, "page_type": "home"})
    helpers.write(home / "states.json", [
        {"state_id": "aaa", "n": 1, "url": "https://demo.example.com/", "title": "Home", "depth": 0,
         "reached_by": None, "scan": "scans/1.scan.json", "screenshot": "screenshots/1.png"},
        {"state_id": "bbb", "n": 2, "url": "https://demo.example.com/", "title": "Home menu", "depth": 1,
         "reached_by": "t1", "screenshot": "screenshots/2.png"}])
    helpers.write(home / "transitions.json", [
        {"id": "t1", "from_state": "aaa", "to_state": "bbb", "status": "ok",
         "action": {"type": "click", "name": "Menu"}}])
    (home / "screenshots").mkdir(parents=True, exist_ok=True)
    (home / "screenshots" / "1.png").write_bytes(PNG)
    helpers.write(paths.agent / "input" / "test_cases" / "t1" / "test_case.json",
                  {"objective": "Open https://demo.example.com/ and open the menu", "steps": []})
    helpers.write(paths.generated / "t1" / "run_report.json", {
        "crawl_route": ["step 1: home state 1 (entry page)", "step 2: home state 2 (the crawl's transition)"],
        "robot": {"result": "PASS", "mode": "dry", "step_counts": {"PASS": 3, "FAIL": 1}}})
    helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\n")


class AppDataTests(unittest.TestCase):
    def data(self, paths):
        settings = Settings(paths)
        apps = Apps(paths)
        cb = CommandBuilder(paths, AgentConfig(paths), apps, settings)
        return AppData(paths, apps, cb, settings)

    def test_tests_are_linked_by_host_only(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            by_app = self.data(paths).tests_by_app()
            self.assertEqual(by_app["demo"], ["t1"])
            self.assertEqual(sorted(by_app[""]), ["single"], "a test naming no known host is unassigned")

    def test_two_applications_on_one_host_are_told_apart_by_port(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            helpers.write(paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "http://localhost:5173/"})
            helpers.write(paths.crawl_configs / "warehouse.json", {"app": "warehouse", "start_url": "http://localhost:5174/"})
            for name, url in (("portal", "http://localhost:5174/"), ("apply", "http://localhost:5173/apply"),
                              ("any_port", "http://localhost/")):
                helpers.write(paths.agent / "input" / "test_cases" / f"{name}.json",
                              {"objective": "o", "steps": [f"Open the application ||{url}||"]})
            by_app = self.data(paths).tests_by_app()
            self.assertIn("portal", by_app["warehouse"])
            self.assertNotIn("portal", by_app["shop"], "same host, another port: another application")
            self.assertIn("apply", by_app["shop"])
            self.assertIn("any_port", by_app["shop"], "no port named: the host alone decides (the first application)")

    def test_the_record_decides_a_tests_application(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            data = self.data(paths)
            data.assign("single", "demo")                 # a test naming no host, added to demo
            self.assertEqual(sorted(data.tests_by_app()["demo"]), ["single", "t1"])
            self.assertNotIn("", data.tests_by_app())
            self.assertEqual((data.app_of("single"), data.owned("demo"), data.owned("")),
                             ("demo", {"single", "t1"}, None))
            with self.assertRaises(ValueError):
                data.assign("single", "ghost")
            data.assign("single", None)
            self.assertEqual(data.tests_by_app()[""], ["single"])

    def test_pages_list_filters_and_coverage(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            d = self.data(paths).pages("demo")
            self.assertEqual(d["source"]["id"], "agent/output/crawl/demo")
            self.assertEqual(d["total"], 2, "skipped pages are not listed")
            self.assertEqual(d["summary"], {"pages": 1, "full": 1, "scan": 0, "failed": 1, "crawled": 1, "gaps": 0,
                                            "snapshots": 0,
                                            "states": 2, "actions": {"ok": 0, "no_change": 0, "failed": 0},
                                            "pages_with_tests": 1, "has_page_summary": False})
            home = d["pages"][0]
            self.assertEqual((home["name"], home["covered"]), ("home", 2))
            self.assertEqual(home["other_urls"], 1, "a page reached at two URLs is one row")
            self.assertTrue(home["thumb"].endswith("home/screenshots/1.png"))
            self.assertEqual(self.data(paths).pages("demo", status="failed")["total"], 1)
            self.assertEqual(self.data(paths).pages("demo", q="CART")["total"], 1)
            self.assertEqual(self.data(paths).pages("demo", page_type="home")["total"], 1)

    def test_find_pages_for_a_page_picker(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            data = self.data(paths)
            found = data.find_pages("demo", q="CART")
            self.assertEqual((found["total"], [p["folder"] for p in found["pages"]]),
                             (1, [data.pages("demo", q="CART")["pages"][0]["folder"]]))
            self.assertEqual(data.find_pages("demo")["total"], data.pages("demo")["total"])
            self.assertEqual(len(data.find_pages("demo", limit=1)["pages"]), 1)
            self.assertEqual(data.find_pages("ghost"), {"pages": [], "total": 0})

    def test_the_map_tells_actions_links_and_kinds_apart(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            # crawler.py page_summary.json: actions, links found, pages linked to
            helpers.write(root / "page_summary.json", {
                "home": {"actions": {"ok": 1, "failed": 2}, "links": 40, "skipped": 3, "light": False,
                         "complete": False, "links_to": ["cart"]},
                "cart": {"actions": {}, "links": 0, "skipped": 0, "error": "RestoreError: HTTP 404 for x",
                         "links_to": ["home"]}})
            data = self.data(paths)
            d = data.pages("demo")
            home = next(p for p in d["pages"] if p["folder"] == "home")
            self.assertEqual((home["kind"], home["actions_tried"], home["links"], home["linked_from"]), ("full", 3, 40, 1))
            self.assertEqual(d["summary"]["actions"], {"ok": 1, "no_change": 0, "failed": 2})
            self.assertEqual(d["summary"]["gaps"], 1)
            cart = data.pages("demo", status="failed")["pages"][0]
            self.assertEqual(cart["reason_text"], "it timed out", "the crawl's error in plain words")
            self.assertEqual(data.pages("demo", status="gaps")["total"], 1)
            self.assertEqual(data.pages("demo", tested=True)["total"], 1)
            self.assertEqual([p["folder"] for p in data.pages("demo", sort="name")["pages"]], ["cart", "home"])
            p = data.page("demo", None, "home")
            self.assertEqual((p["kind"], p["actions"], p["links"]), ("full", {"ok": 1}, 0))
            self.assertEqual([x["folder"] for x in p["links_to"]], ["cart"])
            self.assertEqual(p["states"][1]["how"], "reached by an action")
            nav = data.navigation("demo")
            self.assertEqual([(e["from"], e["to"], e["pages"], e["of"], e["targets"]) for e in nav["edges"]],
                             [("cart", "home", 1, 1, 1), ("home", "cart", 1, 1, 1)])
            self.assertEqual(nav["edges"][0]["example"], {"from": {"folder": "cart", "name": "cart"},
                                                          "to": {"folder": "home", "name": "home"}})
            self.assertEqual({v["type"]: (v["links_to"], v["linked_from"]) for v in nav["nodes"]},
                             {"home": (1, 1), "cart": (1, 1)})

    def test_the_link_table_counts_pages_and_leaves_the_header_out(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            site = json.loads((root / "site.json").read_text(encoding="utf-8"))
            extra = [("p1", "product"), ("p2", "product"), ("p3", "product"), ("l1", "listing"), ("l2", "listing"),
                     ("help", "help")]
            for folder, kind in extra:
                site.append({"name": folder, "folder": folder, "status": "crawled", "page_type": kind,
                             "url": f"https://demo.example.com/{folder}"})
                helpers.write(root / folder / "crawl_report.json", {"page": folder, "finished": True, "states": 1,
                                                                     "page_type": kind})
            helpers.write(root / "site.json", site)
            # help: in every page's header (site-wide); l1 links to two products, l2 to one; p1 to the other listing
            summary = {"home": ["help", "l1"], "cart": ["help"], "l1": ["p1", "p2", "help", "l2"], "l2": ["p1", "help"],
                       "p1": ["l2", "help"], "p2": ["help"], "p3": ["help"], "help": []}
            helpers.write(root / "page_summary.json", {f: {"links_to": t} for f, t in summary.items()})
            nav = self.data(paths).navigation("demo")
            rows = {(e["from"], e["to"]): e for e in nav["edges"]}
            self.assertEqual((rows[("listing", "product")]["pages"], rows[("listing", "product")]["of"],
                              rows[("listing", "product")]["targets"]), (2, 2, 2),
                             "2 of the 2 listings link to products; 2 products are linked")
            self.assertEqual(rows[("listing", "product")]["example"]["from"]["folder"], "l1")
            self.assertNotIn(("listing", "listing"), rows, "links within a type are left out")
            self.assertFalse(any("help" in key for key in rows), "the header's page is left out")
            self.assertEqual([p["folder"] for p in nav["site_wide"]], ["help"])
            self.assertEqual(nav["site_wide"][0]["linked_from"], 7)
            self.assertEqual(nav["edges"][0], rows[("listing", "product")], "the most linking first")
            nodes = {v["type"]: v for v in nav["nodes"]}
            self.assertEqual((nodes["product"]["linked_from"], nodes["cart"]["linked_from"]), (1, 0))
            self.assertEqual(nav["pages"], 8)

    def test_a_page_a_test_run_captured_is_linked_from_the_page_before_it(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            # crawl_scans.save_captured / link_captured: its type, links and the page the test was on before it
            helpers.write(root / "captured-t1-3" / "crawl_report.json", {
                "page": "captured-t1-3", "label": "captured-t1-3", "finished": True, "states": 1,
                "page_type": "receipt", "captured": {"test": "t1", "step": "3", "after": {"page": "home"}}})
            helpers.write(root / "page_summary.json", {
                "home": {"links_to": ["cart"]}, "cart": {"links_to": []},
                "captured-t1-3": {"links_to": ["home"], "links": 1, "reached_from": ["home"],
                                  "captured": {"test": "t1", "step": "3"}}})
            data = self.data(paths)
            nav = data.navigation("demo")
            rows = {(e["from"], e["to"]): e for e in nav["edges"]}
            self.assertEqual((rows[("home", "receipt")]["pages"], rows[("home", "receipt")]["run"]), (1, 1),
                             "home -> the captured page: found in a run")
            self.assertEqual((rows[("receipt", "home")]["run"], rows[("home", "cart")]["run"]), (0, 0))
            pages = {p["folder"]: p for p in data.pages("demo")["pages"]}
            self.assertTrue(pages["captured-t1-3"]["captured"])
            self.assertEqual(pages["home"]["linked_from"], 1)
            detail = data.page("demo", None, "captured-t1-3")
            self.assertEqual((detail["captured"]["test"], [p["folder"] for p in detail["captured"]["reached_from"]]),
                             ("t1", ["home"]))
            self.assertEqual([p["folder"] for p in data.page("demo", None, "home")["links_to"]], ["captured-t1-3", "cart"])

            # the link map: every page a dot of its type, every link a pair of dots, the run's links marked
            m = data.link_map("demo")
            at = {v["f"]: i for i, v in enumerate(m["nodes"])}
            pairs = {(m["nodes"][a]["f"], m["nodes"][b]["f"]) for a, b in zip(m["links"][::2], m["links"][1::2])}
            self.assertEqual(pairs, {("home", "cart"), ("captured-t1-3", "home"), ("home", "captured-t1-3")})
            self.assertEqual(m["run"], [at["home"], at["captured-t1-3"]], "only home -> the captured page is a run's link")
            captured = m["nodes"][at["captured-t1-3"]]
            self.assertEqual((m["types"][captured["t"]]["type"], captured["c"]), ("receipt", {"test": "t1", "step": "3"}))
            self.assertEqual(captured["n"], m["types"][captured["t"]]["name"], "named after its type, not its folder")
            self.assertNotIn("c", m["nodes"][at["home"]])
            self.assertEqual(sum(t["pages"] for t in m["types"]), len(m["nodes"]))
            self.assertEqual([t["pages"] for t in m["types"]], sorted((t["pages"] for t in m["types"]), reverse=True))

    def test_the_link_map_counts_the_tests_that_touch_each_page(self):
        """FEA-02: a page's k is how many of the application's tests touch it - on their latest builds' routes
        (covered_states) or captured by their runs; a page no test touches has none."""
        with helpers.temp_repo() as paths:
            make_crawl(paths)                                       # t1's route: home states 1 and 2
            root = paths.crawl_out / "demo"
            helpers.write(root / "captured-t2-4" / "crawl_report.json", {
                "page": "captured-t2-4", "finished": True, "states": 1, "page_type": "receipt",
                "captured": {"test": "t2", "step": "4"}})
            helpers.write(root / "page_summary.json", {
                "home": {"links_to": ["cart"]}, "cart": {"links_to": []},
                "captured-t2-4": {"links_to": [], "captured": {"test": "t2", "step": "4"}}})
            helpers.write(paths.agent / "input" / "test_cases" / "t2" / "test_case.json",
                          {"objective": "Open https://demo.example.com/ and pay", "steps": []})
            helpers.write(paths.generated / "t2" / "run_report.json", {"step_states": [
                {"step": 2, "page": "home", "n": 2, "scan": "home/scans/2.scan.json"}]})
            m = self.data(paths).link_map("demo")
            k = {v["f"]: v.get("k", 0) for v in m["nodes"]}
            self.assertEqual({f: k[f] for f in ("home", "cart", "captured-t2-4")}, {"home": 2, "cart": 0, "captured-t2-4": 1})
            self.assertNotIn("k", m["nodes"][[v["f"] for v in m["nodes"]].index("cart")], "none: left out")
            self.assertEqual(m["coverage"], {"tests": 2, "screens": 3, "touched": 2, "pages": 2, "snapshots": 1,
                                             "unmatched": 1}, "the snapshot has no URL: a screen of its own")

    def test_a_test_runs_snapshot_joins_the_screen_of_the_crawled_page_it_matches(self):
        """NEW-200: a snapshot a test run saved is no dot of its own: it joins the crawled page of its URL pattern
        (sharing a state, else of its page type, else the first), its test reaches that screen, coverage counts
        screens (the records of one detail page are one); a snapshot no crawled page matches is a screen of its own."""
        with helpers.temp_repo() as paths:
            make_crawl(paths)                                       # t1's route: home states 1 and 2
            root = paths.crawl_out / "demo"
            site = json.loads((root / "site.json").read_text(encoding="utf-8"))
            for folder, path, kind in (("order-a", "/orders/17", "detail"), ("order-b", "/orders/18", "detail"),
                                       ("apply", "/apply", "form"), ("apply-review", "/apply", "review")):
                site.append({"name": folder, "folder": folder, "status": "crawled", "page_type": kind,
                             "url": f"https://demo.example.com{path}", "states": 1})
                helpers.write(root / folder / "crawl_report.json", {"page": folder, "finished": True, "page_type": kind})
            helpers.write(root / "site.json", site)
            helpers.write(root / "apply-review" / "states.json", [{"state_id": "ccc", "n": 1}])
            snaps = {"captured-t2-5": ("/", "receipt", "t2", "5"), "captured-t3-2": ("/apply?step=2", "form", "t3", "2"),
                     "captured-t3-4": ("/orders/19", "detail", "t3", "4"), "captured-t3-7": ("/done", "receipt", "t3", "7"),
                     "captured-t4-1": ("/apply", "other", "t4", "1")}
            for folder, (path, kind, test, step) in snaps.items():
                helpers.write(root / folder / "crawl_report.json", {
                    "page": folder, "finished": True, "entry_url": f"https://demo.example.com{path}", "page_type": kind,
                    "captured": {"test": test, "step": step}})
            helpers.write(root / "captured-t4-1" / "states.json", [{"state_id": "ccc", "n": 1}])
            summary = {f: {"links_to": []} for f in ("home", "cart", "order-a", "order-b", "apply", "apply-review")}
            summary.update({f: {"links_to": [], "captured": {"test": v[2], "step": v[3]}} for f, v in snaps.items()})
            summary["captured-t3-2"].update(links_to=["cart"], reached_from=["home"])
            helpers.write(root / "page_summary.json", summary)
            for test in ("t2", "t3", "t4"):
                helpers.write(paths.agent / "input" / "test_cases" / test / "test_case.json",
                              {"objective": "Open https://demo.example.com/ and go on", "steps": []})
            data = self.data(paths)
            m = data.link_map("demo")
            by = {v["f"]: v for v in m["nodes"]}
            self.assertEqual(sorted(by), ["apply", "apply-review", "captured-t3-7", "cart", "home", "order-a", "order-b"],
                             "one dot a crawled page; of the snapshots only the one no crawled page matches")
            self.assertEqual({f: v.get("k", 0) for f, v in by.items()},
                             {"home": 2, "cart": 0, "order-a": 1, "order-b": 1, "apply": 1, "apply-review": 1,
                              "captured-t3-7": 1}, "a crawled page tested only through its snapshot is tested")
            self.assertEqual(by["apply"]["r"], [{"test": "t3", "step": "2"}], "the snapshot shown on its page's dot")
            self.assertEqual(by["apply-review"]["r"], [{"test": "t4", "step": "1"}], "the page sharing its state")
            self.assertEqual(by["order-a"]["r"], [{"test": "t3", "step": "4"}], "another record of the detail page")
            self.assertEqual(by["order-a"]["s"], by["order-b"]["s"], "the records of one detail page: one screen")
            self.assertEqual((by["captured-t3-7"]["c"], m["screens"][by["captured-t3-7"]["s"]]),
                             ({"test": "t3", "step": "7"}, {"k": 1, "x": True}), "unmatched: a screen of its own, said so")
            self.assertEqual(m["coverage"], {"tests": 4, "screens": 6, "touched": 5, "pages": 6, "snapshots": 5,
                                             "unmatched": 1})
            pairs = {(m["nodes"][a]["f"], m["nodes"][b]["f"]) for a, b in zip(m["links"][::2], m["links"][1::2])}
            self.assertEqual(pairs, {("home", "apply"), ("apply", "cart")}, "the snapshot's links are its page's")
            self.assertEqual([m["nodes"][i]["f"] for i in m["run"]], ["home", "apply"])
            self.assertEqual(sum(t["pages"] for t in m["types"]), len(m["nodes"]))
            # the same pattern elsewhere: the one page count, the page list's summary and the link table
            self.assertEqual({k: data.pages("demo")["summary"][k] for k in ("pages", "crawled", "snapshots")},
                             {"pages": 5, "crawled": 5, "snapshots": 5}, "a snapshot is no crawled page")
            nav = data.navigation("demo")
            self.assertEqual((nav["pages"], {v["type"]: v["pages"] for v in nav["nodes"]}),
                             (7, {"home": 1, "cart": 1, "detail": 2, "form": 1, "review": 1, "receipt": 1}))

    def test_completeness_tells_pending_from_broken_and_left_out(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            data = self.data(paths)
            self.assertEqual(data.completeness("demo")["has_coverage"], False, "a crawl without coverage.json")
            helpers.write(root / "coverage.json", {
                "summary": {"pages_not_crawled": {"excluded": 40, "template limit": 7, "run time limit": 3},
                            "next_run": "run the same command again"},
                "pages_complete": [{"folder": "home"}], "pages_scan_only": [],
                "pages_with_gaps": [{"folder": "home", "page": "home", "actions_not_tried": 4, "states_not_explored": [2],
                                     "passes": 1, "why": {"max_minutes_per_page": 4}},
                                    {"folder": "cart", "page": "cart", "actions_not_tried": 9}],
                "pages_failed": [{"folder": "a", "page": "a", "error": "RestoreError: HTTP 404 for https://demo.example.com/a"},
                                 {"folder": "b", "page": "b", "error": "RestoreError: the page went to https://other.example.org/, outside allowed_domains: not crawled"},
                                 {"folder": "c", "page": "c", "error": "RuntimeError: the page is empty (title '')"}]})
            c = data.completeness("demo")
            self.assertEqual((c["verdict"], c["pending"], c["retry"], c["site_broken"], c["left_by_time"]),
                             ("pending", 2 + 1 + 3, 1, 2, 3), "2 gap pages, 1 failed page to retry, 3 left by the time limit")
            self.assertEqual([g["folder"] for g in c["gaps"]], ["cart", "home"], "the most actions left first")
            self.assertEqual(c["actions_not_tried"], 13)
            self.assertEqual(c["not_crawled"], {"excluded": 40, "template limit": 7}, "the time limit's pages are pending, not left out")
            self.assertEqual([(f["folder"], f["site_broken"]) for f in c["failed"]], [("c", False), ("b", True), ("a", True)])
            self.assertEqual(c["failed"][1]["error_text"], "it goes off the site (to other.example.org)")
            self.assertEqual(c["complete"], 0, "home is listed complete and with gaps: one page, with gaps")
            self.assertIsNone(c["link_levels"], "no page summary: no link levels")
            helpers.write(root / "coverage.json", {"summary": {"pages_not_crawled": {"excluded": 40}},
                                                   "pages_failed": [{"folder": "a", "error": "RestoreError: HTTP 404 for x"}]})
            c = data.completeness("demo")
            self.assertEqual((c["verdict"], c["pending"], c["site_broken"]), ("complete", 0, 1),
                             "a page the site breaks is a finding, not work left")

    def test_the_tests_gaps_are_grouped_by_the_state_they_start_after(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            helpers.write(paths.agent / "input" / "test_cases" / "t2" / "test_case.json",
                          {"objective": "Open https://demo.example.com/ and pay", "steps": []})
            gap = lambda step, **more: {"step": step, "closest": [{"page": "cart", "n": 1, "scan": "c", "words": []}],
                                        **more}
            placed = lambda step, n: {"step": step, "page": "home", "n": n, "scan": f"home/scans/{n}.scan.json"}
            helpers.write(paths.generated / "t1" / "run_report.json", {"step_states": [
                gap(2), placed(3, 1), placed(4, 2), gap(5), gap(6, unreached={"page": "cart", "n": 1, "scan": "c"}),
                placed(7, 2)]})
            helpers.write(paths.generated / "t1" / "test_case.checks.json", {"steps": [
                {"step": 5, "label": "5", "description": "Click on Pay"}]})
            helpers.write(paths.generated / "t2" / "run_report.json", {"step_states": [
                placed(2, 2), {"step": 3, "unplaced": {"page": "cart", "n": 1}}]})
            data = self.data(paths)

            gaps = data.completeness("demo")["test_gaps"]
            self.assertEqual([(g["kind"], g["from"], [t["test"] for t in g["tests"]]) for g in gaps], [
                ("unreached", {"page": "home", "n": 2}, ["t1"]),
                ("start", None, ["t1"]),
                ("not_crawled", {"page": "home", "n": 2}, ["t2"])],
                "the most steps first, then by kind; a step Claude took out of its state is a gap")
            first = gaps[0]["tests"][0]
            self.assertEqual((first["steps"], first["first"], first["to"], first["shown_on"]),
                             ([5, 6], "Click on Pay", {"page": "home", "n": 2}, [{"page": "cart", "n": 1}]))
            self.assertEqual(data.covered_states("demo"), {"home": {1: {"t1"}, 2: {"t1", "t2"}}},
                             "a gap's closest or unreached page is not covered")

    def test_a_scan_kept_after_an_action_is_no_covered_state(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            helpers.write(paths.generated / "t1" / "run_report.json", {"step_states": [
                {"step": 2, "page": "home", "n": 1, "scan": "home/scans/1.scan.json"},
                {"step": 3, "page": "home", "n": "after action 138", "scan": "home/scans/t138.scan.json"}]})
            data = self.data(paths)
            self.assertEqual(data.covered_states("demo"), {"home": {1: {"t1"}}},
                             "the scan after an action is counted as no state (the portfolio failed on it)")
            self.assertIn("demo", [a["app"] for a in data.portfolio()["apps"]] if isinstance(data.portfolio(), dict)
                          else [a["app"] for a in data.portfolio()])

    def _renamed(self, paths, ids, route_page="old-page", route_id="xxx"):
        """KPI-C: the crawl has pages new-page (states with `ids`, n from 1); t1's last build routed through
        route_page state 3 with state_id route_id."""
        make_crawl(paths)
        root = paths.crawl_out / "demo"
        for folder, folder_ids in ids.items():
            helpers.write(root / folder / "crawl_report.json", {"page": folder, "entry_url": "https://demo.example.com/n",
                                                                 "coverage": {"complete": True}})
            helpers.write(root / folder / "states.json", [{"state_id": i, "n": n} for n, i in enumerate(folder_ids, 1)])
        helpers.write(paths.generated / "t1" / "run_report.json", {"step_states": [
            {"step": 2, "page": route_page, "n": 3, "state_id": route_id, "scan": "x"}]})
        return self.data(paths)

    def test_kpi_c_a_state_of_a_renamed_page_is_carried_to_its_new_page_by_state_id(self):
        with helpers.temp_repo() as paths:
            data = self._renamed(paths, {"new-page": ["p", "q", "xxx"]})
            covered, carried = data.covered_with_carried("demo")
            self.assertEqual(covered, {"new-page": {3: {"t1"}}})
            self.assertEqual(carried, {("new-page", 3): ["old-page"]})
            self.assertEqual(data.covered_states("demo"), covered, "the same resolver for every reader")

    def test_kpi_c_an_ambiguous_state_id_is_not_carried(self):
        with helpers.temp_repo() as paths:
            data = self._renamed(paths, {"new-page": ["p", "q", "xxx"], "other-page": ["xxx"]})
            self.assertEqual(data.covered_with_carried("demo"), ({"old-page": {3: {"t1"}}}, {}))

    def test_kpi_c_a_state_whose_state_id_changed_is_not_carried(self):
        with helpers.temp_repo() as paths:
            data = self._renamed(paths, {"new-page": ["p", "q", "changed"]})
            self.assertEqual(data.covered_with_carried("demo"), ({"old-page": {3: {"t1"}}}, {}))

    def test_kpi_c_an_unchanged_state_stays_and_a_route_without_state_id_stays(self):
        with helpers.temp_repo() as paths:
            data = self._renamed(paths, {"old-page": ["p", "q", "xxx"], "new-page": ["xxx"]})
            self.assertEqual(data.covered_with_carried("demo"), ({"old-page": {3: {"t1"}}}, {}),
                             "the folder still has that state_id: nothing moves, though another page shares it")
            data = self._renamed(paths, {"new-page": ["p", "q", "xxx"]}, route_id=None)
            self.assertEqual(data.covered_with_carried("demo")[0], {"old-page": {3: {"t1"}}}, "no state_id: as before")

    def test_kpi_c_the_state_index_is_read_again_only_when_a_states_file_changes(self):
        with helpers.temp_repo() as paths:
            data = self._renamed(paths, {"new-page": ["p", "q", "xxx"]})
            first = data.state_index("demo")
            self.assertIs(data.state_index("demo"), first, "cached")
            helpers.write(paths.crawl_out / "demo" / "new-page" / "states.json", [{"state_id": "zzzz", "n": 1}])
            self.assertEqual(data.state_index("demo")["by_id"], {"aaa": [("home", 1)], "bbb": [("home", 2)],
                                                                  "zzzz": [("new-page", 1)]})

    def restart(self, paths):
        """A portal started again: its in-memory caches are empty, what it kept on disk is read anew."""
        from qeip import app_data
        app_data.DISK.flush()
        with app_data._CACHE_LOCK:
            app_data._CACHE.clear()
            app_data._SUMMARIES.clear()
        app_data.DISK.bind(None)
        return self.data(paths)

    def test_new235_a_flush_waits_for_a_write_already_running_so_a_restart_finds_the_files(self):
        import tempfile
        import threading
        import time
        from unittest import mock
        from qeip import app_data
        with tempfile.TemporaryDirectory() as tmp:
            disk = app_data.DiskSummaries()
            disk.bind(Path(tmp))
            disk.put("kind", "k", [1], {"v": 1})
            real = app_data.write_json
            started = threading.Event()

            def slow(path, data, *a, **k):
                started.set()
                time.sleep(0.5)             # a busy machine: the timer's write is still running
                return real(path, data, *a, **k)

            with mock.patch.object(app_data, "write_json", slow):
                timer = threading.Thread(target=disk.flush)
                timer.start()
                self.assertTrue(started.wait(5))
                disk.flush()                # the test's / exit's flush: nothing left to write, but it must wait
                self.assertTrue((Path(tmp) / "kind.json").exists(), "on disk when flush returns")
                timer.join()

    def test_new198_a_restart_reuses_the_stored_map_summary_and_makes_it_again_when_the_crawl_changed(self):
        from unittest import mock
        from qeip import app_data
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            data = self.data(paths)
            pages, index = data.pages("demo"), data.state_index("demo")
            self.assertEqual(index["by_page"]["home"], {1: "aaa", 2: "bbb"})
            data = self.restart(paths)
            # Kept in the portal's own cache folder, never in the crawl folder.
            kept = sorted(f.name for f in (paths.data / "cache" / "map").iterdir())
            self.assertEqual(kept, ["page_entries.json", "state_index.json", "test_urls.json"])
            self.assertFalse([f for f in (paths.crawl_out / "demo").rglob("*") if "cache" in f.name and "map" in f.name])
            reads = []
            real = app_data.read_json

            def counting(path, default=None):
                reads.append(Path(path).name)
                return real(path, default)

            with mock.patch.object(app_data, "read_json", counting):
                self.assertEqual(data.state_index("demo"), index, "the stored summary, int state numbers again")
                self.assertEqual(data.pages("demo")["pages"], pages["pages"])
                self.assertEqual(data.tests_by_app()["demo"], ["t1"])
                for name in ("site.json", "states.json", "test_case.json"):
                    self.assertNotIn(name, reads, f"{name}: unchanged, not read again after the restart")
            # The crawl changed: made again.
            data = self.restart(paths)
            helpers.write(paths.crawl_out / "demo" / "home" / "states.json", [{"state_id": "ccc", "n": 1}])
            self.assertEqual(data.state_index("demo")["by_page"]["home"], {1: "ccc"})
            site = json.loads((paths.crawl_out / "demo" / "site.json").read_text(encoding="utf-8"))
            site.append({"name": "help", "folder": "help", "url": "https://demo.example.com/help", "status": "crawled",
                         "states": 1, "transitions": 0, "page_type": "home"})
            helpers.write(paths.crawl_out / "demo" / "site.json", site)
            self.assertIn("help", [p["folder"] for p in self.restart(paths).pages("demo")["pages"]])

    def test_new198_a_page_report_written_again_in_its_folder_is_read_again_also_after_a_restart(self):
        import os
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            # a page site.json does not list: its row comes from its own crawl_report.json
            helpers.write(root / "extra" / "crawl_report.json", {"page": "extra", "display_name": "Extra",
                                                                 "entry_url": "https://demo.example.com/extra",
                                                                 "page_type": "first"})

            def rewrite(page_type, display):
                """Atomically, inside the page folder: the crawl folder's own stamp does not change."""
                before = os.stat(root).st_mtime_ns
                tmp = root / "extra" / "crawl_report.json.tmp"
                helpers.write(tmp, {"page": "extra", "display_name": display, "entry_url": "https://demo.example.com/extra",
                                    "page_type": page_type})
                os.replace(tmp, root / "extra" / "crawl_report.json")
                os.utime(root, ns=(before, before))
                self.assertEqual(os.stat(root).st_mtime_ns, before)

            def row(data):
                return next(r for r in data.pages("demo")["pages"] if r["folder"] == "extra")

            data = self.data(paths)
            self.assertEqual((row(data)["page_type"], row(data)["display_name"]), ("first", "Extra"))
            rewrite("second", "Extra page")
            self.assertEqual((row(data)["page_type"], row(data)["display_name"]), ("second", "Extra page"))
            data = self.restart(paths)          # the stored summary is the new one
            self.assertEqual(row(data)["page_type"], "second")
            rewrite("third", "Extra again")
            data = self.restart(paths)          # changed while the portal was stopped: never the stored old one
            self.assertEqual((row(data)["page_type"], row(data)["display_name"]), ("third", "Extra again"))
            # a crawl without site.json: every row is read from the reports
            (root / "site.json").unlink()
            data = self.restart(paths)
            self.assertEqual(row(data)["page_type"], "third")
            rewrite("fourth", "Extra once more")
            self.assertEqual(row(data)["page_type"], "fourth")

    def test_new198_the_first_map_load_never_loads_the_orchestrator(self):
        """The cause of the 47-94 s first load: the map's list of tests loaded orchestrator.py, which imports the
        whole pipeline - thousands of file look-ups, each waiting for a busy background thread (measured: 3.4 s alone,
        139 s beside one busy thread). The map lists tests with test_case_format.py alone."""
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            helpers.write(paths.src / "orchestrator.py", "raise RuntimeError('the whole pipeline was imported')\n")
            answer = self.data(paths).pages("demo")
            self.assertEqual([r["folder"] for r in answer["pages"] if r["covered"]], ["home"],
                             "the test t1 is listed and covers home without the orchestrator")

    def test_new198_a_slow_map_load_says_where_its_time_went(self):
        from unittest import mock
        from qeip import app_data
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            with mock.patch.object(app_data, "SLOW_MAP_S", 0.0), self.assertLogs("valiqe.request", "WARNING") as logs:
                self.data(paths).pages("demo")
            self.assertRegex(logs.output[0], r"slow map page list of demo: .* the tests of each application [0-9.]+ s")

    def test_new198_a_first_map_load_while_the_warm_up_runs_answers_within_a_bound(self):
        import threading
        import time
        from qeip.elements import Elements
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            # A large crawl the start-up warm-up reads (every page's scan) while the map is opened.
            big = paths.crawl_out / "shop"
            helpers.write(paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
            elements = [{"key": f"e{i}", "role": "button", "tag": "button", "name": f"Item {i}",
                         "selectors": {"cssPath": f"#e{i}"}} for i in range(400)]
            for n in range(150):
                helpers.write(big / f"p{n}" / "states.json", [{"state_id": f"s{n}", "n": 1, "scan": "scans/1.scan.json"}])
                helpers.write(big / f"p{n}" / "crawl_report.json", {"page": f"p{n}", "entry_url": f"https://shop.example.com/p{n}"})
                helpers.write(big / f"p{n}" / "scans" / "1.scan.json", {"meta": {}, "elements": elements})
            data = self.data(paths)
            warm = threading.Thread(target=Elements(paths, data.commands, None, data).warm, args=([big],), daemon=True)
            warm.start()
            started = time.perf_counter()
            answer = data.pages("demo")
            took = time.perf_counter() - started
            self.assertEqual(answer["total"], 2)
            self.assertLess(took, 5.0, f"the map's first load took {took:.1f} s while the warm-up ran")
            warm.join(120)

    def test_completeness_counts_states_by_depth_and_pages_by_link_level(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            helpers.write(root / "home" / "crawl_report.json", {
                "page": "home", "entry_url": "https://demo.example.com/", "finished": True, "page_type": "home",
                "limits_hit": ["max_minutes_per_page", "max_minutes_per_page"],
                "coverage": {"complete": False, "states_explored": [1], "states_not_explored": [], "actions_not_tried": 3,
                             "why": {"max_minutes_per_page": 3}}})
            helpers.write(root / "home" / "states.json", [
                {"state_id": "aaa", "n": 1, "depth": 0}, {"state_id": "bbb", "n": 2, "depth": 1},
                {"state_id": "ccc", "n": 3, "depth": 1, "left_page": True}])
            helpers.write(root / "page_summary.json", {"home": {"links_to": ["cart"]}, "cart": {"links_to": []}})
            helpers.write(root / "coverage.json", {
                "summary": {}, "pages_complete": [{"folder": "home"}], "pages_with_gaps": [{"folder": "home", "actions_not_tried": 3}],
                "pages_failed": [{"folder": "cart", "error": "RuntimeError: the page is empty (title '')"}]})
            helpers.write(paths.crawl_configs / "demo.json", {"limits": {"max_depth": 1}})   # as home was crawled
            c = self.data(paths).completeness("demo")
            st = c["states"]
            self.assertEqual((st["pages"], st["total"]["states"], st["total"]["explored"], st["total"]["depth_limit"],
                              st["total"]["left_page"]), (1, 3, 1, 1, 1), "home listed twice is one page")
            self.assertEqual([(r["depth"], r["states"], r["explored"]) for r in st["by_depth"]], [(0, 1, 1), (1, 2, 0)])
            self.assertEqual((st["actions_not_tried_why"], st["limits_hit"]), ({"max_minutes_per_page": 3}, {"max_minutes_per_page": 1}))
            levels = c["link_levels"]
            self.assertEqual(levels["start"]["folder"], "home")
            self.assertEqual([(r["level"], r["pages"], r["full"], r["failed"]) for r in levels["levels"]], [(0, 1, 1, 0), (1, 1, 0, 1)])
            self.assertEqual((c["deeper"], st["total"]["next_run"]), (0, 0), "the config's depth is the one it was crawled with")
            # The config's max_depth raised since: the state stopped at depth 1 is explored on the next run.
            helpers.write(paths.crawl_configs / "demo.json", {"start_url": "https://demo.example.com/", "limits": {"max_depth": 2}})
            c = self.data(paths).completeness("demo")
            self.assertEqual((c["states"]["total"]["next_run"], c["states"]["total"]["depth_limit"], c["deeper"]), (1, 0, 0),
                             "home has gaps already: continued anyway, not counted twice")
            helpers.write(root / "coverage.json", {"summary": {}, "pages_complete": [{"folder": "home"}]})
            c = self.data(paths).completeness("demo")
            self.assertEqual((c["deeper"], c["pending"], c["verdict"]), (1, 1, "pending"), "complete at depth 1, continued at 2")
            # A listed page's own limits win over the config's.
            helpers.write(paths.crawl_configs / "demo.json", {"limits": {"max_depth": 2},
                                                             "pages": [{"name": "home", "limits": {"max_depth": 1}}]})
            c = self.data(paths).completeness("demo")
            self.assertEqual((c["deeper"], c["states"]["total"]["depth_limit"], c["verdict"]), (0, 1, "complete"))

    def test_a_value_variant_beyond_its_share_is_no_next_run(self):
        # NEW-93: a state that differs from another only in the values typed, recorded beyond the config's
        # value_variants_share, is not explored by choice: never "explored on the next run" when max_depth is raised.
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            helpers.write(root / "home" / "crawl_report.json", {
                "page": "home", "entry_url": "https://demo.example.com/", "finished": True,
                "coverage": {"complete": True, "states_explored": [1], "states_not_explored": []}})
            helpers.write(root / "home" / "states.json", [
                {"state_id": "aaa", "n": 1, "depth": 0},
                {"state_id": "bbb", "n": 2, "depth": 1, "budget": {"kind": "value variant", "counted": False}},
                {"state_id": "ccc", "n": 3, "depth": 2, "budget": {"kind": "depth limit", "counted": False}}])
            helpers.write(root / "coverage.json", {"summary": {}, "pages_complete": [{"folder": "home"}]})
            helpers.write(paths.crawl_configs / "demo.json", {"limits": {"max_depth": 3}})
            st = self.data(paths).completeness("demo")["states"]
            self.assertEqual((st["total"]["beyond_share"], st["total"]["next_run"], st["total"]["depth_limit"]),
                             (1, 1, 0), "the one at the depth limit is still continued when the depth is raised")

    def test_a_folder_site_json_does_not_list_is_still_a_page(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            helpers.write(root / "home-popups" / "crawl_report.json", {
                "page": "home-popups", "entry_url": "https://demo.example.com/", "finished": True, "states": 4})
            data = self.data(paths)
            d = data.pages("demo")
            self.assertEqual((d["summary"]["pages"], d["summary"]["states"], d["summary"]["failed"]), (2, 6, 1))
            self.assertIn("home-popups", [p["folder"] for p in d["pages"]])
            card = data.portfolio()["apps"][0]
            self.assertEqual((card["pages"], card["states"], card["pages_failed"]), (2, 6, 1),
                             "the portfolio counts the crawled pages as the map does, not run_summary.json")

    def test_a_site_entry_that_is_a_download_is_not_a_page_on_any_screen(self):
        """GAP-51: status "download" (a URL that answered with a file; no folder) is left out of the map's pages,
        counts, statuses and the portfolio, and does not break them."""
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            root = paths.crawl_out / "demo"
            site = json.loads((root / "site.json").read_text(encoding="utf-8"))
            site.append({"name": "terms", "url": "https://demo.example.com/terms.pdf", "status": "download",
                         "linked_from": "https://demo.example.com/", "download": {"name": "terms.pdf"}})
            helpers.write(root / "site.json", site)
            data = self.data(paths)
            d = data.pages("demo")
            self.assertEqual((d["summary"]["pages"], d["summary"]["states"], d["summary"]["failed"]), (1, 2, 1))
            self.assertNotIn("terms", [p["name"] for p in d["pages"]])
            self.assertNotIn("download", {p["status"] for p in d["pages"]})
            card = data.portfolio()["apps"][0]
            self.assertEqual((card["pages"], card["pages_failed"]), (1, 1))

    def test_plain_words_for_errors_and_changes(self):
        from qeip.app_data import change_text, failure_text
        self.assertEqual(failure_text("RestoreError: HTTP 404 for https://x/y"), "the page does not exist (HTTP 404)")
        self.assertEqual(failure_text("RestoreError: journey shop_buy broke at step 4 fill"), "journey shop_buy stopped at step 4")
        self.assertEqual(failure_text("RuntimeError: the page is empty (title '')"), "the page opened empty")
        self.assertIsNone(failure_text(None))
        self.assertEqual(change_text({"dialog_opened": True, "added": ["a", "b"], "changed": ["c"]}),
                         "opened a dialog, 2 elements shown, 1 element changed")
        self.assertIsNone(change_text({"added": []}))

    def test_page_detail_and_images(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            data = self.data(paths)
            p = data.page("demo", None, "home")
            self.assertEqual([s["n"] for s in p["states"]], [1, 2])
            self.assertEqual(p["states"][1]["reached_by"], "click Menu")
            self.assertEqual(p["states"][0]["tests"], ["t1"])
            self.assertIsNone(p["states"][1]["screenshot"], "a missing screenshot is not invented")
            self.assertEqual(p["transitions"], {"ok": 1})
            img, ctype = data.image(p["states"][0]["screenshot"])
            self.assertEqual(ctype, "image/png")
            with self.assertRaises(PermissionError):
                data.image("agent/src/local_Agent.py")
            with self.assertRaises(PermissionError):
                data.image("agent/output/crawl/demo/run_summary.json")
            with self.assertRaises(KeyError):
                data.page("demo", None, "../../..")

    def test_portfolio(self):
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            store = Store(paths.db)
            try:
                port = self.data(paths).portfolio(store)
            finally:
                store.close()
            demo = port["apps"][0]
            self.assertEqual(demo["app"], "demo")
            self.assertEqual(demo["tests"], {"total": 1, "built": 1, "run": 1, "failed": 0, "dry_only": True})
            self.assertEqual(demo["step_pass_rate"], 75.0)
            self.assertEqual(demo["states_on_test_routes"], 2)
            self.assertEqual((demo["states"], demo["pages"]), (2, 1), "the crawled pages of the current crawl only (PF-C)")
            self.assertEqual(demo["state_coverage"], 100.0)
            self.assertEqual(demo["health"], "PASS")
            self.assertEqual(port["unassigned_tests"], ["single"])

    def test_portfolio_serves_the_tests_that_need_a_rebuild_and_the_card_shows_them(self):
        """PF-D: each application's card carries the count of tests flagged for a rebuild, from the one list
        (page_scans.pending_rebuilds); the card shows it and links to Builds."""
        with helpers.temp_repo() as paths:
            make_crawl(paths)
            store = Store(paths.db)
            try:
                data = self.data(paths)
                self.assertEqual(data.portfolio(store)["apps"][0]["needs_rebuild"], [])
                asked = []
                data.pending_rebuilds = lambda app: asked.append(app) or {"t2": [{"page": "home"}], "t1": []}
                demo = data.portfolio(store)["apps"][0]
            finally:
                store.close()
            self.assertEqual(demo["needs_rebuild"], ["t1", "t2"])
            self.assertEqual(asked, ["demo"], "asked for this application only")
        with helpers.temp_repo() as paths:
            from qeip.api import Platform
            p = Platform(paths, start_threads=False)
            try:
                self.assertEqual(p.app_data.pending_rebuilds, p.page_scans.pending_rebuilds,
                                 "the portfolio reads the very list the other screens read")
            finally:
                p.close()
        card = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "portfolio.js").read_text(encoding="utf-8")
        self.assertIn("a.needs_rebuild", card)
        self.assertIn("a rebuild", card)
        self.assertIn('#/build/builds', card)

    def test_no_crawl_yet(self):
        with helpers.temp_repo() as paths:
            d = self.data(paths).pages("demo")
            self.assertIsNone(d["source"])
            port = self.data(paths).portfolio()
            self.assertIsNone(port["apps"][0]["crawl"])
            self.assertEqual(port["apps"][0]["health"], "NO RUNS")


if __name__ == "__main__":
    unittest.main()
