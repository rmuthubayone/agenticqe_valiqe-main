"""
Recorder (4.3.7): a recording's journey step by step - fragile steps, the
values it types and what replaces them, the environment variables its
secrets come from, a journey reaching only its start page, the last crawl
of its checkpoints - a try of the journey (its plan and its result), and a
recording session's page scans in the scan inbox. The pipeline's own src
is copied into the test repo (the crawler and recording_reader read it).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p "test_recorder.py" -v
"""

import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip.api import Platform
from qeip.config import read_json, write_json

SITE = "https://demo.example.com"
TAB = 3
PLACE = "#form > div:nth-of-type(2) > div:nth-of-type(1)"


def event(seq, action, url="/", **fields):
    full = SITE + url
    return {"seq": seq, "type": action, "url": full, "tabId": TAB, "frame": {"top": True, "url": full}, **fields}


def el(selector, kind="css", unique=True, **fields):
    return {"selectors": [{"kind": kind, "selector": selector, "unique": unique}], **fields}


def recording(*events, description="Buy boots", scenario="TC1"):
    return {"version": 1, "tool": "recorder",
            "meta": {"app": "demo", "scenario": scenario, "description": description, "recordedAt": "2026-10-26T10:00:00Z"},
            "events": [event(1, "goto")] + list(events), "screenshots": []}


BUY = recording(
    event(2, "fill", element=el("#email", tag="input", attributes={"type": "email"}), value="me@person.example"),
    event(3, "fill", element=el("#pw", tag="input", name="password", attributes={"type": "password", "name": "password"}),
          value=None, masked=True),
    # Only its place on the page names this one (an address: no name to use).
    event(4, "click", element={"selectors": [{"kind": "css-path", "selector": PLACE, "unique": True},
                                             {"kind": "class", "selector": "div.address", "unique": False}],
                               "cssPath": PLACE, "tag": "div", "text": "1 Main St 04462"}),
    event(5, "click", element=el("#bag", tag="a", role="link")),
    event(6, "click", "/bag", element=el("#checkout", tag="button", role="button")),
    event(7, "click", "/checkout", element=el("#note", tag="div")))

