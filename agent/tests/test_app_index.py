"""
Tests of the application index (app_index.py): the same element records
as the scans give, an exhaustive word search (no state that shows a
step's evidence is ever left out), the same routes with and without it,
and updates that read again only the pages that changed.

    python -m unittest discover -s agent\\tests -p "test_app_index.py"
"""

import json
import os
import sys
import time
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import app_index  # noqa: E402
import crawl_scans  # noqa: E402
import test_data  # noqa: E402
from test_crawl_scans import TestRouteOnSavedCrawl  # noqa: E402


def element(key, tag, label, href=None, attributes=None, classes=None, parent=None):
    return (key, tag, label, href, dict(attributes or {}, **({"class": " ".join(classes)} if classes else {})))


class IndexTestCase(unittest.TestCase):
    """A saved crawl (written as TestRouteOnSavedCrawl writes it) and its index."""

    page = TestRouteOnSavedCrawl.page

    def setUp(self):
        import tempfile
        from pathlib import Path
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "crawl"
        app_index.forget()
        crawl_scans._texts.clear()

    def tearDown(self):
        app_index.forget()
        crawl_scans._texts.clear()
        os.environ.pop(crawl_scans.INDEX_SWITCH, None)
        self._tmp.cleanup()

    def portal(self):
        tile = {"class": "widget-tile"}
        self.page("home", "http://x/", [
            ([element("search", "input", "Enter Keyword or Item No.", attributes={"placeholder": "Search"}),
              element("pouch", "a", "View Pouch & Approval", "/tray"),
              element("rate", "span", "$36.00"),
              element("team", "a", "Team's Quarterly Memos", "/team")], None),
            ([element("country", "select", "United States (English)"),
              element("save", "a", "Save & Continue", "http://x/")], "t1"),
        ], [{"id": "t1", "from_state": "s1", "to_state": "s2", "status": "ok",
             "action": {"type": "click", "element_key": "search", "name": "Enter Keyword or Item No."}}])
        self.page("listing", "http://x/memos", [
            ([element(f"tile{i}", "a", name, f"/p/{i}", tile) for i, name in
              enumerate(["Canyon Memo", "Terrain Memo", "Vented Outdoor Work Memo"])]
             + [element("sort", "button", "Sort by rate")], None),
        ])
        self.page("widget", "http://x/p/2", [
            ([element("size7", "button", "7 K", attributes={"class": "size-button"}),
              element("size8", "button", "1 K", attributes={"class": "size-button"}),
              element("add", "button", "Add to Pouch")], None),
        ])
        return app_index.open_index(self.out, keep=True)        # the crawler keeps its index file

    def states(self):
        os.environ[crawl_scans.INDEX_SWITCH] = "0"
        try:
            pages = crawl_scans.load_crawl(self.out)
        finally:
            os.environ.pop(crawl_scans.INDEX_SWITCH, None)
        return [state for page in pages for state in page["states"]]


class TestSimilarItems(unittest.TestCase):

    @staticmethod
    def button(key, text, region):
        return {"key": key, "element": {
            "tag": "button", "role": "button", "accessibleName": text, "text": text, "classes": ["btn", "btn--primary"],
            "parent": {"tag": "div", "classes": ["form__actions"]}, "grandparent": {"tag": "form", "classes": ["form"]},
            "section": {"role": "region", "label": region, "heading": region}}}

    @staticmethod
    def tile(key, name):
        return {"key": key, "element": {
            "tag": "a", "role": "link", "accessibleName": name, "text": name, "classes": ["tile"],
            "parent": {"tag": "li", "classes": ["grid__item"]}, "grandparent": {"tag": "ul", "classes": ["grid"]},
            "section": {"role": "main", "label": "Widgets", "heading": name}}}

    def test_one_form_button_in_each_section_is_not_a_list(self):
        records = app_index.scan_records([self.button("a", "Save changes", "Change settings"),
                                          self.button("b", "Update limits", "Transaction limits"),
                                          self.button("c", "Update status", "Status")])
        self.assertEqual([r["similar"] for r in records], [1, 1, 1])
        config = {"min_repeated_items": 3, "chrome_words": set()}
        data, why = crawl_scans.crawl_decision(records[0], config)
        self.assertFalse(data, why)

    def test_tiles_of_one_list_are_similar_whatever_their_own_titles(self):
        records = app_index.scan_records([self.tile(k, n) for k, n in (("a", "Canyon Memo"), ("b", "Ridge Memo"),
                                                                       ("c", "Trail Memo"))])
        self.assertEqual([r["similar"] for r in records], [3, 3, 3])
        data, why = crawl_scans.crawl_decision(records[0], {"min_repeated_items": 3, "chrome_words": set()})
        self.assertTrue(data, why)


