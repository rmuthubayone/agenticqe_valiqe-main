"""
Tests of running test cases from a crawl: a page crawled with its popups
kept, values named in the config tried first, pages listed in the config
crawled fully, and each test's scans chosen from the crawl's state graph
(crawl_scans.py, the orchestrator's crawl source).

    python -m unittest discover -s agent\\tests -p "test_crawl_scans.py"
"""

import json
import os
import sys
import unittest
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
import orchestrator  # noqa: E402
import test_data  # noqa: E402
from test_crawler_pages import CrawlTestCase  # noqa: E402


def scan_text(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


class TestStepEvidence(unittest.TestCase):

    def test_what_a_step_must_show(self):
        evidence = crawl_scans.step_evidence
        self.assertEqual(evidence({"action": "Verify", "description": "Verify Join our family! is displayed."})["value"], "")
        self.assertEqual(evidence({"action": "Verify", "description": "Verify Join our family! is displayed."})["target"],
                         {"join", "our", "family"})
        self.assertEqual(evidence({"action": "Verify", "description": "Verify that the currency is NOK."})["value"], "nok")
        self.assertEqual(evidence({"action": "Select", "description": "Select \"United States\" from the list."})["quoted"],
                         ["united states"])
        self.assertIsNone(evidence({"action": "Wait", "description": "Wait for the Home page to load."}))
        self.assertEqual(evidence({"action": "Open", "description": "Open the application."}), {"action": "OPEN"})

    def test_only_an_item_of_its_kind_or_the_value_is_a_data_examples(self):
        config = test_data.load_config()
        data = {"value": "1K", "kind": "size"}
        size = {"text": "7", "words": {"size", "swatch"}, "element": {"classes": ["size-swatch"]}}
        link = {"text": "men", "words": {"nav", "link"}, "element": {"classes": ["nav-link"]}}
        shows = {"text": "1k", "words": set(), "element": {}}
        self.assertTrue(crawl_scans.stands_for(size, data, config))
        self.assertTrue(crawl_scans.stands_for(shows, data, config))
        self.assertFalse(crawl_scans.stands_for(link, data, config), "a link toward the value's page")
        decision = dict(data)
        crawl_scans._decide_from_crawl([], decision, ("scan", "menLink", {**link, "name": "men", "key": "menLink"}),
                                       config)
        self.assertNotIn("example", decision)


class TestPopupPlace(unittest.TestCase):
    """A step "in the confirmation dialog" is placed where its element is in a dialog, not on the page behind it."""

    FORM = {"key": "form", "element": {"section": {"role": "region", "label": "Change settings"}}}
    DIALOG = {"key": "dialog", "element": {"section": {"role": "dialog", "label": "Edit details"}}}
    STEP = {"step": 15, "action": "Click", "description": 'Click on the "Save changes" button in the confirmation dialog'}

    def graph(self, *states):
        return mock.Mock(pages=[{"states": [{"scan": str(n), "items": items}]} for n, items in enumerate(states)])

    def evidence(self, graph, step=None):
        with mock.patch.object(crawl_scans, "_shows", side_effect=lambda state, evidence: state["items"]):
            evidence = crawl_scans.popup_evidence(graph, step or self.STEP, crawl_scans.step_evidence(step or self.STEP))
            behind, opened = (crawl_scans.shows(page["states"][0], evidence) for page in graph.pages)
        return evidence, behind, opened

    def test_the_page_behind_the_dialog_does_not_show_the_step(self):
        evidence, behind, opened = self.evidence(self.graph([self.FORM], [self.FORM, self.DIALOG]))
        self.assertTrue(evidence.get("popup"))
        self.assertEqual(([i["key"] for i in behind], [i["key"] for i in opened]), ([], ["dialog"]))

    def test_no_dialog_in_the_crawl_changes_nothing(self):
        evidence, behind, opened = self.evidence(self.graph([self.FORM], [self.FORM]))
        self.assertNotIn("popup", evidence)
        self.assertEqual(len(behind), 1)

    def test_a_step_naming_no_popup_is_left_as_it_is(self):
        step = {"step": 14, "action": "Click",
                "description": 'Click on the "Save changes" button in the Change settings section'}
        evidence, behind, _ = self.evidence(self.graph([self.FORM], [self.FORM, self.DIALOG]), step)
        self.assertNotIn("popup", evidence)
        self.assertEqual(len(behind), 1)


class TestAValueWithOtherNumbers(unittest.TestCase):
    """A dialog's "Send $100.00" stands for the step's "Send $15,000.00": the same words with other numbers."""

    @staticmethod
    def item(name, tag="button", role="button"):
        return {"key": name, "name": name, "text": name, "tag": tag, "role": role, "tokens": set(name.split()),
                "similar": 1, "words": set(), "element": {}}

    def test_a_control_worded_alike_is_the_values_example(self):
        texts = [self.item("send $100.00"), self.item("send a new passcode"),
                 self.item("send $100.00 from gold ••••0007", "p", "paragraph")]
        found = crawl_scans.data_items(texts, {"quoted": [], "data": {"value": "send $15,000.00", "kind": None}})
        self.assertEqual([i["key"] for i in found], ["send $100.00"])
        self.assertTrue(crawl_scans.stands_for(found[0], {"value": "Send $15,000.00"}, None))

    def test_words_that_differ_are_not_alike(self):
        self.assertFalse(crawl_scans.worded_alike(self.item("send passcode"), "Send $15,000.00"))
        self.assertFalse(crawl_scans.worded_alike(self.item("send $100.00"), "Send now"), "no number: never alike")


class TestRouteOnSavedCrawl(unittest.TestCase):
    """Routes on a crawl folder written here (no browser)."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "crawl"

    def tearDown(self):
        self._tmp.cleanup()

    def page(self, name, entry_url, states, transitions=(), landed=None, light=False, urls=()):
        folder = self.out / name
        (folder / "scans").mkdir(parents=True)
        records = []
        for n, (elements, reached_by) in enumerate(states, 1):
            url = urls[n - 1] if n <= len(urls) else "http://x/"
            scan = {"meta": {"url": url}, "elements": [
                {"key": key, "element": {"tag": tag, "accessibleName": label, "href": href, "attributes": attributes}}
                for key, tag, label, href, attributes in elements]}
            (folder / "scans" / f"{n}.scan.json").write_text(json.dumps(scan), encoding="utf-8")
            records.append({"state_id": f"s{n}", "n": n, "url": url, "scan": f"scans/{n}.scan.json",
                            "depth": 0 if reached_by is None else 1, "reached_by": reached_by})
        (folder / "states.json").write_text(json.dumps(records), encoding="utf-8")
        (folder / "transitions.json").write_text(json.dumps(list(transitions)), encoding="utf-8")
        (folder / "crawl_report.json").write_text(json.dumps(
            {"label": name, "entry_url": entry_url, "redirected_to": landed, "light": light, "finished": True}),
            encoding="utf-8")

    def test_read_only_field_opened_on_the_plain_page(self):
        search = ("search", "input", "Enter Keyword", None, {"readonly": ""})
        editable = ("search", "input", "Enter Keyword", None, {})
        menu = ("menu", "button", "New & Featured", None, {})
        # A login page that redirects to home (a login wall), crawled first, scan only.
        self.page("account", "http://x/account", [([search, menu], None)], landed="http://x/", light=True)
        # Home with its popups kept: Save & Continue goes home; the search box is never clicked.
        self.page("home-popups", "http://x/", [([search, ("save", "a", "Save & Continue", "http://x/", {})], None)])
        # Home: the search box becomes editable when clicked (from the menu's state).
        self.page("home", "http://x/", [([search, menu], None), ([search, menu], "t1"), ([editable, menu], "t2")], [
            {"id": "t1", "from_state": "s1", "to_state": "s2", "status": "ok",
             "action": {"type": "click", "element_key": "menu", "name": "New & Featured"}},
            {"id": "t2", "from_state": "s2", "to_state": "s3", "status": "ok",
             "action": {"type": "click", "element_key": "search", "name": "Enter Keyword"}},
        ])
        test_case = {"objective": "Search on http://x/", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on Save & Continue."},
            {"step": 3, "action": "Click", "description": "Click on Enter Keyword field"},
            {"step": 4, "action": "Type", "description": "Type \"Annual Reports\" in the Enter Keyword field"},
        ]}
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(test_case, self.out)

        self.assertEqual(unmatched, [], route)
        pages = [scan.parent.parent.name for scan in scans]
        self.assertEqual(pages, ["home-popups", "home", "home"], route)   # home, not the login wall
        bound = {b["step"]: b for b in bindings}
        self.assertEqual(bound[3]["scan"].name, "2.scan.json")           # clicked where the crawl clicked it
        self.assertEqual(bound[4]["scan"].name, "3.scan.json")           # typed where it is editable
        self.assertIn("another state of this page", route[2])

    def test_a_read_goes_to_the_state_showing_its_name_else_stays(self):
        place = ("place", "button", "Place Order", None, {})
        total = ("total", "span", "Total $112.31", None, {})
        # The confirmation page: a scan only, no transition from Place Order to it.
        self.page("approval", "http://x/approval", [([place, total], None)])
        self.page("confirm", "http://x/confirm", [([("thanks", "h1", "Approval Complete", None, {}),
                                                    ("label", "span", "Order Number:", None, {})], None)])
        test_case = {"objective": "Run on http://x/approval", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on Place Order"},
            {"step": 3, "action": "Read", "description": "Read the \"total\""},
            {"step": 4, "action": "Read", "description": "Read the 'Order Number'"},
            {"step": 5, "action": "Read", "description": "Read the \"tracking code\""},
        ]}
        states = []
        scans, route, unmatched, _, _ = crawl_scans.select_for_test(test_case, self.out, step_states=states)

        self.assertEqual(unmatched, [], route)                     # a read on no state is no warning
        self.assertEqual([scan.parent.parent.name for scan in scans], ["approval", "confirm"], route)
        where = {s["step"]: s["page"] for s in states}
        self.assertEqual((where[3], where[4]), ("approval", "confirm"), "shown here: stays; else where it is shown")
        self.assertNotIn(5, where, "read where the test is")
        self.assertEqual(crawl_scans.step_evidence({"action": "Read", "description": "Read the 'Order Number'"})["target"],
                         {"order", "number"}, "no action word")

    def test_a_data_value_shown_whole_outside_its_kind(self):
        # "... in the address suggestions": a result; the page lists it as a plain div, no item of a list.
        address = ("suggestion", "div", "47W County Road 432, Gulliver MI 49840", None, {"class": "address-picklist-item"})
        self.page("shipping", "http://x/shipping", [([("address1", "input", "Address 1", None, {})], None),
                                                    ([("address1", "input", "Address 1", None, {}), address], None)])
        test_case = {"objective": "Ship on http://x/shipping", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on \"47W County Road 432, Gulliver MI 49840\" in the address suggestions.",
             "data": "47W County Road 432, Gulliver MI 49840", "data_kind": "result"},
        ]}
        config = test_data.load_config()
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(test_case, self.out, config)
        self.assertEqual(unmatched, [], route)
        self.assertEqual(scans[-1].name, "2.scan.json", route)
        self.assertEqual(bindings[0]["key"], "suggestion")

    def test_a_journeys_crawl_of_the_page_the_test_is_on_comes_before_any_page(self):
        pouch = ("pouch", "a", "View pouch", "http://x/tray", {"href": "http://x/tray"})
        newsletter = ("newsletter", "input", "Email", None, {})
        self.page("home", "http://x/", [([pouch, newsletter], None)])
        # The tray opened at its URL: empty. A journey reached it with an item
        # in the pouch (asked for at the start URL, its first state the tray).
        self.page("tray", "http://x/tray", [([("empty", "h1", "Your pouch is empty", None, {})], None)],
                  urls=["http://x/tray"])
        self.page("journey_tray", "http://x/", [([("email", "input", "Email address", None, {})], None)],
                  urls=["http://x/tray"])
        test_case = {"objective": "Check out on http://x/", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on View pouch"},
            {"step": 3, "action": "Type", "description": "Type \"me@example.com\" in the email field"},
        ]}
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(test_case, self.out)

        self.assertEqual(unmatched, [], route)
        bound = {b["step"]: b for b in bindings}
        self.assertEqual(bound[3]["scan"].parent.parent.name, "journey_tray", route)   # not the newsletter's field
        self.assertIn("another crawl of this page", route[2])

    def listing(self, tiles):
        """A listing whose widget tiles show only after 'Show more' (a state reached from its first)."""

        more = ("more", "button", "Show more", None, {})
        heading = ("heading", "h1", "Our Reports", None, {})
        tile_elements = [(f"tile{n}", "a", label, href, {"href": href}) for n, (label, href) in enumerate(tiles)]
        self.page("reports", "http://x/reports", [([heading, more], None), ([heading, more] + tile_elements, "t1")], [
            {"id": "t1", "from_state": "s1", "to_state": "s2", "status": "ok",
             "action": {"type": "click", "element_key": "more", "name": "Show more"}}])

    def widget(self, name, sizes=("6", "7")):
        self.page(name, f"http://x/{name}", [([(f"size{s}", "button", s, None, {}) for s in sizes]
                                              + [("heading", "h1", name.title() + " Report", None, {})], None)])

    def reports_test(self, widget):
        return {"objective": "Open reports on http://x/reports", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Verify", "description": "Verify the \"Our Reports\" heading is displayed."},
            {"step": 3, "action": "Click", "description": f"Click on {widget}"},
            {"step": 4, "action": "Click", "description": "Below size, Click 7"},
        ]}

    def test_click_on_a_link_in_a_state_reached_from_here_opens_its_page(self):
        self.listing([("Trail Report", "http://x/trail"), ("Ridge Report", "http://x/ridge")])
        self.widget("trail")
        self.widget("ridge")
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(self.reports_test("Trail Report"), self.out)

        self.assertEqual(unmatched, [], route)
        self.assertIn("trail state 1 (state reached from here, then the page its link opens)", route[2])
        self.assertEqual([scan.parent.parent.name for scan in scans], ["reports", "reports", "trail"])
        bound = {b["step"]: b for b in bindings}
        self.assertEqual(bound[3]["key"], "tile0")                       # the tile, on the listing
        self.assertEqual(bound[3]["scan"].name, "2.scan.json")
        self.assertEqual(bound[4]["key"], "size7")                       # the size, on the widget page
        self.assertEqual(bound[4]["scan"].parent.parent.name, "trail")

    def test_a_page_of_the_same_kind_stands_in_for_a_link_not_crawled(self):
        self.listing([("Peak Report", "http://x/peak"), ("Ridge Report", "http://x/ridge")])
        self.widget("ridge")
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(self.reports_test("Peak Report"), self.out)

        self.assertEqual(unmatched, [], route)
        self.assertIn("ridge state 1", route[2])
        self.assertIn("http://x/peak was not crawled: ridge, which a look-alike link opens, stands in for it", route[2])
        bound = {b["step"]: b for b in bindings}
        self.assertEqual(bound[3]["key"], "tile0")                       # the Peak Report tile itself
        self.assertEqual(bound[4]["key"], "size7")

    def test_all_the_steps_words_in_another_state_beat_most_of_them_here(self):
        # "Quarterly Sales Report": "Weekly Sales Report" here has 2 of its 3 words; the full name is in a later state.
        heading = ("heading", "h1", "Our Reports", None, {})
        weekly = ("weekly", "a", "Weekly Sales Report", "http://x/weekly", {"href": "http://x/weekly"})
        quarterly = ("quarterly", "a", "Quarterly Sales Report", "http://x/quarterly", {"href": "http://x/quarterly"})
        self.page("reports", "http://x/reports", [([heading, weekly], None), ([heading, weekly, quarterly], "t1")], [
            {"id": "t1", "from_state": "s1", "to_state": "s2", "status": "ok",
             "action": {"type": "click", "element_key": "heading", "name": "Our Reports"}}])
        self.widget("weekly")
        self.widget("quarterly")
        _, route, _, bindings, _ = crawl_scans.select_for_test(self.reports_test("Quarterly Sales Report"), self.out)

        self.assertIn("quarterly state 1", route[2])
        self.assertIn("all the step's words", route[2])
        self.assertEqual({b["step"]: b["key"] for b in bindings}[3], "quarterly")

    def test_an_added_check_is_placed_where_the_test_is_and_never_moves_the_route(self):
        self.listing([("Trail Report", "http://x/trail"), ("Ridge Report", "http://x/ridge")])
        self.widget("trail")
        self.widget("ridge")
        plain = self.reports_test("Trail Report")
        expanded = self.reports_test("Trail Report")
        steps = expanded["steps"]
        # As the route stage passes them: numbered by label (expected_results.py's "3.1").
        steps.insert(3, {"step": "3.1", "label": "3.1", "action": "Verify", "description": "Trail Report is shown",
                         "derived_from": {"expected_result": 1}})
        steps.insert(4, {"step": "3.2", "label": "3.2", "action": "Verify", "description": "Ridge Report is shown",
                         "derived_from": {"expected_result": 2}})
        step_states = []
        scans, route, unmatched, bindings, decisions = crawl_scans.select_for_test(expanded, self.out,
                                                                                   step_states=step_states)
        before = crawl_scans.select_for_test(plain, self.out)

        self.assertEqual((scans, unmatched), (before[0], before[2]), "the checks change nothing of the route")
        placed = {str(s["step"]): s for s in step_states}
        self.assertEqual(placed["3.1"]["how"], "added check, current state")
        self.assertEqual(placed["3.1"]["scan"], placed["3"]["scan"])
        self.assertNotIn("3.2", placed, "Ridge Report is on another page: the check stays unplaced")
        self.assertNotIn("3.1", {str(b["step"]) for b in bindings})
        self.assertFalse([d for d in decisions if str(d["step"]).startswith("3.")])

    def test_a_step_shown_only_on_a_page_nothing_on_the_route_leads_to_is_a_gap(self):
        # Ridge Report is crawled, but no link or action of the listing goes there.
        heading = ("heading", "h1", "Our Reports", None, {})
        self.page("reports", "http://x/reports", [([heading, ("tile0", "a", "Trail Report", "http://x/trail",
                                                         {"href": "http://x/trail"})], None)], urls=["http://x/reports"])
        for name in ("trail", "ridge"):
            self.page(name, f"http://x/{name}", [([("size7", "button", "7", None, {}),
                                                   ("heading", "h1", f"{name.title()} Report", None, {})], None)],
                      urls=[f"http://x/{name}"])
        step_states = []
        scans, route, unmatched, bindings, _ = crawl_scans.select_for_test(self.reports_test("Ridge Report"), self.out,
                                                                           step_states=step_states)

        self.assertEqual(unmatched, [3, 4], route)
        self.assertIn("step 3: in no state the route reaches - shown on ridge state 1", route[2])
        self.assertNotIn("ridge", [scan.parent.parent.name for scan in scans], "the route does not jump there")
        gaps = {s["step"]: s for s in step_states if "closest" in s}
        self.assertEqual(gaps[3]["unreached"]["page"], "ridge")
        self.assertNotIn(3, {b["step"] for b in bindings})

    def test_the_crawls_actions_between_route_scans(self):
        self.listing([("Trail Report", "http://x/trail"), ("Ridge Report", "http://x/ridge")])
        self.widget("trail")
        edges = {}
        scans, _, _, bindings, _ = crawl_scans.select_for_test(self.reports_test("Trail Report"), self.out, edges=edges)

        listing_2 = str(scans[1])
        self.assertEqual(edges, {listing_2: {"from": str(scans[0]), "key": "more", "type": "click", "added": []}})
        self.assertEqual({b["step"]: b["name"] for b in bindings}, {2: "our reports", 3: "trail report", 4: "7"})

    def test_a_single_link_not_crawled_has_no_stand_in(self):
        # Not one of a list: nothing says which crawled page is like it.
        self.page("reports", "http://x/reports", [([("heading", "h1", "Our Reports", None, {}),
                                                ("peak", "a", "Peak Report", "http://x/peak", {"href": "http://x/peak"}),
                                                ("ridge", "button", "Ridge Report", None, {})], None)])
        self.widget("ridge")
        _, route, _, bindings, _ = crawl_scans.select_for_test(self.reports_test("Peak Report"), self.out)

        self.assertIn("reports state 1 (current state)", route[2])
        self.assertNotIn("stands in", " ".join(route))


class TestPageTypes(unittest.TestCase):
    """Generated pages follow the crawl's page types (crawl_scans.page_types, local_Agent.page_types_of)."""

    def crawl(self, folder, pages):
        for name, label, page_type in pages:
            (folder / name).mkdir(parents=True)
            (folder / name / "crawl_report.json").write_text(json.dumps(
                {"label": label, "page_type": page_type, "entry_url": f"https://portal.test/{name}"}), encoding="utf-8")

    def test_look_alike_pages_are_one_page(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.crawl(root, [
                ("home", "portal_home", "portal_home"),
                ("home-popups", "portal_home-popups", "portal_home-popups"),     # the home page with its popups
                ("summary_report-html", "portal_summary_report-html", "portal_summary_report-html"),
                ("detail_report-html", "portal_detail_report-html", "portal_summary_report-html"),   # same type
                ("help", "portal_help", None),                                  # never typed: its own
            ])

            labels = crawl_scans.page_types(root, keep=True)      # the crawler types its pages (a build only reads)

            self.assertEqual(labels["portal_home"], "Home")
            self.assertEqual(labels["portal_home-popups"], "Home")
            self.assertEqual(labels["portal_summary_report-html"], "Summary Report")
            self.assertEqual(labels["portal_detail_report-html"], "Summary Report")
            self.assertEqual(labels["portal_help"], "Help")

            # A name given in page_types.json is kept and used.
            names_file = root / crawl_scans.PAGE_TYPES_FILE
            names = json.loads(names_file.read_text(encoding="utf-8"))
            self.assertEqual(names["portal_summary_report-html"]["example"], "https://portal.test/summary_report-html")
            names["portal_summary_report-html"]["name"] = "Widget Detail"
            names_file.write_text(json.dumps(names), encoding="utf-8")
            labels = crawl_scans.page_types(root, keep=True)
            self.assertEqual(labels["portal_detail_report-html"], "Widget Detail")
            self.assertTrue((root / crawl_scans.PAGE_TYPES_CACHE).exists())

    def test_a_journey_page_joins_the_type_it_is_like_else_is_named_after_its_checkpoint(self):
        import tempfile
        from pathlib import Path
        widget = ["button|button|div", "link|a|li", "combobox|select|div", "button|button|form"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = {
                "summary_report-html": {"label": "portal_summary_report-html", "page_type": "portal_summary_report-html",
                                     "page_signature": widget},
                "home": {"label": "portal_home", "page_type": "portal_home", "page_signature": ["link|a|nav"]},
                # Crawled through a journey (crawler.py --page): no type of its own.
                "run_plan_mini_pouch": {"label": "portal_run_plan_mini_pouch", "page_type": None,
                                     "page_signature": widget + ["link|a|aside"],
                                     "journey": {"name": "run_plan", "checkpoint": "mini_pouch"}},
                # The pouch open on that widget page: too many controls of its own, the same URL path.
                "run_plan_pouch_open": {"label": "portal_run_plan_pouch_open", "page_type": None,
                                     "page_signature": widget + ["link|a|aside", "button|button|aside",
                                                                  "link|a|section"],
                                     "journey": {"name": "run_plan", "checkpoint": "pouch_open"}},
                "run_plan_my_tray": {"label": "portal_run_plan_my_tray", "page_type": None,
                                    "page_signature": ["spinbutton|input|td", "link|a|td"],
                                    "journey": {"name": "run_plan", "checkpoint": "my_tray"}},
            }
            urls = {"run_plan_mini_pouch": "https://portal.test/plan.html?size=7", "run_plan_pouch_open": "https://portal.test/plan.html",
                    "run_plan_my_tray": "https://portal.test/tray"}
            for name, report in reports.items():
                (root / name).mkdir()
                (root / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
                if name in urls:
                    (root / name / "states.json").write_text(json.dumps([{"url": urls[name]}]), encoding="utf-8")
            # A name made by code before journey pages were named after their checkpoint is renamed.
            (root / crawl_scans.PAGE_TYPES_FILE).write_text(json.dumps(
                {"portal_run_plan_my_tray": {"name": "Run Plan My Tray"}}), encoding="utf-8")

            labels = crawl_scans.page_types(root)

            self.assertEqual(labels["portal_run_plan_mini_pouch"], "Summary Report")    # 4 of 5 controls alike
            self.assertEqual(labels["portal_run_plan_pouch_open"], "Summary Report")    # 4 of 7: by its URL path
            self.assertEqual(labels["portal_run_plan_my_tray"], "My Tray")         # like no type: its checkpoint

    def test_one_url_path_is_one_page_and_a_folder_name_is_no_page_name(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = {
                "home": ({"label": "portal_home", "page_type": "portal_home"}, "https://portal.test/"),
                # A journey's checkpoint "home": the same URL path as the crawled home page.
                "signup_home": ({"label": "portal_signup_home", "page_type": None,
                                 "journey": {"name": "signup", "checkpoint": "home"}}, "https://portal.test/"),
                # Another journey's "home" at another path: a page of its own.
                "lobby_home": ({"label": "portal_lobby_home", "page_type": None,
                                 "journey": {"name": "lobby", "checkpoint": "home"}}, "https://portal.test/lobby"),
                # Scanned alone (crawler --url): its folder kept as its name, its URL long.
                "on_store_sites-portal-site_en_us_approval-begin-2": (
                    {"label": "portal_on_store_sites-portal-site_en_us_approval-begin-2",
                     "page_type": "portal_on_store_sites-portal-site_en_us_approval-begin-2"},
                    "https://portal.test/on/store/Sites-Portal-Site/en_US/Approval-Begin?stage=payment"),
            }
            for name, (report, url) in reports.items():
                (root / name).mkdir()
                (root / name / "crawl_report.json").write_text(json.dumps({**report, "entry_url": url}), encoding="utf-8")
                (root / name / "states.json").write_text(json.dumps([{"url": url}]), encoding="utf-8")
            (root / crawl_scans.PAGE_TYPES_FILE).write_text(json.dumps({
                "portal_on_store_sites-portal-site_en_us_approval-begin-2": {
                    "name": "on_store_sites-portal-site_en_us_approval-begin-2"}}), encoding="utf-8")

            labels = crawl_scans.page_types(root)

            self.assertEqual(labels["portal_home"], "Home")
            self.assertEqual(labels["portal_signup_home"], "Home")          # the same path: the same page
            self.assertEqual(labels["portal_lobby_home"], "Home Lobby")   # another path: another page, no number
            self.assertEqual(labels["portal_on_store_sites-portal-site_en_us_approval-begin-2"], "Approval Begin")
            # Its scans name its page by its folder: that name is its type's too.
            self.assertEqual(labels["on_store_sites-portal-site_en_us_approval-begin-2"], "Approval Begin")
            self.assertEqual(labels["home"], "Home")

    def captured(self, root, name, url, title, signature=None):
        (root / name / "scans").mkdir(parents=True)
        (root / name / "scans" / "1.scan.json").write_text(json.dumps(
            {"meta": {"url": url, "title": title}, "elements": []}), encoding="utf-8")
        (root / name / "states.json").write_text(json.dumps([{"url": url}]), encoding="utf-8")
        (root / name / "crawl_report.json").write_text(json.dumps(
            {"label": name, "page": name, "entry_url": url, "captured": {"test": "T", "step": "9"},
             "page_signature": signature}), encoding="utf-8")

    def test_a_captured_page_joins_the_type_it_is_like_and_page_names_have_no_numbers(self):
        import tempfile
        from pathlib import Path
        widget = ["button|button|div", "link|a|li", "radio|input|div", "button|button|form"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, url, signature in (("widget", "https://portal.test/widget/P003", widget),
                                         ("search", "https://portal.test/search", ["searchbox|input|form"])):
                (root / name).mkdir()
                (root / name / "crawl_report.json").write_text(json.dumps(
                    {"label": f"portal_{name}", "page_type": f"portal_{name}", "entry_url": url,
                     "page_signature": signature}), encoding="utf-8")
                (root / name / "states.json").write_text(json.dumps([{"url": url}]), encoding="utf-8")
            # Another widget: its controls are the widget page's.
            self.captured(root, "captured-detailed-11", "https://portal.test/widget/P002", "Canvas Sneakers | Portal",
                          widget)
            # Its controls like no type's, at the search page's URL path.
            self.captured(root, "captured-detailed-9", "https://portal.test/search?q=Sneakers", "Search | Portal",
                          ["link|a|article"])
            # Like no page: named after its title, its numbers left out; a clash told apart by a word.
            self.captured(root, "captured-detailed-12", "https://portal.test/orders/7", "Order 7 | Portal", ["cell|td|tr"])
            self.captured(root, "captured-detailed-13", "https://portal.test/returns/7", "Order 7 | Portal",
                          ["row|tr|tbody"])
            # Named with numbers by an earlier build: those names are made again.
            (root / crawl_scans.PAGE_TYPES_FILE).write_text(json.dumps({
                "captured-detailed-11": {"name": "Captured Detailed 11", "code_name": "Captured Detailed 11"},
                "captured-detailed-12": {"name": "Captured Detailed 12", "code_name": "Captured Detailed 12"}}),
                encoding="utf-8")

            labels = crawl_scans.page_types(root, keep=True)      # the crawler types the captured pages

            self.assertEqual(labels["captured-detailed-11"], "Widget")
            self.assertEqual(labels["captured-detailed-9"], "Search")
            self.assertEqual({labels["captured-detailed-12"], labels["captured-detailed-13"]},
                             {"Order", "Order Returns"})
            self.assertFalse([name for name in labels.values() if any(c.isdigit() for c in name)])
            names = json.loads((root / crawl_scans.PAGE_TYPES_FILE).read_text(encoding="utf-8"))
            self.assertNotIn("captured-detailed-11", names)      # joined the widget page: no type of its own

    def test_names_told_apart_by_words_never_numbers(self):
        self.assertEqual(crawl_scans.without_numbers("Captured Detailed 7 1"), "Captured Detailed")
        self.assertEqual(crawl_scans.distinct_name("Home", {"Other Page"}), "Home")
        self.assertEqual(crawl_scans.distinct_name("Home", {"Home"}, ["Lobby"]), "Home Lobby")
        self.assertEqual(crawl_scans.distinct_name("Home", {"Home", "Home Lobby"}, ["Lobby"]), "Home Other")
        self.assertEqual(crawl_scans.distinct_name("42", set()), crawl_scans.CAPTURED_NAME)

    def test_a_model_type_name_with_a_number_is_rejected(self):
        import page_names
        self.assertEqual(page_names.checked_type_name("Widget Detail 2"),
                         (None, "a number (page names have none)"))
        self.assertEqual(page_names.checked_type_name("Widget Detail"), ("Widget Detail", None))

    def test_popup_controls_of_the_route_pages(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            closed = {"home": [{"popup": "cookie banner", "control": "accept all cookies"},
                               {"popup": "join us", "control": "Close"}],
                      "pouch": [{"popup": "cookie banner", "control": "accept all cookies"},
                              {"popup": "survey", "control": "escape"}],
                      "help": [{"popup": "chat", "control": "end chat"}]}
            scans = []
            for name, popups in closed.items():
                (root / name / "scans").mkdir(parents=True)
                (root / name / "crawl_report.json").write_text(json.dumps({"popups_closed": popups}), encoding="utf-8")
                scans.append(root / name / "scans" / "1.scan.json")

            # Pages off the route (help) do not count; a key press is no control.
            self.assertEqual(crawl_scans.popup_controls(scans[:2] + [scans[0]]), ["accept all cookies", "close"])

    def test_step_pages_renamed_to_their_types(self):
        import local_Agent
        step_plan = {"steps": [{"step": 1, "page": "portal_detail_report-html"},
                               {"step": 2, "page": "portal_home / Country selector"},
                               {"step": 3, "page": "Other"}]}

        local_Agent.page_types_of(step_plan, {"portal_detail_report-html": "Widget Detail", "portal_home": "Home"})

        self.assertEqual([s["page"] for s in step_plan["steps"]], ["Widget Detail", "Home / Country selector", "Other"])
        self.assertEqual(step_plan["steps"][0]["recorded_page"], "portal_detail_report-html")


class TestCrawlForTests(CrawlTestCase):

    def flow_config(self, **extra):
        config = self.config(
            app="flow", start_url=f"{self.base}/flow/index.html",
            inputs={"country": "United States"},
            limits={"max_states_per_page": 15, "max_actions_per_state": 15, "max_depth": 3,
                    "max_minutes_per_page": 5, "action_timeout_ms": 8000},
            pages=[
                {"name": "home-popups", "url": f"{self.base}/flow/index.html", "dismiss_popups": False},
                {"name": "catalogue", "url": f"{self.base}/flow/catalogue.html"},
                {"name": "sensors", "url": f"{self.base}/flow/sensors.html"},
                {"name": "product", "url": f"{self.base}/flow/product.html"},
            ],
        )
        config.update(extra)
        return config

    def crawl(self, folder="crawl", **extra):
        crawler.crawl_pages(self.flow_config(**extra), self.tmp / folder, browser=self.browser)
        return self.tmp / folder

    def test_popups_kept_are_crawled_as_states(self):
        out = self.crawl()
        states = json.loads((out / "home-popups" / "states.json").read_text(encoding="utf-8"))
        transitions = json.loads((out / "home-popups" / "transitions.json").read_text(encoding="utf-8"))
        report = json.loads((out / "home-popups" / "crawl_report.json").read_text(encoding="utf-8"))

        self.assertEqual(report["popups_closed"], [])
        first = json.dumps(scan_text(out / "home-popups" / states[0]["scan"]))
        self.assertIn("We deliver to Norway", first)                         # the popup is in the first state
        first_state = [t for t in transitions if t["from_state"] == states[0]["state_id"]]
        offers = next(t for t in first_state if t["action"].get("name") == "Show offers")
        self.assertEqual(offers["reason"], "behind a popup")              # the popup in front blocks it
        self.assertTrue(any(t["status"] == "link" and t["action"].get("name") == "Catalogue" for t in first_state))
        by_name = {t["action"].get("name"): t for t in transitions}
        chosen = by_name["United States"]
        self.assertEqual(chosen["status"], "ok")                          # 5th of 5 options: tried (inputs)
        self.assertEqual(chosen["to_state"], chosen["from_state"])         # only the currency text changed
        self.assertIn("USD", json.dumps(scan_text(out / "home-popups" / chosen["scan"])))   # its scan is kept

    def test_named_values_are_tried_first_and_kept_when_sampled(self):
        config = {"inputs": {"country": "United States"}}
        def button(name, n):
            return {"key": f"b{n}", "element": {
                "tag": "button", "role": "button", "accessibleName": name,
                "cssPath": f"#countries > ul > li:nth-of-type({n}) > button",
                "selectors": [{"selector": f"#b{n}", "kind": "id", "unique": True}]}}
        scan = {"meta": {"url": "http://x/"}, "elements": [button(name, n) for n, name in enumerate(
            ["Afghanistan", "Brazil", "Canada", "Denmark", "United States"], 1)]}
        candidates = crawler.candidate_actions(scan, config, "http://x/", sample=3)

        acted = [crawler._name(a["target"]["element"]) for a, d in candidates if d == "act"]
        self.assertEqual(acted[0], "United States")
        self.assertEqual(len(acted), 3)

    def test_listed_pages_are_always_full(self):
        config = self.flow_config(site={"max_pages": 6, "use_sitemap": False, "page_types": {"full_pages_per_type": 1}})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)

        crawled = {e["name"]: e for e in entries if e["status"] == "crawled"}
        self.assertIn("home-popups", crawled)
        self.assertTrue(any(e["url"].endswith("/flow/index.html") and e["name"] != "home-popups"
                            for e in crawled.values()))                    # the plain page too
        for name in ("catalogue", "sensors", "product"):
            self.assertFalse(crawled[name].get("light"), name)

    def test_popup_read_once_then_closed(self):
        # No page entries: the site crawl reads the popup the first time it shows, then closes it.
        config = self.flow_config(pages=[], site={"max_pages": 6, "use_sitemap": False,
                                                   "popup_page_limits": {"max_minutes_per_page": 5}})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)

        crawled = [e for e in entries if e["status"] == "crawled"]
        popup_pages = [e for e in crawled if e["name"].endswith("-popups")]
        self.assertEqual(len(popup_pages), 1, entries)                    # read once
        self.assertTrue(popup_pages[0]["url"].endswith("/flow/index.html"))
        folder = self.tmp / "site" / popup_pages[0]["folder"]
        states = json.loads((folder / "states.json").read_text(encoding="utf-8"))
        self.assertIn("We deliver to Norway", json.dumps(scan_text(folder / states[0]["scan"])))
        transitions = json.loads((folder / "transitions.json").read_text(encoding="utf-8"))
        chosen = next(t for t in transitions if t["action"].get("name") == "United States")
        self.assertEqual(chosen["status"], "ok")                          # its controls tried once
        for entry in crawled:
            if entry is popup_pages[0]:
                continue
            report = json.loads((self.tmp / "site" / entry["folder"] / "crawl_report.json").read_text(encoding="utf-8"))
            first = json.loads((self.tmp / "site" / entry["folder"] / "states.json").read_text(encoding="utf-8"))[0]
            self.assertNotIn("We deliver to Norway", json.dumps(scan_text(self.tmp / "site" / entry["folder"] / first["scan"])),
                             entry["name"])                               # elsewhere: closed, not read again

    def test_scans_follow_the_test_through_the_crawl(self):
        out = self.crawl()
        test_case = {
            "objective": f"Change the country on {self.base}/flow/index.html and open a product.",
            "steps": [
                {"step": 1, "action": "Open", "description": "Open the application."},
                {"step": 2, "action": "Wait", "description": "Wait for the \"We deliver to Norway\" popup to appear."},
                {"step": 3, "action": "Click", "description": "Click on Change your shipping country."},
                {"step": 4, "action": "Verify", "description": "Verify that the currency is \"NOK\"."},
                {"step": 5, "action": "Select", "description": "Select \"United States\" from the country list."},
                {"step": 6, "action": "Verify", "description": "Verify that the currency is \"USD\"."},
                {"step": 7, "action": "Click", "description": "Click on Save & Continue."},
                {"step": 8, "action": "Click", "description": "Click on Catalogue"},
                {"step": 9, "action": "Click", "description": "Click on Sensors"},
                {"step": 10, "action": "Click", "description": "Click on Field Sensor"},
                {"step": 11, "action": "Click", "description": "Click size \"7\""},
            ],
        }
        scans, route, unmatched, bindings, decisions = crawl_scans.select_for_test(test_case, out)

        self.assertEqual(unmatched, [], route)
        pages = [scan.parent.parent.name for scan in scans]
        self.assertEqual(list(dict.fromkeys(pages)), ["home-popups", "catalogue", "sensors", "product"])   # in step order
        texts = [json.dumps(scan_text(scan)) for scan in scans]
        self.assertIn("We deliver to Norway", texts[0])
        usd = next(i for i, text in enumerate(texts) if "USD" in text and "We deliver to Norway" in text)
        catalogue = pages.index("catalogue")
        self.assertLess(usd, catalogue)                                   # the currency change before Catalogue
        self.assertNotIn("We deliver to Norway", texts[catalogue - 1])            # after Save & Continue: popup gone

        # The orchestrator takes them from a crawl folder (scans-dir) without page fields.
        folder = self.tmp / "tests" / "flow_test"
        folder.mkdir(parents=True)
        (folder / "test_case.json").write_text(json.dumps(test_case), encoding="utf-8")
        orchestrator.main(["--test-case", str(folder / "test_case.json"), "--scans-dir", str(out),
                           "--out", str(self.tmp / "generated" / "flow_test"), "--stop-after", "merge",
                           "--run", "none", "--framework", "shop", "--framework-targets", "robot", "--apps-dir", str(self.tmp / "Apps"),])
        report = json.loads((self.tmp / "generated" / "flow_test" / "run_report.json").read_text(encoding="utf-8"))
        self.assertNotIn("error", report)
        self.assertEqual([os.path.normpath(s) for s in report["scans"]], [os.path.normpath(str(s)) for s in scans])
        self.assertTrue(report["crawl_route"])
        merged = json.loads((self.tmp / "generated" / "flow_test" / "merged_elements.json").read_text(encoding="utf-8"))
        self.assertTrue(merged)

    def test_data_values_from_the_crawls_items(self):
        config = self.config(
            app="store", start_url=f"{self.base}/store/results.html",
            limits={"max_states_per_page": 10, "max_actions_per_state": 10, "max_depth": 1,
                    "max_minutes_per_page": 5, "action_timeout_ms": 8000},
            pages=[{"name": "results", "url": f"{self.base}/store/results.html"},
                   {"name": "product", "url": f"{self.base}/store/product.html"}],
        )
        out = self.tmp / "store"
        crawler.crawl_pages(config, out, browser=self.browser)
        test_case = {
            "objective": f"Order a sensor on {self.base}/store/results.html",
            "steps": [
                {"step": 1, "action": "Open", "description": "Open the application."},
                {"step": 2, "action": "Click", "description": "Click on the product ||Heat Sensor||"},
                {"step": 3, "action": "Click", "description": "Click on the size \"7\""},
                {"step": 4, "action": "Click", "description": "Click on \"Add to List\""},
                {"step": 5, "action": "Click", "description": "Click on \"Flow Sensor\""},
                {"step": 6, "action": "Click", "description": "Click on \"Valves\""},
            ],
        }
        scans, route, unmatched, bindings, decisions = crawl_scans.select_for_test(test_case, out)

        self.assertEqual(unmatched, [], route)
        found = {d["step"]: d for d in decisions}
        self.assertEqual((found[2]["source"], found[2]["kind"]), ("marker", "item"))
        self.assertEqual(found[2]["example"]["text"], "field sensor")      # never crawled: a tile stands for it
        self.assertEqual(found[3]["source"], "kind")
        self.assertFalse(found[4]["data"])                                # a single button: a label
        self.assertEqual((found[5]["data"], found[5]["source"]), (True, "crawl"))   # one of 4 product tiles
        self.assertFalse(found[6]["data"])                                # a menu link: a label
        self.assertIn("navigation", found[6]["reason"])
        bound = {b["step"]: b for b in bindings}
        self.assertEqual(bound[2]["key"], found[2]["example"]["key"])
        self.assertIn(3, bound)
        self.assertEqual(scans[0].parent.parent.name, "results")
        self.assertIn("product", [scan.parent.parent.name for scan in scans])   # the example's page

        # The orchestrator: the review file, and the data on the steps the pipeline reads.
        folder = self.tmp / "tests" / "store_test"
        folder.mkdir(parents=True)
        (folder / "test_case.json").write_text(json.dumps(test_case), encoding="utf-8")
        (folder / "data_decisions.json").write_text(json.dumps(
            {"decisions": [{"step": 5, "value": "Flow Sensor", "data": False}]}), encoding="utf-8")
        generated = self.tmp / "generated" / "store_test"
        orchestrator.main(["--test-case", str(folder / "test_case.json"), "--scans-dir", str(out),
                           "--out", str(generated), "--stop-after", "merge", "--run", "none", "--framework", "shop", "--framework-targets", "robot", "--apps-dir", str(self.tmp / "Apps"),])
        report = json.loads((generated / "run_report.json").read_text(encoding="utf-8"))
        self.assertNotIn("error", report)
        review = json.loads((generated / "data_review.json").read_text(encoding="utf-8"))
        by_step = {d["step"]: d for d in review["decisions"]}
        self.assertEqual(by_step[5]["source"], "correction")              # the user's correction wins
        self.assertFalse(by_step[5]["data"])
        steps = {s["step"]: s for s in json.loads((generated / "test_case.bound.json").read_text(encoding="utf-8"))["steps"]}
        self.assertEqual(steps[2]["description"], 'Click on the product "Heat Sensor"')
        self.assertEqual((steps[2]["data"], steps[2]["data_example"]), ("Heat Sensor", "field sensor"))
        self.assertTrue(steps[2]["element"])                              # bound to the example
        self.assertNotIn("data", steps[5])

    def test_crawl_folder_one_level_down(self):
        out = self.crawl(folder="pages/flowapp")
        self.assertTrue(crawl_scans.is_crawl_output(self.tmp / "pages"))
        self.assertEqual(crawl_scans.crawl_roots(self.tmp / "pages"), [out])
        self.assertFalse(crawl_scans.is_crawl_output(self.tmp / "nothing"))


class TestIdentityRoutes(CrawlTestCase):
    """A signed-in test takes the states crawled as its identity; a guest test never does."""

    def setUp(self):
        super().setUp()
        crawler._SECRETS.clear()
        self.credentials = self.tmp / "credentials.json"
        self.credentials.write_text(json.dumps({"user": "qa.user@example.com", "password": "s3cret-Pass"}),
                                    encoding="utf-8")

    def tearDown(self):
        crawler._SECRETS.clear()
        super().tearDown()

    def crawl_both(self):
        account = f"{self.base}/account/index.html"
        config = self.config(
            app="account", start_url=account, deny_actions=["sign out", "change password"],
            credentials_file=str(self.credentials), sessions_dir=str(self.tmp / "sessions"),
            identities={"registered": {
                "login_url": f"{self.base}/account/login.html", "signed_in": {"text": "My Account"},
                "login": [{"type": "fill", "target": {"css": "#email"}, "value": "${secret:user}"},
                          {"type": "fill", "target": {"css": "#password"}, "value": "${secret:password}"},
                          {"type": "click", "target": {"role": "button", "name": "Sign in"}}]}},
            pages=[{"name": "account-guest", "url": account},
                   {"name": "account", "url": account, "identity": "registered"}],
        )
        crawler.crawl_pages(config, self.tmp / "crawl", browser=self.browser)
        return self.tmp / "crawl"

    def case_for(self, objective):
        return {"objective": objective, "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Click", "description": "Click on Show details"},
        ]}

    def test_routes_and_generated_session(self):
        out = self.crawl_both()
        identities = crawl_scans.crawl_identities(out)
        self.assertEqual(list(identities), ["registered"])
        self.assertTrue(identities["registered"].endswith("account_registered.json"))
        config = test_data.load_config()

        self.assertTrue(crawl_scans.crawled_without_user_type(out), "account-guest was crawled with none")

        signed = {**self.case_for(f"Open {self.base}/account/index.html and show the details."),
                  "identity": "registered"}
        identity, why = crawl_scans.test_identity(signed, identities, None, True)
        self.assertEqual(identity, "registered", why)
        scans, route, unmatched, _, _ = crawl_scans.select_for_test(signed, out, config, identity=identity)
        self.assertEqual(unmatched, [], route)
        self.assertEqual({scan.parent.parent.name for scan in scans}, {"account"})

        guest = {**self.case_for(f"Open {self.base}/account/index.html and show the details."), "identity": "none"}
        self.assertEqual(crawl_scans.test_identity(guest, identities, None, True)[0], None)
        scans, route, unmatched, _, _ = crawl_scans.select_for_test(guest, out, config)
        self.assertEqual(unmatched, [2], route)                       # with no user type: the login page
        self.assertNotIn("account", {scan.parent.parent.name for scan in scans})

        # Nothing names it: the build stops at Identify pages and asks.
        unnamed = self.tmp / "tests" / "unnamed"
        unnamed.mkdir(parents=True)
        (unnamed / "test_case.json").write_text(json.dumps(self.case_for("Open the account.")), encoding="utf-8")
        with mock.patch("builtins.print"):
            orchestrator.main(["--test-case", str(unnamed / "test_case.json"), "--scans-dir", str(out),
                               "--out", str(self.tmp / "generated" / "unnamed"), "--stop-after", "route",
                               "--run", "none", "--framework", "shop", "--framework-targets", "robot", "--apps-dir", str(self.tmp / "Apps"),])
        report = json.loads((self.tmp / "generated" / "unnamed" / "run_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["stages"]["route"]["status"], "FAILED")
        self.assertIn("which user type this test runs as", report["error"])

        # The orchestrator: the identity in the report, its session in the generated suite's test case.
        folder = self.tmp / "tests" / "signed_test"
        folder.mkdir(parents=True)
        (folder / "test_case.json").write_text(json.dumps(signed), encoding="utf-8")
        orchestrator.main(["--test-case", str(folder / "test_case.json"), "--scans-dir", str(out),
                           "--out", str(self.tmp / "generated" / "signed_test"), "--stop-after", "merge",
                           "--run", "none", "--framework", "shop", "--framework-targets", "robot", "--apps-dir", str(self.tmp / "Apps"),])
        generated = self.tmp / "generated" / "signed_test"
        report = json.loads((generated / "run_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["identity"]["name"], "registered")
        data_copy = json.loads((generated / "test_case.data.json").read_text(encoding="utf-8"))
        self.assertEqual(data_copy["session"], identities["registered"])
        self.assertEqual(json.loads((generated / "page_types.json").read_text(encoding="utf-8"))["account_account"],
                         "Account")

    def test_the_user_type_is_chosen_never_guessed(self):
        choose = crawl_scans.test_identity
        both = {"rep": None, "admin": None}
        self.assertEqual(choose({"identity": "admin"}, both)[0], "admin")
        self.assertIsNone(choose({"identity": "None"}, both)[0], "none: no user type")
        self.assertEqual(choose({}, both, default="rep")[0], "rep", "the application's default")
        self.assertEqual(choose({"identity": "admin"}, both, default="rep")[0], "admin", "the test case first")
        self.assertIsNone(choose({}, both, default="none")[0])
        self.assertEqual(choose({}, {"rep": None}, without=False)[0], "rep", "the crawl's only choice")
        self.assertEqual(choose({}, {}), (None, "the crawl has no user types"))

        # The objective's words are not read: several choices and nothing names one is a question.
        with self.assertRaises(crawl_scans.UserTypeQuestion) as asked:
            choose({"objective": "A logged in sales rep opens the account."}, both, without=False)
        self.assertIn('"identity" field', str(asked.exception))
        with self.assertRaises(crawl_scans.UserTypeQuestion):
            choose({}, {"rep": None})                       # rep, or the pages crawled with none
        for named in ({"identity": "manager"}, {}):
            with self.assertRaises(crawl_scans.UserTypeQuestion) as asked:
                choose(named, both, default="manager")
            self.assertIn("'manager', which the crawl does not have (its user types: admin, rep)",
                          str(asked.exception))


if __name__ == "__main__":
    unittest.main()