AT_HOME = recording(
    event(2, "click", element=el("#open-signup", tag="button", role="button")),
    event(3, "fill", element=el("#first", tag="input"), value="Ann"),
    event(4, "click", element=el("#join", tag="button", role="button")),
    description="Sign up", scenario="TC2")


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        real = Path(__file__).resolve().parents[2] / "src"
        shutil.copytree(real, self.paths.src, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        raw = read_json(self.paths.crawl_configs / "demo.json")
        raw.pop("identities", None)
        self.folder = self.paths.agent / "input" / "Recording"
        raw["journey_values"] = {"me@person.example": "qa+${unique}@demo.example.com"}
        write_json(self.paths.crawl_configs / "demo.json", raw)
        write_json(self.folder / "buy.recording.json", BUY)
        write_json(self.folder / "home.recording.json", AT_HOME)
        (self.folder / "Archive").mkdir(parents=True, exist_ok=True)
        write_json(self.folder / "Archive" / "old.recording.json", recording(description="Old one"))
        self.p = Platform(self.paths, start_threads=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_the_list_names_each_journey_as_the_crawler_does(self):
        # The crawler reads the same folder (named in the config): its config has the journeys already.
        raw = read_json(self.paths.crawl_configs / "demo.json")
        raw["recordings"] = str(self.folder)
        write_json(self.paths.crawl_configs / "demo.json", raw)
        d = self.p.recordings.list("demo")
        rows = {r["file"]: r for r in d["recordings"]}
        self.assertEqual(set(rows), {"buy.recording.json", "home.recording.json"}, "an archived one is not read")
        config = self.p.page_scans.config("demo", "default")
        pages = {pg["journey"]["name"] for pg in config["pages"] if pg.get("journey")}
        self.assertEqual({rows[f]["journey"]["name"] for f in rows}, pages,
                         "Crawl journey and Try name the crawler's pages (its name from the description)")
        buy = rows["buy.recording.json"]["journey"]
        self.assertEqual((buy["name"], buy["fragile_steps"], buy["env_missing"], buy["start_page_only"]),
                         ("buy_boots", 1, ["DEMO_PASSWORD"], False))
        self.assertTrue(rows["home.recording.json"]["journey"]["start_page_only"], "its only checkpoint is its start page")

    def test_what_a_try_warns_about(self):
        j = {r["file"]: r for r in self.p.recordings.list("demo")["recordings"]}["buy.recording.json"]["journey"]
        self.assertEqual(j["personal_unreplaced"], [], "the email has a replacement (journey_values)")
        steps = self.p.recordings.detail("demo", "default", "buy.recording.json")["journey"]["steps"]
        self.assertEqual(j["env_missing_step"], next(s["n"] for s in steps if "${env:DEMO_PASSWORD}" in str(s.get("value"))))
        raw = read_json(self.paths.crawl_configs / "demo.json")
        raw.pop("journey_values")
        write_json(self.paths.crawl_configs / "demo.json", raw)
        j = {r["file"]: r for r in self.p.recordings.list("demo")["recordings"]}["buy.recording.json"]["journey"]
        self.assertEqual(j["personal_unreplaced"], ["me@person.example"], "typed as recorded: a try warns first")
        with mock.patch.dict(os.environ, {"DEMO_PASSWORD": "x"}):
            j = {r["file"]: r for r in self.p.recordings.list("demo")["recordings"]}["buy.recording.json"]["journey"]
        self.assertEqual((j["env_missing"], j["env_missing_step"]), ([], None))

    def test_a_recordings_detail(self):
        with mock.patch.dict(os.environ, {"DEMO_PASSWORD": "not shown"}):
            d = self.p.recordings.detail("demo", "default", "buy.recording.json")
        j = d["journey"]
        kinds = [(s["n"], s["kind"]) for s in j["steps"]]
        self.assertIn((4, "click"), kinds)
        fragile = [s for s in j["steps"] if s.get("fragile")]
        self.assertEqual([s["target"] for s in fragile], [PLACE])
        values = {v["value"]: v for v in j["values"]}
        self.assertEqual(values["me@person.example"]["looks_like"], "email")
        self.assertEqual(values["me@person.example"]["replaced_by"], "qa+${unique}@demo.example.com")
        self.assertEqual(j["env_vars"], [{"name": "DEMO_PASSWORD", "set": True, "steps": [3]}])
        self.assertNotIn("not shown", str(d), "an environment variable's value never")
        self.assertEqual(j["env_missing"], [], "set: nothing missing")
        with self.assertRaises(KeyError):
            self.p.recordings.detail("demo", "default", "old.recording.json")

    def test_a_recording_on_another_site_becomes_a_test_case(self):
        # Made with demo's Recorder on a back office no crawl config names: listed, no journey, a test case draft.
        other = {"version": 1, "meta": {"app": "demo", "scenario": "Store order", "description": "Order in the store"},
                 "events": [{"seq": 1, "type": "goto", "url": "https://store.example/home", "tabId": 1,
                             "frame": {"top": True}},
                            {"seq": 2, "type": "click", "url": "https://store.example/home", "tabId": 1,
                             "frame": {"top": True}, "element": {"tag": "button", "role": "button",
                                                                 "accessibleName": "Add To Cart"}}]}
        write_json(self.folder / "store.recording.json", other)
        rows = {r["file"]: r for r in self.p.recordings.list("demo")["recordings"]}
        self.assertEqual((rows["store.recording.json"]["on_site"], rows["store.recording.json"]["start_host"],
                          rows["store.recording.json"]["journey"]), (False, "store.example", None))
        self.assertTrue(rows["buy.recording.json"]["on_site"])
        detail = self.p.recordings.detail("demo", "default", "store.recording.json")
        self.assertEqual((detail["journey"], detail["on_site"]), (None, False))
        draft = self.p.recordings.test_case_draft("demo", "default", "store.recording.json")
        self.assertEqual(draft["name"], "Store_order")
        self.assertEqual(draft["test_case"]["steps"], ['Open "https://store.example/home"',
                                                       'Click on the "Add To Cart" button'])
        buy = self.p.recordings.test_case_draft("demo", "default", "buy.recording.json")
        self.assertEqual(buy["secrets"][0]["field"], "password")
        self.assertNotIn("${env:", repr(buy["test_case"]), "a secret: no value, not even its variable")
        created = self.p.test_cases.create(draft["name"], draft["test_case"])
        self.assertEqual(created["steps"], draft["test_case"]["steps"], "saved as the pipeline's format")
        with self.assertRaises(KeyError):
            self.p.recordings.test_case_draft("demo", "default", "nothing.recording.json")
        self.assertIsNone(rows["store.recording.json"]["site_app"], "no application has store.example yet")
        scan = self.p.page_scans.new_item("demo", "default", "https://store.example/home", origin="recording",
                                          recording="store.recording.json")
        self.p.page_scans._write({**scan, "status": "pending"})
        self.p.apps.create("store", "https://store.example/")
        self.assertEqual(self.p.recordings.detail("demo", "default", "store.recording.json")["site_app"], "store")
        result = self.p.recordings.move("demo", "default", "store.recording.json", "store")
        self.assertEqual((result["to"], result["scans"], result["saved"]), ("store", [scan["id"]], []),
                         "a scan with no page written is not saved")
        self.assertEqual([l["id"] for l in result["left"]], [scan["id"]])
        self.assertNotIn("store.recording.json", {r["file"] for r in self.p.recordings.list("demo")["recordings"]})
        mine = {r["file"]: r for r in self.p.recordings.list("store")["recordings"]}["store.recording.json"]
        self.assertTrue(mine["on_site"], "on store's domains: a journey of store's now")
        self.assertEqual(self.p.page_scans.get(scan["id"])["app"], "store")
        with self.assertRaises(ValueError):
            self.p.recordings.move("demo", "default", "buy.recording.json", "store")   # demo's own

    def test_the_last_crawl_of_its_checkpoints(self):
        write_json(self.paths.crawl_out / "demo" / "site.json", [
            {"page": "buy_boots_bag", "folder": "buy_boots_bag", "status": "crawled", "url": SITE + "/bag"},
            {"page": "buy_boots_checkout", "folder": "buy_boots_checkout", "status": "failed",
             "reason": "RestoreError: journey buy_boots broke at step 7 click #checkout: timeout"}])
        j = self.p.recordings.detail("demo", "default", "buy.recording.json")["journey"]
        self.assertEqual(j["last_crawl"]["bag"]["status"], "crawled")
        self.assertIn("broke at step 7", j["last_crawl"]["checkout"]["reason"])

    def test_try_a_journey(self):
        ids = self.p.submit_journey_try("demo", "default", "buy_boots")
        job = self.p.store.get_job(ids)
        self.assertEqual(job["kind"], "journey_try")
        params = job["params"]
        plan = read_json(self.paths.resolve(params["folder"]) / "plan.json")
        self.assertEqual(plan["urls"], [{"url": SITE + "/", "page": "buy_boots_checkout",
                                         "reach": {"journey_page": "buy_boots_checkout"}}], "its last checkpoint")
        self.assertEqual((plan["workers"], plan["setup"]), (1, True))
        self.assertEqual(params["steps"], [[n, cp] for n, cp in plan["checkpoints"]])
        cps = [cp for _, cp in params["steps"]]
        # A checkpoint before the step needing a secret (the journey gives the pages before it without it).
        self.assertEqual(cps, ["home", "bag", "checkout"])
        # The last checkpoint's steps broke: the ones before it were reached.
        broke = params["steps"][2][0] - 1
        write_json(self.paths.resolve(params["folder"]) / "results.json", {
            "setup": {"seconds": 3}, "pages": [{"page": "buy_boots_checkout", "reached": True, "seconds": 9,
                                                "error": f"not reached: journey buy_boots broke at step {broke} click #checkout: timeout"}]})
        summary = self.p.recordings.finish_try(job)
        self.assertEqual((summary["reached"], summary["broke_at_step"], summary["checkpoints_reached"]),
                         (False, broke, ["home", "bag"]))
        row = {r["file"]: r for r in self.p.recordings.list("demo")["recordings"]}["buy.recording.json"]
        self.assertEqual(row["journey"]["last_try"]["broke_at_step"], broke)
        with self.assertRaises(ValueError):
            self.p.submit_journey_try("demo", "default", "no_such_journey")

    def test_a_try_with_every_step_done(self):
        job = self.p.store.get_job(self.p.submit_journey_try("demo", "default", "buy_boots"))
        write_json(self.paths.resolve(job["params"]["folder"]) / "results.json", {
            "setup": {"seconds": 3}, "pages": [{"page": "buy_boots_checkout", "reached": True, "seconds": 9}]})
        summary = self.p.recordings.finish_try(job)
        self.assertEqual((summary["reached"], summary["checkpoints_reached"]), (True, ["home", "bag", "checkout"]))

    def test_a_recording_sessions_page_scans(self):
        for n, job in enumerate(["J1", "J1", "J2"]):
            item = self.p.page_scans.new_item("demo", "default", f"{SITE}/p{n}", origin="recording", job=job)
            item["status"] = "saved"
            self.p.page_scans._write(item)
        self.assertEqual(len(self.p.page_scans.list("demo", job="J1")["items"]), 2)
        self.assertEqual(len(self.p.page_scans.list("demo")["items"]), 3)


if __name__ == "__main__":
    unittest.main()