class TestRecords(IndexTestCase):

    def test_records_are_those_the_scans_give(self):
        index = self.portal()
        for state in self.states():
            crawl_scans._texts.clear()
            from_scan = crawl_scans.state_texts(state)
            self.assertEqual(index.elements(state["scan"], state["url"]), from_scan, state["scan"])
        self.assertEqual(index.info()["pages"], 3)
        self.assertTrue(index.path.exists())

    def test_pages_and_states_from_the_index(self):
        self.portal()
        with_index = crawl_scans.load_crawl(self.out)
        without = self.states()
        self.assertEqual([s["scan"] for p in with_index for s in p["states"]], [s["scan"] for s in without])
        home = next(p for p in with_index if p["name"] == "home")
        self.assertEqual(home["transitions"][0]["id"], "t1")        # read when first needed
        self.assertTrue(all(s.get("index") for p in with_index for s in p["states"]))


class TestExhaustiveSearch(IndexTestCase):
    """may_show names every scan that shows the evidence (and may name more)."""

    PHRASES = ["enter keyword", "nter keyword or it", "view pouch & approval", "pouch &", "& approval", "$36.00",
               "36.0", "team's", "eam", "s quarterly", "united states (english)", "save & continue", "1 k",
               "canyon", "weekly memo", "memo", "no such words", "(english)", "."]

    def assert_exhaustive(self, index, states, evidence):
        possible = index.may_show(evidence)
        for state in states:
            crawl_scans._texts.clear()
            plain = {k: v for k, v in state.items() if k != "index"}
            if crawl_scans.shows(plain, evidence):
                self.assertTrue(possible is None or index.key(state["scan"]) in possible,
                                f"{evidence} is shown by {state['scan']} but the index leaves it out")
        return possible

    def evidence(self, action="CLICK", quoted=(), value="", target=(), data=None):
        return {"action": action, "quoted": list(quoted), "value": value, "target": set(target), "data": data}

    def test_quoted_phrases(self):
        index = self.portal()
        states = self.states()
        for phrase in self.PHRASES:
            self.assert_exhaustive(index, states, self.evidence(quoted=[phrase]))
        self.assert_exhaustive(index, states, self.evidence(quoted=["view pouch", "$36"]))
        narrowed = index.may_show(self.evidence(quoted=["sort by"]))
        self.assertEqual(narrowed, {"listing/scans/1.scan.json"})          # it does narrow

    def test_values_and_targets(self):
        index = self.portal()
        states = self.states()
        for value in ("usd", "36 00", "1 k", "united states english", "memo"):
            self.assert_exhaustive(index, states, self.evidence("VERIFY", value=value))
        for target in ({"add", "pouch"}, {"view", "pouch", "approval"}, {"sort", "rate", "button"},
                       {"quarterly"}, {"nothing", "here", "at", "all", "memos"}):
            self.assert_exhaustive(index, states, self.evidence(target=target))

    def test_data_values(self):
        index = self.portal()
        states = self.states()
        config = test_data.load_config()
        for value, kind in (("canyon memo", "widget"), ("not crawled memo", "widget"), ("1 k", "size"),
                            ("9 k", "size"), ("terrain memo", None), ("unknown", None)):
            data = {"value": value, "kind": kind, "config": config}
            possible = self.assert_exhaustive(index, states, self.evidence(data=data))
            self.assertIsNotNone(possible)


