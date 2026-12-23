"""
Scan one page (4.3.8) and the recorder (4.3.7) in the platform: the scan
inbox compared with the crawl, save with history, tests flagged for a
rebuild, re-crawl and record job commands, recordings and their journeys.
On a throwaway mini repository with the real pipeline code (agent/src)
copied in and a two-page fake crawl. No browser is opened.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import shutil
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.commands import load_pipeline_module

REAL_AGENT = Path(__file__).resolve().parents[2]
URL = "https://demo.example.com/"


def control(role, name, tag="button"):
    return {"key": name.lower(), "element": {"tag": tag, "role": role, "accessibleName": name,
                                             "selectors": [{"selector": f"#{name.lower()}", "kind": "id", "unique": True}]}}


def scan(url, *controls):
    return {"meta": {"url": url, "title": "Demo"}, "elements": list(controls)}


def make_repo(paths, real_src=False):
    """The mini repository. real_src: the pipeline modules are read from the real agent/src, which the test must not
    write to, instead of a copy of its few hundred files made for every test - TST-16: each fresh copy is a new path
    whose files are scanned by the machine's virus checker as they are opened, and every module is imported again
    from it (about 2.5 s on an idle machine, far more on a busy one)."""
    if real_src:
        paths.src = REAL_AGENT / "src"
    else:
        shutil.copytree(REAL_AGENT / "src", paths.src, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    cr = load_pipeline_module(paths.src / "crawler.py")
    crawl = paths.agent / "input" / "pages" / "demo"
    cfg = {"app": "demo", "start_url": URL}
    home = cr.write_scan_page(crawl / "home", scan(URL, control("button", "Save"), control("link", "Help", "a")),
                              URL, "home", "demo_home", screenshot=b"png", config=cfg)
    for folder, report in (("home", home),):
        report.update(light=False, page_type="demo_home", coverage={"complete": True}, states=4, transitions=9)
        helpers.write(crawl / folder / "crawl_report.json", report)
    helpers.write(crawl / "site.json", [{"url": URL, "template": "/", "name": "home", "folder": "home",
                                         "status": "crawled", "page_type": "demo_home", "light": False}])
    helpers.write(crawl / "page_types.json", {"demo_home": {"name": "Home", "example": URL}})
    # a test whose route passes through home state 1
    helpers.write(paths.agent / "input" / "test_cases" / "buy" / "test_case.json",
                  {"objective": f"Buy on {URL}", "steps": ["Open the home page", "Click Save"]})
    helpers.write(paths.generated / "buy" / "run_report.json", {"crawl_route": ["step 1: home state 1"]})
    return cr, crawl, cfg


def staged_item(platform, cr, cfg, url, *controls):
    item = platform.page_scans.new_item("demo", "default", url)
    cr.write_scan_page(platform.page_scans.staging(item["id"]) / "page", scan(url, *controls), url, "page",
                       "demo_page", screenshot=b"png", config=cfg)
    platform.page_scans.finish_scan_job({"id": "j1", "status": "DONE",
                                         "params": {"staging": str(platform.page_scans.staging(item["id"]))}})
    return item["id"]


class PageScanTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.cr, self.crawl, self.cfg = make_repo(self.paths)
        self.p = Platform(self.paths, start_threads=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_known_page_compare_save_history_and_rebuild_flag(self):
        item_id = staged_item(self.p, self.cr, self.cfg, URL + "?utm_source=mail",
                              control("button", "Save"), control("checkbox", "Gift", "input"))
        got = self.p.page_scans.get(item_id)
        m = got["match"]
        self.assertEqual((got["status"], m["kind"], m["folder"]), ("pending", "known", "home"))
        self.assertEqual(m["verdict"], "controls changed")
        self.assertIn("checkbox|input|", m["kinds_added"])
        self.assertEqual(m["diff"]["added"]["names"], ['checkbox "Gift"'])
        self.assertEqual(m["diff"]["removed"]["names"], ['link "Help"'])
        self.assertEqual(m["tests"], ["buy"])
        self.assertTrue(got["screenshot"].endswith("page/screenshots/1.png"))

        saved = self.p.page_scans.save(item_id)
        self.assertEqual((saved["status"], saved["saved"]["folder"], saved["saved"]["tests"]), ("saved", "home", ["buy"]))
        history = self.p.page_scans.history("demo", "home")
        self.assertEqual(len(history["versions"]), 1)
        self.assertEqual(history["versions"][0]["states"], 4, "the crawled version is in the history")
        data, ctype = self.p.page_scans.image(history["versions"][0]["screenshot"])
        self.assertEqual(ctype, "image/png")
        report = json.loads((self.crawl / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["page"], report["label"], report["states"]), ("home", "demo_home", 1))
        self.assertEqual(self.p.page_scans.pending_rebuilds("demo"), {"buy": [
            {"app": "demo", "page": "home", "at": self.p.page_scans.pending_rebuilds()["buy"][0]["at"],
             "reason": f"page scan saved ({item_id})"}]})
        with self.assertRaises(ValueError):
            self.p.page_scans.save(item_id)                    # saved already

        # A version kept before history.json was written: its own report, its time from its folder name.
        early = self.crawl.parent / "demo.history" / "home" / "20261009-214210-01"
        early.mkdir(parents=True)
        (early / "crawl_report.json").write_text(json.dumps({"states": 2, "transitions": 7, "page_type": "demo_home"}),
                                                 encoding="utf-8")
        old = self.p.page_scans.history("demo", "home")["versions"][-1]
        self.assertEqual((old["archived_at"], old["states"], old["transitions"]), ("2026-10-09T21:42:10", 2, 7))
        self.assertIn("not recorded", old["reason"])

        # A build of another test leaves the flag; a build of "buy" started after the change clears it.
        self.p.page_scans.clear_built({"status": "DONE", "params": {"tests": ["other"]}, "started_at": 9e12})
        self.assertIn("buy", self.p.page_scans.pending_rebuilds())
        self.p.page_scans.clear_built({"status": "DONE", "params": {"tests": "all"}, "started_at": 9e12})
        self.assertEqual(self.p.page_scans.pending_rebuilds(), {})

    def test_a_scan_added_as_a_state_of_the_known_page(self):
        # The page with a popup open: one more state, the crawled one kept.
        item_id = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                              control("dialog", "Sign up for 10% off", "div"))
        saved = self.p.page_scans.save(item_id, mode="add_state")
        self.assertEqual((saved["status"], saved["saved"]["mode"], saved["saved"]["state"], saved["saved"]["folder"]),
                         ("saved", "add_state", 2, "home"))
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s["n"] for s in states], [1, 2], "the crawled state stays")
        self.assertEqual(json.loads((self.crawl / "home" / "crawl_report.json").read_text(encoding="utf-8"))["states"], 2)
        self.assertEqual(len(self.p.page_scans.history("demo", "home")["versions"]), 1, "a copy of the page before")

        # The same state again: refused, nothing changes.
        again = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                            control("dialog", "Sign up for 10% off", "div"))
        with self.assertRaisesRegex(ValueError, "has this state already"):
            self.p.page_scans.save(again, mode="add_state")
        self.assertEqual(self.p.page_scans._read(again)["status"], "pending")

        # A new page has no states to add to.
        other = staged_item(self.p, self.cr, self.cfg, URL + "other", control("button", "Save"))
        with self.assertRaisesRegex(ValueError, "save the scan as a new page"):
            self.p.page_scans.save(other, mode="add_state")
        with self.assertRaises(ValueError):
            self.p.page_scans.save(other, mode="merge")

    def test_a_scan_replaces_one_state_of_the_known_page(self):
        popup = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                            control("dialog", "Sign up for 10% off", "div"))
        self.p.page_scans.save(popup, mode="add_state")

        # The popup state scanned again, now showing more: it replaces state 2 only.
        item_id = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                              control("dialog", "Sign up for 10% off", "div"), control("link", "Order 123", "a"))
        states = self.p.page_scans.get(item_id)["match"]["states"]
        self.assertEqual([(s["n"], s["origin"], s["same"]) for s in states], [(1, None, False), (2, "scan", False)])
        self.assertTrue(states[0]["screenshot"].endswith("home/screenshots/1.png"))
        with self.assertRaisesRegex(ValueError, "state"):
            self.p.page_scans.save(item_id, mode="replace_state")          # which state?
        saved = self.p.page_scans.save(item_id, mode="replace_state", state="2")
        self.assertEqual((saved["saved"]["mode"], saved["saved"]["state"], saved["saved"]["folder"]),
                         ("replace_state", 2, "home"))
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s["n"] for s in states], [1, 2], "state 1 stays")
        self.assertEqual(states[1]["replaced_by"]["source"], "scan")
        names = [e["element"]["accessibleName"] for e in
                 json.loads((self.crawl / "home" / "scans" / "2.scan.json").read_text(encoding="utf-8"))["elements"]]
        self.assertIn("Order 123", names)
        self.assertEqual(len(self.p.page_scans.history("demo", "home")["versions"]), 2)

        # A scan of state 2 offered for state 1: refused, it is state 2 already.
        again = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                            control("dialog", "Sign up for 10% off", "div"), control("link", "Order 123", "a"))
        self.assertTrue(self.p.page_scans.get(again)["match"]["states"][1]["same"])
        with self.assertRaisesRegex(ValueError, "state 2 of the page already"):
            self.p.page_scans.save(again, mode="replace_state", state=1)
        self.assertEqual(self.p.page_scans._read(again)["status"], "pending")

    def test_kpi_c_a_recrawled_page_flags_the_tests_that_knew_it_by_its_old_name(self):
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        helpers.write(self.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 1, "page": "old-home", "n": 1, "state_id": states[0]["state_id"], "scan": "x"}]})
        log = self.paths.agent / "recrawl.log"
        log.write_text("url: 1 page(s) written: home (crawled, 1 states)\n", encoding="utf-8")
        summary = self.p.page_scans.finish_recrawl_job({"id": 7, "status": "DONE", "log_path": str(log),
                                                        "params": {"mode": "url", "app": "demo", "out": "x"}})
        self.assertEqual(summary["tests_to_rebuild"], {"home": ["buy"]})
        self.assertIn("buy", self.p.page_scans.pending_rebuilds("demo"))

    def test_a_state_deleted_by_hand_flags_the_tests_on_the_page(self):
        popup = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                            control("dialog", "Sign up for 10% off", "div"))
        self.p.page_scans.save(popup, mode="add_state")
        with self.assertRaises(ValueError):
            self.p.page_scans.remove_states("demo", "home", [])
        with self.assertRaises(KeyError):
            self.p.page_scans.remove_states("demo", "../demo", [1])
        result = self.p.page_scans.remove_states("demo", "home", [1])
        self.assertEqual((result["removed"], result["renumbered"], result["states"], result["tests"]),
                         ([1], {2: 1}, 1, ["buy"]))
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s["n"] for s in states], [1])
        self.assertIn("deleted", self.p.page_scans.pending_rebuilds("demo")["buy"][0]["reason"])
        # Every state deleted: the page goes, the tests on its route flagged.
        gone = self.p.page_scans.remove_states("demo", "home", [1])
        self.assertEqual((gone["page_removed"], gone["removed"], gone["tests"]), (True, "home", ["buy"]))
        self.assertFalse((self.crawl / "home").exists())
        with self.assertRaises(KeyError):
            self.p.app_data.page("demo", None, "home")                    # gone from the map
        self.assertEqual(json.loads((self.crawl / "site.json").read_text(encoding="utf-8")), [])
        self.assertEqual(self.p.page_scans.pending_rebuilds("demo")["buy"][0]["reason"], "page deleted")
        with self.assertRaises(KeyError):
            self.p.page_scans.remove_page("demo", "home")

    def test_new_page_like_a_known_type_and_discard(self):
        item_id = staged_item(self.p, self.cr, self.cfg, URL + "other",
                              control("button", "Save"), control("link", "Help", "a"))
        m = self.p.page_scans.get(item_id)["match"]
        # A new page's folder is named as saving names it: after its title ("Demo"), not its URL.
        self.assertEqual((m["kind"], m["folder"], m["like_type"]), ("new", "demo", "demo_home"))
        listed = self.p.page_scans.list("demo")["items"]
        self.assertEqual(listed[0]["match"]["kind"], "new")
        self.p.page_scans.discard(item_id)
        self.assertFalse((self.p.page_scans.staging(item_id) / "page").exists())
        self.assertEqual(self.p.page_scans.list("demo", "discarded")["items"][0]["id"], item_id)

    def test_a_new_page_is_like_the_type_a_persons_corrections_say(self):
        """NEW-226: the type a new page is shown as like reads the crawl settings' corrections, as saving it does."""
        from unittest import mock
        alike = staged_item(self.p, self.cr, self.cfg, URL + "other",
                            control("button", "Save"), control("link", "Help", "a"))
        other = staged_item(self.p, self.cr, self.cfg, URL + "form", control("checkbox", "Agree", "input"))
        self.assertEqual(self.p.page_scans.get(alike)["match"]["like_type"], "demo_home")
        self.assertIsNone(self.p.page_scans.get(other)["match"]["like_type"], "other controls: like no type")

        def said(**types):
            return mock.patch.object(self.p.page_scans, "config",
                                     return_value={**self.cfg, "site": {"page_types": types}})

        with said(not_one_type=["/ /other"]):
            match = self.p.page_scans.match(self.p.page_scans.get(alike))
            self.assertIsNone(match["like_type"], "a person said it is not the home page's type")
            self.assertEqual(match["closest_type"], None)
        with said(one_type=["/form /"]):
            self.assertEqual(self.p.page_scans.match(self.p.page_scans.get(other))["like_type"], "demo_home",
                             "a person joined it to the home page")
        self.assertEqual(self.p.page_scans.match(self.p.page_scans.get(alike))["like_type"], "demo_home",
                         "the corrections gone: compared again, not the answer kept for them")

    def test_a_scan_of_another_site_is_not_saved_and_moves_to_its_application(self):
        other = "https://store.example/home"
        item_id = staged_item(self.p, self.cr, self.cfg, other, control("button", "Add To Cart"))
        got = self.p.page_scans.get(item_id)
        self.assertEqual((got["on_site"], got["host"], got["site_app"]), (False, "store.example", None))
        self.assertTrue(self.p.page_scans.get(staged_item(self.p, self.cr, self.cfg, URL + "x",
                                                          control("button", "Save")))["on_site"])
        with self.assertRaises(ValueError) as refused:
            self.p.page_scans.save(item_id)
        self.assertIn("not on demo's domains", str(refused.exception))
        with self.assertRaises(ValueError):
            self.p.page_scans.move(item_id, "demo")                       # not demo's site either
        self.p.apps.create("store", "https://store.example/")
        self.assertEqual(self.p.page_scans.get(item_id)["site_app"], "store")
        moved = self.p.page_scans.move(item_id, "store")
        self.assertEqual((moved["app"], moved["moved_from"], moved["on_site"]), ("store", "demo", True))
        self.assertEqual([i["id"] for i in self.p.page_scans.list("store", light=True)["items"]], [item_id])
        self.assertNotIn(item_id, [i["id"] for i in self.p.page_scans.list("demo", light=True)["items"]])

        # store was never crawled: its first saved scan makes the output its crawl writes, and builds use it.
        self.assertEqual(self.p.build_scans("store")["source"], "setting")
        saved = self.p.page_scans.save(item_id)
        self.assertEqual((saved["status"], saved["saved"]["source"], saved["saved"]["new_page"]),
                         ("saved", "agent/output/crawl/store", True))
        site = json.loads((self.paths.crawl_out / "store" / "site.json").read_text(encoding="utf-8"))
        self.assertEqual([e["url"] for e in site], [other])
        self.assertTrue(list((self.paths.crawl_out / "store" / saved["saved"]["folder"]).rglob("*.scan.json")))
        self.assertEqual(self.p.build_scans("store")["id"], "agent/output/crawl/store")

    def test_a_scan_that_ended_on_another_address_is_not_saved(self):
        item = self.p.page_scans.new_item("demo", "default", URL + "about-us")
        # the page sent the browser to the home page (a redirect, a popup's control that navigates)
        self.cr.write_scan_page(self.p.page_scans.staging(item["id"]) / "page", scan(URL, control("button", "Save")),
                                URL + "about-us", "page", "demo_page", config=self.cfg)
        states = self.p.page_scans.staging(item["id"]) / "page" / "states.json"
        self.p.page_scans.finish_scan_job({"id": "j3", "status": "DONE",
                                           "params": {"staging": str(self.p.page_scans.staging(item["id"]))}})
        self.assertEqual(json.loads(states.read_text(encoding="utf-8"))[0]["url"], URL)
        m = self.p.page_scans.get(item["id"])["match"]
        self.assertEqual((m["redirected_to"], m["kind"]), (URL, "new"))
        with self.assertRaises(ValueError):
            self.p.page_scans.save(item["id"])

    def test_save_waits_for_a_crawl_writing_the_same_output(self):
        item_id = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"))
        job = self.p.store.create_job("crawl", app="demo", title="crawl", command=["x"],
                                      params={"out": self.paths.rel(self.crawl)})
        self.p.store.update_job(job, status="RUNNING")
        with self.assertRaises(RuntimeError):
            self.p.page_scans.save(item_id)

    def test_failed_scan_job(self):
        item = self.p.page_scans.new_item("demo", "default", URL)
        self.p.page_scans.finish_scan_job({"id": "j2", "status": "FAILED",
                                           "params": {"staging": str(self.p.page_scans.staging(item["id"]))}})
        self.assertEqual(self.p.page_scans.get(item["id"])["status"], "failed")

    def test_a_failed_scan_says_why_and_failed_scans_are_cleared(self):
        item = self.p.page_scans.new_item("demo", "default", URL, origin="tab", tab="T1")
        log = self.paths.logs / "scan.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("  connecting to the browser\nTraceback (most recent call last):\n  ...\n"
                       "RuntimeError: tab T1 does not answer the debugging connection (no address): reload it (F5)\n",
                       encoding="utf-8")
        self.p.page_scans.finish_scan_job({"id": "j3", "status": "FAILED", "log_path": str(log),
                                           "params": {"staging": str(self.p.page_scans.staging(item["id"]))}})
        failed = self.p.page_scans.get(item["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("does not answer the debugging connection", failed["error"], "the scan's own reason")
        self.assertEqual(failed["tab"], "T1")
        light = self.p.page_scans.list("demo", light=True)
        self.assertEqual(light["rebuild"], {})
        kept = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"))
        self.assertEqual(self.p.page_scans.clear_failed("demo"), 1)
        self.assertEqual([i["id"] for i in self.p.page_scans.list("demo")["items"]], [kept], "only failed ones go")

    def test_a_note_is_kept_on_the_saved_state(self):
        item_id = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                              control("dialog", "Sign up for 10% off", "div"))
        item = self.p.page_scans._read(item_id)
        item["note"] = "sign-up popup open"
        self.p.page_scans._write(item)
        self.p.page_scans.save(item_id, mode="add_state")
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s.get("note") for s in states], [None, "sign-up popup open"])
        page = self.p.app_data.page("demo", self.p.app_data.source("demo")["id"], "home")
        self.assertEqual([s.get("note") for s in page["states"]], [None, "sign-up popup open"], "the map shows it")

    def test_a_save_whose_crawl_output_went(self):
        item_id = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"))
        self.p.page_scans.save(item_id)
        listed = {i["id"]: i for i in self.p.page_scans.list("demo")["items"]}
        self.assertFalse(listed[item_id]["saved_gone"])
        shutil.rmtree(self.crawl / "home")
        listed = {i["id"]: i for i in self.p.page_scans.list("demo")["items"]}
        self.assertTrue(listed[item_id]["saved_gone"], "the page is no longer in that crawl output")


    def test_saved_scans_move_into_a_new_crawl(self):
        # Saved into the first crawl: a new page (its files move into it), a state of home, a state of the new page.
        other = URL + "other"
        a = staged_item(self.p, self.cr, self.cfg, other, control("button", "Order"))
        self.p.page_scans.save(a)
        b = staged_item(self.p, self.cr, self.cfg, URL, control("button", "Save"), control("link", "Help", "a"),
                        control("dialog", "Sign up for 10% off", "div"))
        self.p.page_scans.save(b, mode="add_state")
        c = staged_item(self.p, self.cr, self.cfg, other, control("button", "Order"), control("dialog", "Gift note", "div"))
        self.p.page_scans.save(c, mode="add_state")
        d = staged_item(self.p, self.cr, self.cfg, other, control("button", "Order"), control("dialog", "Old banner", "div"))
        self.p.page_scans.save(d, mode="add_state")
        old_page = self.crawl / self.p.page_scans._read(a)["saved"]["folder"]
        states = json.loads((old_page / "states.json").read_text(encoding="utf-8"))
        self.assertEqual(len(states), 3)
        helpers.write(old_page / "states.json", states[:2])              # d's state removed there by hand

        # A new crawl into another folder; the first one moved to a backup.
        backup = self.paths.agent / "input" / "crawl_backups" / "demo"
        shutil.move(str(self.crawl), str(backup))
        new = self.paths.crawl_out / "demo"
        report = self.cr.write_scan_page(new / "home-page", scan(URL, control("button", "Save"), control("link", "Help", "a")),
                                         URL, "home-page", "demo_home", screenshot=b"png", config=self.cfg)
        report.update(light=False, page_type="demo_home", coverage={"complete": True})
        helpers.write(new / "home-page" / "crawl_report.json", report)
        helpers.write(new / "site.json", [{"url": URL, "template": "/", "name": "home-page", "folder": "home-page",
                                           "status": "crawled", "page_type": "demo_home", "light": False}])
        self.assertTrue(all(i["saved_gone"] for i in self.p.page_scans.list("demo", "saved")["items"]))

        plan = self.p.page_scans.move_saved("demo", dry=True)            # the old crawl is not where it was
        self.assertTrue(plan["needs_old_folder"])
        self.assertEqual([s["id"] for s in plan["skipped"]], [a])
        self.assertEqual({m["id"]: (m["action"], m["folder"]) for m in plan["moved"]},
                         {b: ("add_state", "home-page"), c: ("new page", "a new page"), d: ("add_state", "a new page")},
                         "without the old crawl nothing says d was removed there")
        plan = self.p.page_scans.move_saved("demo", old_folder=backup, dry=True)
        self.assertEqual([(m["id"], m["action"]) for m in plan["moved"]], [(a, "new page"), (b, "add_state"), (c, "with its page")])
        self.assertEqual([s["id"] for s in plan["skipped"]], [d], "removed from its page there: not added back")
        self.assertEqual(json.loads((new / "site.json").read_text(encoding="utf-8"))[0]["folder"], "home-page", "dry: nothing written")

        done = self.p.page_scans.move_saved("demo", old_folder=backup)
        acts = {m["id"]: m for m in done["moved"]}
        self.assertEqual(acts[a]["action"], "new page")
        self.assertEqual((acts[c]["action"], acts[c]["state"]), ("with its page", 2), "its state came with its page")
        self.assertIn("removed", self.p.page_scans._read(d)["saved"]["removed"])
        self.assertEqual((acts[b]["action"], acts[b]["folder"], acts[b]["state"]), ("add_state", "home-page", 2))
        moved_page = new / acts[a]["folder"]
        self.assertEqual(len(json.loads((moved_page / "states.json").read_text(encoding="utf-8"))), 2, "both states")
        self.assertEqual(len(json.loads((new / "home-page" / "states.json").read_text(encoding="utf-8"))), 2,
                         "the crawled state kept, the capture added")
        self.assertTrue((backup / old_page.name / "states.json").exists(), "the backup is left as it was")
        item = self.p.page_scans._read(b)
        self.assertEqual((item["saved"]["source"], item["saved"]["moved"]), (self.paths.rel(new).replace("\\", "/"), True))
        self.assertEqual(item["saved_before"][0]["folder"], "home")
        self.assertFalse(any(i["saved_gone"] for i in self.p.page_scans.list("demo", "saved")["items"]
                             if not i["saved"].get("removed")), "only d, kept out on purpose, stays where it was")
        self.assertIn("buy", self.p.page_scans.pending_rebuilds("demo"), "home's test flagged again")
        self.assertEqual(self.p.page_scans.move_saved("demo")["moved"], [], "nothing left to move")


