"""UX-32: the Scenario Builder's page adds, changes and removes the scenario's branches and loops (its flow blocks),
next to the steps' own run rules; they are saved through the server's own check and the version-checked save.

Server round trips use a temporary VALIQE server of their own (a free port) and a temporary scenario folder; the page
tests drive it in a real browser.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_editor_blocks -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_playwright as pw  # noqa: E402
from test_scenario_editor_kinds import make_server  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

IF = {"if": {"value": "{{a.Status}}", "is": "equals", "to": "ok"}, "then": ["b"], "else": ["c"]}
WHILE = {"while": {"value": "{{a.Status}}", "is": "equals", "to": "wait"}, "repeat": ["b", "c"], "max_rounds": 4}
TIMES = {"repeat": ["b"], "times": 3}
STEPS = [{"id": i, "wait": 1} for i in "abc"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-blocks-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fw_root = pw.make_playwright(self.tmp)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(fw_root)}}}))
        for folder in ("Scenarios", "Test Data", "Results"):
            (self.tmp / folder).mkdir(exist_ok=True)
        repo = helpers.temp_repo()
        self.repo = repo.__enter__().repo
        self.addCleanup(repo.__exit__, None, None, None)
        self.base, _ = make_server(self, self.tmp)
        self.file = self.tmp / "Scenarios" / "Blocks.json"
        self.write({"name": "Blocks", "steps": STEPS})

    def write(self, content):
        self.file.write_text(json.dumps(content), encoding="utf-8")

    def disk(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def call(self, method, path, body=None):
        request = urllib.request.Request(self.base + path, method=method, headers={"Content-Type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")


class ServerRoundTrip(Base):
    def put(self, **parts):
        status, current = self.call("GET", "/api/e2e/scenarios/Blocks")
        body = {k: current[k] for k in ("name", "description", "items")}
        return self.call("PUT", "/api/e2e/scenarios/Blocks", {"scenario": {**body, **parts}, "updated": current["updated"]})

    def test_each_kind_of_block_is_saved_and_read_back(self):
        for block in (IF, WHILE, TIMES):
            status, answer = self.put(flow=[block])
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.disk()["flow"], [block])
            self.assertEqual(self.call("GET", "/api/e2e/scenarios/Blocks")[1]["flow"], [block])

    def test_blocks_are_changed_and_the_last_one_removed(self):
        self.assertEqual(self.put(flow=[IF, {"repeat": ["a"], "times": 2}])[0], 200)
        self.assertEqual(self.put(flow=[TIMES])[0], 200)
        self.assertEqual(self.disk()["flow"], [TIMES])
        self.assertEqual(self.put(flow=[])[0], 200)
        self.assertNotIn("flow", self.disk(), "sent empty: the blocks are gone")

    def test_a_save_that_does_not_mention_the_blocks_keeps_them(self):
        self.assertEqual(self.put(flow=[WHILE])[0], 200)
        self.assertEqual(self.put(description="changed")[0], 200)
        self.assertEqual(self.disk()["flow"], [WHILE])

    def test_a_block_the_server_does_not_accept_is_refused_with_its_message_and_nothing_is_changed(self):
        self.assertEqual(self.put(flow=[TIMES])[0], 200)
        bad = {
            "a field of a newer version": {**TIMES, "note": "x"},
            "a step that is not there": {**TIMES, "repeat": ["zzz"]},
            "no rounds": {**TIMES, "times": 0},
            "text for rounds": {**TIMES, "times": "3"},
            "a condition with no value": {"if": {"is": "equals"}, "then": ["a"]},
            "no steps": {"if": {"value": "x", "is": "equals", "to": "1"}, "then": []},
            "steps apart in a loop": {**TIMES, "repeat": ["a", "c"]},
            "not an object": "if",
        }
        for what, block in bad.items():
            status, answer = self.put(flow=[block])
            self.assertEqual(status, 422, what)
            self.assertIn("branches and loops", json.dumps(answer), what)
            self.assertEqual(self.disk()["flow"], [TIMES], what)
        self.assertEqual(self.put(flow="if")[0], 422, "not a list")

    def test_the_version_check_still_refuses_a_save_made_on_an_older_copy(self):
        status, current = self.call("GET", "/api/e2e/scenarios/Blocks")
        os.utime(self.file, (current["updated"] + 5, current["updated"] + 5))
        body = {k: current[k] for k in ("name", "description", "items")}
        status, answer = self.call("PUT", "/api/e2e/scenarios/Blocks",
                                   {"scenario": {**body, "flow": [TIMES]}, "updated": current["updated"]})
        self.assertEqual(status, 409)
        self.assertNotIn("flow", self.disk())

    def test_a_malformed_block_in_the_file_still_opens_and_is_said_when_saved_not_saved_over_silently(self):
        self.write({"name": "Blocks", "steps": STEPS, "flow": "not a list"})
        self.assertEqual(self.call("GET", "/api/e2e/scenarios/Blocks")[0], 200)
        self.assertEqual(self.put(description="x")[0], 422)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class BlocksOnThePage(Base):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def open(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(f"{self.base}/#/asb/scenario/Blocks/steps")
        page.wait_for_selector("[data-block-add]", timeout=20000)
        return page

    def save(self, page):
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('[data-save]').disabled")

    def test_a_branch_is_added_changed_to_loops_and_removed_with_labels_and_saved(self):
        page = self.open()
        page.locator("[data-block-add]").click()
        block = page.locator('[data-block="0"]')
        block.get_by_label("Value").fill("{{a.Status}}")
        block.get_by_label("To", exact=True).fill("ok")
        block.get_by_label("Step 3", exact=False).first.check()          # the "then" list
        self.assertEqual(page.locator('[data-block="0"] fieldset').count(), 2)
        self.save(page)
        self.assertEqual(self.disk()["flow"], [{"if": {"value": "{{a.Status}}", "is": "equals", "to": "ok"}, "then": ["a", "c"]}])
        self.assertIn("Runs only when", page.locator("[data-flow]").first.inner_text())
        # a loop with rounds (a loop repeats steps one after the other: the steps stay as chosen); the focus stays where typed
        block.get_by_label("Step 3").first.uncheck()
        block.get_by_label("Block 1 is").select_option("while")
        block = page.locator('[data-block="0"]')
        block.get_by_label("At most (rounds)").fill("7")
        block.get_by_label("At most (rounds)").dispatch_event("change")
        self.assertEqual(page.evaluate("() => document.activeElement.getAttribute('data-bf')"), "0:rounds")
        self.save(page)
        saved = self.disk()["flow"][0]
        self.assertEqual((saved["while"]["value"], saved["max_rounds"], saved["repeat"]), ("{{a.Status}}", 7, ["a"]))
        self.assertNotIn("if", saved)
        block = page.locator('[data-block="0"]')
        block.get_by_label("Block 1 is").select_option("times")
        page.locator('[data-block="0"]').get_by_label("Times", exact=True).fill("3")
        page.locator('[data-block="0"]').get_by_label("Times", exact=True).dispatch_event("change")
        self.save(page)
        self.assertEqual(self.disk()["flow"], [{"repeat": ["a"], "times": 3}])
        page.get_by_role("button", name="Remove block 1").click()
        self.save(page)
        self.assertNotIn("flow", self.disk())

    def test_a_block_the_server_refuses_is_said_and_a_field_of_a_newer_version_travels_with_it(self):
        self.write({"name": "Blocks", "steps": STEPS, "flow": [{**TIMES, "note": "x"}]})
        page = self.open()
        sent = []
        page.on("request", lambda r: sent.append(r.post_data) if r.method == "PUT" else None)
        page.locator('[data-block="0"]').get_by_label("Times", exact=True).fill("5")
        page.locator('[data-block="0"]').get_by_label("Times", exact=True).dispatch_event("change")
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('#toasts').innerText.includes('branches and loops')")
        self.assertEqual(json.loads(sent[0])["scenario"]["flow"], [{**TIMES, "times": 5, "note": "x"}])
        self.assertEqual(self.disk()["flow"], [{**TIMES, "note": "x"}], "refused: the file is as it was")

    def test_a_complex_condition_is_kept_and_a_step_rule_saves_with_the_blocks(self):
        both = {"if": {"all": [{"value": "x", "is": "equals", "to": "1"}, {"value": "y", "is": "equals", "to": "2"}]}, "then": ["b"]}
        self.write({"name": "Blocks", "steps": STEPS, "flow": [both]})
        page = self.open()
        self.assertIn("several", page.locator('[data-block="0"]').inner_text())
        page.locator('[data-block="0"]').get_by_label("Step 3").first.check()
        self.save(page)
        flow = self.disk()["flow"][0]
        self.assertEqual(flow["if"], both["if"])
        self.assertEqual(flow["then"], ["b", "c"])

    def test_the_version_check_refuses_a_page_save_after_the_scenario_changed_elsewhere(self):
        page = self.open()
        page.locator("[data-block-add]").click()
        later = self.file.stat().st_mtime + 10
        os.utime(self.file, (later, later))
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('#toasts').innerText.includes('changed elsewhere')")
        self.assertNotIn("flow", self.disk())


if __name__ == "__main__":
    unittest.main()