class TestSameRoutes(IndexTestCase):

    def test_routes_with_and_without_the_index(self):
        self.portal()
        test_case = {"objective": "Run on http://x/", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on Enter Keyword or Item No. field"},
            {"step": 3, "action": "Click", "description": "Click on Save & Continue."},
            {"step": 4, "action": "Click", "description": "Click on the widget ||Terrain Memo||"},
            {"step": 5, "action": "Click", "description": "Click on ||1 K||, below size"},
            {"step": 6, "action": "Click", "description": "Click on Add to Pouch"},
            {"step": 7, "action": "Click", "description": "Click on status wrap for the pouch approval"},
        ]}
        steps = []
        with_index = crawl_scans.select_for_test(test_case, self.out, step_states=steps)
        crawl_scans._texts.clear()
        os.environ[crawl_scans.INDEX_SWITCH] = "0"
        without = crawl_scans.select_for_test(test_case, self.out)
        # The route; with the index, a step no state shows also names the closest states.
        self.assertEqual([line.split("; closest: ")[0] for line in with_index[1]], without[1])
        unmatched = next(line for line in with_index[1] if line.startswith("step 7:"))
        self.assertIn("; closest: home state 1 (approval pouch)", unmatched)
        self.assertEqual(with_index[0], without[0])        # scans
        self.assertEqual(with_index[2], without[2])        # unmatched: step 7
        self.assertEqual(with_index[3], without[3])        # bindings
        self.assertEqual(with_index[4], without[4])        # data decisions
        self.assertEqual(with_index[2], [7])
        self.assertEqual([s["step"] for s in steps if "page" in s], [2, 3, 4, 5, 6])
        self.assertEqual(steps[-1]["step"], 7)                 # in no state: its closest states
        # The tile's page (/p/1) was not crawled: the widget page a look-alike tile opens stands in; the tile
        # itself is on the listing.
        self.assertEqual(steps[2]["page"], "widget")
        self.assertTrue(steps[2]["element_scan"].endswith(os.path.join("listing", "scans", "1.scan.json")))
        self.assertIn("stands in", steps[2]["how"])
        self.assertTrue(steps[3]["scan"].endswith("1.scan.json") and steps[3]["page"] == "widget")


class TestUpdates(IndexTestCase):

    def test_only_changed_pages_are_read_again(self):
        index = self.portal()
        time.sleep(0.05)
        scan = self.out / "listing" / "scans" / "1.scan.json"
        data = json.loads(scan.read_text(encoding="utf-8"))
        data["elements"].append({"key": "new", "element": {"tag": "a", "accessibleName": "status Cards"}})
        scan.write_text(json.dumps(data), encoding="utf-8")
        fresh = app_index.AppIndex(self.out)
        self.assertFalse(fresh.is_current(self.out / "listing"))   # stale: not trusted
        fresh.close()
        changed, dropped = index.update()
        self.assertEqual(changed, ["listing"])
        self.assertEqual(dropped, [])
        self.assertEqual(index.may_show({"quoted": ["status cards"], "value": "", "target": set()}),
                         {"listing/scans/1.scan.json"})
        import shutil
        shutil.rmtree(self.out / "widget")
        self.assertEqual(index.update(), ([], ["widget"]))
        self.assertEqual(index.info()["pages"], 2)

    def test_a_stale_page_is_read_from_its_scans(self):
        self.portal()
        app_index.forget()
        time.sleep(0.05)
        scan = self.out / "widget" / "scans" / "1.scan.json"
        data = json.loads(scan.read_text(encoding="utf-8"))
        data["elements"].append({"key": "wrap", "element": {"tag": "button", "accessibleName": "status wrap"}})
        scan.write_text(json.dumps(data), encoding="utf-8")
        stale = app_index.AppIndex(self.out)
        self.assertFalse(stale.is_current(self.out / "widget"))
        stale.close()
        # The route updates the index first: the new button is found.
        test_case = {"objective": "on http://x/p/2", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on status wrap"}]}
        _, route, unmatched, _, _ = crawl_scans.select_for_test(test_case, self.out)
        self.assertEqual(unmatched, [], route)

    def test_another_version_is_built_again(self):
        index = self.portal()
        index.db.execute("UPDATE meta SET value = 'old' WHERE key = 'version'")
        index.db.commit()
        app_index.forget()
        again = app_index.AppIndex(self.out)
        self.assertEqual(again.info()["pages"], 0)            # nothing kept from the old records
        self.assertEqual(again.update()[0], ["home", "listing", "widget"])
        again.close()



def crawl_snapshot(root):
    """Every file of a crawl folder: its name, contents and modification time (any write changes it)."""

    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in sorted(root.rglob("*")) if path.is_file()}