class JobCommandTests(unittest.TestCase):
    def test_scan_recrawl_and_record_commands(self):
        with helpers.temp_repo() as paths:
            cr, crawl, cfg = make_repo(paths)
            p = Platform(paths, start_threads=False)
            p.runner.submit = lambda kind, argv, **kw: p.store.create_job(kind, title=kw.get("title"),
                                                                          command=[str(a) for a in argv],
                                                                          params=kw.get("params"))
            try:
                with self.assertRaises(ValueError):
                    p.submit("scan", {"app": "demo", "url": "https://elsewhere.example.org/"})
                with self.assertRaises(ValueError):
                    p.submit("scan", {"app": "demo", "url": "not a url"})
                job = p.store.get_job(p.submit("scan", {"app": "demo", "url": URL + "about"})[0])
                self.assertEqual(job["kind"], "scan")
                self.assertIn("--scan-only", job["command"])
                staging = Path(job["params"]["staging"]).name
                self.assertEqual(p.page_scans._read(staging)["status"], "scanning")

                job = p.store.get_job(p.submit("recrawl", {"app": "demo", "url": URL, "depth": 1})[0])
                self.assertEqual((job["kind"], job["params"]["mode"]), ("crawl", "url"))
                cmd = job["command"]
                self.assertEqual(cmd[cmd.index("--out") + 1], str(crawl))
                self.assertEqual(cmd[cmd.index("--depth") + 1], "1")
                with self.assertRaises(ValueError):
                    p.submit("recrawl", {"app": "demo", "url": URL, "depth": 9})

                job = p.store.get_job(p.submit("record", {"app": "demo", "scenario": "TC 1 Buy"})[0])
                self.assertEqual(job["kind"], "record")
                cmd = job["command"]
                self.assertTrue(cmd[1].endswith("page_recorder.py"))
                self.assertEqual(cmd[2], URL, "the environment's start URL")
                self.assertTrue(cmd[cmd.index("--out") + 1].endswith(str(Path("input") / "Recording")))
                with self.assertRaises(ValueError):
                    p.submit("record", {"app": "demo", "scenario": "bad/name"})
            finally:
                p.close()

    def test_a_tab_open_in_chrome_is_scanned_by_its_id(self):
        import types
        with helpers.temp_repo() as paths:
            make_repo(paths)
            p = Platform(paths, start_threads=False)
            p.runner.submit = lambda kind, argv, **kw: p.store.create_job(kind, title=kw.get("title"),
                                                                          command=[str(a) for a in argv],
                                                                          params=kw.get("params"))
            open_tabs = [{"id": "AB12", "title": "Payment", "url": "https://pay.elsewhere.example/step"}]
            started, new_tabs = [], []
            fake = types.SimpleNamespace(
                list_tabs=lambda port: open_tabs,
                new_tab=lambda port, url=None: new_tabs.append((port, url)) or "NEW1",
                open_browser=lambda profile, port, url: started.append((profile, port, url)) or {"browser": "chrome"})
            p.page_scans.tab_scanner = lambda: fake
            try:
                state = p.page_scans.tabs()
                self.assertEqual((state["open"], state["port"], len(state["tabs"])), (True, 9222, 1))
                self.assertFalse(p.page_scans.open_browser("demo")["started"], "one is open already")
                self.assertEqual(new_tabs, [(9222, None)], "open already: a new empty tab there")

                job = p.store.get_job(p.submit("scan", {"app": "demo", "tab": "AB12"})[0])
                cmd = job["command"]
                self.assertTrue(cmd[1].endswith("tab_scanner.py"))
                self.assertEqual((cmd[cmd.index("--scan") + 1], cmd[cmd.index("--port") + 1]), ("AB12", "9222"))
                item = p.page_scans._read(Path(job["params"]["staging"]).name)
                self.assertEqual((item["origin"], item["url"], item["title"]), ("tab", open_tabs[0]["url"], "Payment"),
                                 "any address: the tab is scanned as it is")
                self.assertEqual(Path(cmd[cmd.index("--out") + 1]), p.page_scans.staging(item["id"]) / "page")
                job = p.store.get_job(p.submit("scan", {"app": "demo", "tab": "AB12", "note": "  payment step  "})[0])
                item = p.page_scans._read(Path(job["params"]["staging"]).name)
                self.assertEqual((item["tab"], item["note"]), ("AB12", "payment step"))
                with self.assertRaises(ValueError):
                    p.submit("scan", {"app": "demo", "tab": "AB12", "note": 5})

                with self.assertRaisesRegex(ValueError, "not open any more"):
                    p.submit("scan", {"app": "demo", "tab": "GONE"})
                with self.assertRaises(ValueError):
                    p.submit("scan", {"app": "demo", "tab": "bad id!"})

                fake.list_tabs = lambda port: None
                self.assertTrue(p.page_scans.open_browser("demo")["started"])
                self.assertEqual(started[0][1:], (9222, None), "an empty tab, not the application's start page")
                self.assertEqual(started[0][0], paths.data / "scan_browser" / "demo")
            finally:
                p.close()