class TestABuildNeverWritesTheIndexIntoTheCrawl(IndexTestCase):
    """NEW-191: the crawler keeps the index file; a build's index is in memory, the crawl's files untouched."""

    def build_reads(self):
        """Every way a build reads the index: the route, the concrete steps' crawl, load_crawl, open_index."""

        import concrete_steps
        test_case = {"objective": "on http://x/p/2", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on status wrap"}]}
        _, _, unmatched, _, _ = crawl_scans.select_for_test(test_case, self.out)
        concrete_steps.Crawl(self.out)
        crawl_scans.load_crawl(self.out)
        app_index.open_index(self.out).info()
        app_index.AppIndex(self.out).info()
        app_index.main(["info", str(self.out)])
        return unmatched

    def add_wrap_button(self):
        time.sleep(0.05)
        scan = self.out / "widget" / "scans" / "1.scan.json"
        data = json.loads(scan.read_text(encoding="utf-8"))
        data["elements"].append({"key": "wrap", "element": {"tag": "button", "accessibleName": "status wrap"}})
        scan.write_text(json.dumps(data), encoding="utf-8")

    def test_a_crawl_without_an_index_file_stays_without_one(self):
        self.portal()
        app_index.forget()
        (self.out / app_index.INDEX_FILE).unlink()
        self.add_wrap_button()
        before = crawl_snapshot(self.out)
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            unmatched = self.build_reads()
        self.assertEqual([], unmatched)           # indexed in memory: the button is found
        self.assertEqual(before, crawl_snapshot(self.out))
        self.assertFalse((self.out / app_index.INDEX_FILE).exists())

    def test_a_kept_index_is_read_and_brought_up_to_date_in_memory_only(self):
        self.portal()                              # the crawler's index file
        app_index.forget()
        self.add_wrap_button()                     # a page changed since the crawler indexed it
        before = crawl_snapshot(self.out)
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            unmatched = self.build_reads()
        self.assertEqual([], unmatched)
        self.assertEqual(before, crawl_snapshot(self.out))
        # The memory index knows the change and survives the end of a route (release), the file does not.
        index = app_index.open_index(self.out, out=io.StringIO())
        app_index.release()
        self.assertEqual({"widget/scans/1.scan.json"},
                         index.may_show({"quoted": ["status wrap"], "value": "", "target": set()}))
        kept = app_index.AppIndex(self.out, keep=True)
        self.assertFalse(kept.is_current(self.out / "widget"))
        kept.close()
        # The crawler's own call still brings its file up to date (the build's memory index stays apart).
        app_index.open_index(self.out, keep=True, out=io.StringIO()).close()
        self.assertNotEqual(before[app_index.INDEX_FILE], crawl_snapshot(self.out)[app_index.INDEX_FILE])

    def test_an_unreadable_index_file_is_left_as_it_is(self):
        self.portal()
        app_index.forget()
        (self.out / app_index.INDEX_FILE).write_bytes(b"not a database")
        before = crawl_snapshot(self.out)
        import io
        index = app_index.open_index(self.out, out=io.StringIO())
        self.assertEqual(3, index.info()["pages"])          # indexed again, in memory
        self.assertEqual(before, crawl_snapshot(self.out))


class TestStepStates(IndexTestCase):
    """What the route tells the later stages (phases 2 and 3)."""

    def test_element_scan_page_label_and_closest_states(self):
        self.portal()
        test_case = {"objective": "Run on http://x/", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Verify", "description": "Verify the rate is \"$36.00\""},
            {"step": 3, "action": "Click", "description": "Click on Enter Keyword or Item No. field"},
            {"step": 4, "action": "Click", "description": "Click on View status crate approval"}]}
        steps = []
        crawl_scans.select_for_test(test_case, self.out, step_states=steps)
        by_step = {s["step"]: s for s in steps}
        # Step 3 clicks the search box in home state 1, where the crawl's click led to state 2:
        # the step runs on to state 2, its element is in state 1.
        self.assertEqual(by_step[3]["how"], "the crawl's transition")
        self.assertTrue(by_step[3]["scan"].endswith("2.scan.json"), by_step[3])
        self.assertTrue(by_step[3]["element_scan"].endswith("1.scan.json"), by_step[3])
        self.assertEqual(by_step[3]["label"], "home")
        # Step 4 is on no state: the states with most of its words.
        self.assertEqual(by_step[4]["closest"][0]["page"], "home")
        self.assertEqual(by_step[4]["closest"][0]["words"], ["approval", "view"])

    def test_route_pages_place_unlocated_steps(self):
        import local_Agent
        step_plan = {"steps": [{"step": 1, "page": "portal_home"}, {"step": 2}, {"step": 3, "label": "3"},
                               {"step": 4, "derived_from": {"expected_result": 1}}]}
        notes = local_Agent.route_pages_of(step_plan, {"1": "portal_other", "2": "portal_pouch", "3": "portal_approval",
                                                       "4": "portal_pouch"})
        self.assertEqual([s.get("page") for s in step_plan["steps"]], ["portal_home", "portal_pouch", "portal_approval", None])
        self.assertEqual(step_plan["steps"][1]["page_from"], "crawl route")
        self.assertEqual(len(notes), 2)


class TestFlowPages(unittest.TestCase):
    """A step with no element and no route page takes the page of the flow around it."""

    def plan(self, *steps):
        return {"steps": [{"step": i + 1, "action_type": a, "page": p} if p else {"step": i + 1, "action_type": a}
                          for i, (a, p) in enumerate(steps)]}

    def test_takes_the_page_of_the_step_before(self):
        import local_Agent
        plan = self.plan(("INPUT", "form"), ("VERIFY", None))
        local_Agent.flow_pages_of(plan)
        self.assertEqual(plan["steps"][1]["page"], "form")
        self.assertEqual(plan["steps"][1]["page_from"], "flow")

    def test_after_a_click_the_next_page_must_agree(self):
        import local_Agent
        same = self.plan(("INPUT", "form"), ("CLICK", "form"), ("VERIFY", None), ("INPUT", "form"))
        local_Agent.flow_pages_of(same)
        self.assertEqual(same["steps"][2]["page"], "form")
        moved = self.plan(("CLICK", "form"), ("VERIFY", None), ("INPUT", "receipt"))
        local_Agent.flow_pages_of(moved)
        self.assertNotIn("page", moved["steps"][1])
        last = self.plan(("CLICK", "form"), ("VERIFY", None))
        local_Agent.flow_pages_of(last)
        self.assertNotIn("page", last["steps"][1])

    def test_an_open_ends_the_flow(self):
        import local_Agent
        plan = self.plan(("INPUT", "form"), ("OPEN", None), ("VERIFY", None))
        local_Agent.flow_pages_of(plan)
        self.assertNotIn("page", plan["steps"][2])