class RecordingTests(unittest.TestCase):
    def test_finish_job_imports_scans_and_lists_the_journey(self):
        with helpers.temp_repo() as paths:
            cr, crawl, cfg = make_repo(paths)
            p = Platform(paths, start_threads=False)
            try:
                session = p.recordings.new_session()
                cr.write_scan_page(session / "scans" / "01-home", scan(URL, control("button", "Save")), URL,
                                   "home", "demo_home", config=cfg, source="recording")
                cr.write_scan_page(session / "scans" / "03-bag", scan(URL + "bag", control("button", "Pay")), URL + "bag",
                                   "bag", "demo_bag", config=cfg, source="recording")
                cr.write_scan_page(session / "scans" / "04-away", scan("https://pay.example/", control("button", "Pay")),
                                   "https://pay.example/", "away", "demo_away", config=cfg, source="recording")
                helpers.write(session / "scans" / "scans.json", {"scans": [
                    {"folder": "01-home", "url": URL}, {"folder": "02-cart", "url": URL + "cart", "error": "timeout"},
                    {"folder": "03-bag", "url": URL + "bag"}, {"folder": "04-away", "url": "https://pay.example/"}]})
                rec_dir = paths.agent / "input" / "Recording"
                recording = {"version": 1, "tool": "recorder",
                             "meta": {"scenario": "TC 1", "description": "Buy boots", "recordedAt": "2026-10-09T10:00:00Z",
                                      "recordedWith": "page_recorder.py"},
                             "events": [
                                 {"seq": 1, "type": "goto", "url": URL, "tabId": 1},
                                 {"seq": 2, "type": "click", "url": URL, "tabId": 1,
                                  "element": {"tag": "a", "role": "link", "accessibleName": "Cart",
                                              "selectors": [{"selector": "#cart", "kind": "id", "unique": True}]}},
                                 {"seq": 3, "type": "click", "url": URL + "cart", "tabId": 1,
                                  "element": {"tag": "button", "role": "button", "accessibleName": "Checkout",
                                              "selectors": [{"selector": "#go", "kind": "id", "unique": True}]}}]}
                helpers.write(rec_dir / "tc-1_20261009-100000.recording.json", recording)
                log = paths.logs / "rec.log"
                log.write_text(f"saved {rec_dir / 'tc-1_20261009-100000.recording.json'}: 3 events, 2 actions, "
                               "1 page scans\n", encoding="utf-8")
                job = {"id": "r1", "kind": "record", "status": "DONE", "log_path": str(log),
                       "params": {"app": "demo", "env": "default", "scenario": "TC 1",
                                  "session": paths.rel(session)}}
                summary = p.recordings.finish_job(job)
                self.assertEqual((summary["events"], summary["actions"], summary["page_scans"]), (3, 2, 3))
                self.assertEqual(summary["scans_failed"], [{"url": URL + "cart", "error": "timeout"}])
                # The page demo has not got is saved as a new page; the crawled page and another site's wait.
                self.assertEqual(summary["page_scans_saved"], 1)
                self.assertEqual([(l["url"], l["why"]) for l in summary["page_scans_left"]],
                                 [(URL, "demo has this page (home): replace it or add a state"),
                                  ("https://pay.example/", "pay.example is not on demo's domains")])
                site = json.loads((crawl / "site.json").read_text(encoding="utf-8"))
                self.assertIn(URL + "bag", [e["url"] for e in site])
                items = p.page_scans.list("demo")["items"]
                self.assertEqual([(i["origin"], i["status"], i["match"]["kind"]) for i in items
                                  if i["url"] == URL], [("recording", "pending", "known")])

                listed = p.recordings.list("demo")
                row = listed["recordings"][0]
                self.assertEqual((row["scenario"], row["actions"], row["with"]), ("TC 1", 2, "platform"))
                self.assertEqual(row["journey"]["name"], "buy_boots")
                self.assertTrue(row["journey"]["checkpoints"], "the cart page is a checkpoint")

                with self.assertRaises(ValueError):
                    p.recordings.stop({"kind": "record", "status": "DONE", "params": {}})
                p.recordings.stop({"kind": "record", "status": "RUNNING", "params": {"session": paths.rel(session)}})
                self.assertTrue((session / "stop").exists())
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