class TestTemplateCheck(unittest.TestCase):
    """A locator against every crawled page of its page type (template_check.py, phase 5)."""

    def page(self, root, name, page_type, elements):
        folder = root / name
        (folder / "scans").mkdir(parents=True)
        (folder / "crawl_report.json").write_text(json.dumps(
            {"label": f"portal_{name}", "page_type": page_type, "entry_url": f"http://x/{name}"}), encoding="utf-8")
        scan = {"elements": [{"key": key, "element": {"selectors": [{"selector": selector, "unique": unique}]}}
                             for key, selector, unique in elements]}
        (folder / "scans" / "1.scan.json").write_text(json.dumps(scan), encoding="utf-8")

    def test_unique_ambiguous_absent(self):
        import tempfile
        from pathlib import Path
        import template_check
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.page(root, "memo-a", "portal_memo", [("add", "button.add", True), ("q", "input[name=q]", True)])
            self.page(root, "memo-b", "portal_memo", [("add", "button.add", True), ("q", "input[name=q]", False),
                                                    ("q2", "input[name=q]", False)])
            self.page(root, "memo-c", "portal_memo", [("other", "a.more", True)])
            self.page(root, "help", "portal_help", [("q", "input[name=q]", False)])     # another type: not counted
            locators = [{"name": "ADD", "selector": "button.add", "pages": ["portal_memo-a"]},
                        {"name": "SEARCH", "selector": "input[name=q]", "pages": ["portal_memo-a"]},
                        {"name": "ITEM", "selector": 'role=link[name="${widget}"s]', "pages": ["portal_memo-a"]},
                        {"name": "CARD", "selector": "iframe#card >>> #number", "pages": ["portal_memo-a"]}]
            results, warnings = template_check.check_locators(locators, root)
        self.assertEqual(results["ADD"], {"type": "portal_memo", "pages": 3, "scans": 3, "unique": 2,
                                          "ambiguous": [], "absent": 1})
        self.assertEqual(results["SEARCH"]["ambiguous"], ["memo-b/1.scan.json"])
        self.assertNotIn("CARD", results)                   # in an iframe
        # Test data: the template, checked as such (test_data_template_on_the_pages_of_its_type); here it fits
        # no element of the type.
        self.assertEqual(results["ITEM"]["values"], 0)
        self.assertEqual(len(warnings), 2)
        self.assertIn("SEARCH", warnings[0])
        self.assertIn("ITEM", warnings[1])

    def test_a_data_template_taking_its_first_shown_match_is_checked_alike(self):
        import tempfile
        from pathlib import Path
        import template_check
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.page(root, "memo-a", "portal_memo", [("s6", 'role=link[name="6"s]', True)])
            self.page(root, "memo-b", "portal_memo", [("s7", 'role=link[name="7"s]', True)])
            # robot_generator.ITEM_FIRST: which match is taken, not part of the element.
            locators = [{"name": "SIZE_ITEM", "selector": 'role=link[name="${size}"s] >> visible=true >> nth=0',
                         "pages": ["portal_memo-a"]}]
            results, _ = template_check.check_locators(locators, root, data={"SIZE": "7"})
        self.assertEqual((results["SIZE_ITEM"]["values"], results["SIZE_ITEM"]["data_found"]), (2, 1))

    def test_data_template_on_the_pages_of_its_type(self):
        import tempfile
        from pathlib import Path
        import template_check
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.page(root, "memo-a", "portal_memo", [("s5", 'role=link[name="5.5"s]', True),
                                                    ("s6", 'role=link[name="6"s]', True)])
            self.page(root, "memo-b", "portal_memo", [("s7", 'role=link[name="7"s]', True), ("w", "#team", True)])
            self.page(root, "memo-c", "portal_memo", [("other", "a.more", True)])          # no sizes (sold out)
            locators = [{"name": "SIZE_ITEM", "selector": 'role=link[name="${size}"s]', "pages": ["portal_memo-a"]}]
            results, warnings = template_check.check_locators(locators, root, data={"SIZE": "7"})
        self.assertEqual(results["SIZE_ITEM"], {"type": "portal_memo", "pages": 3, "scans": 3, "values": 2,
                                                "fits": 1, "absent": 1, "data_value": "7", "data_found": 1})
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
