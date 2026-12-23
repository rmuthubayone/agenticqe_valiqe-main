"""
Waits a step asks for (GAP-04): a time ("Wait for 5 seconds"), an element to show, an element to go; and the
pre-action that reveals a hidden element - a hover when the crawl showed a hover reveals it, else a click. Each is
read from the catalog's words and written by every framework through its map.

    python -m unittest agent.tests.test_step_waits
"""

import os
import sys
import unittest
import unittest.mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import action_map  # noqa: E402
import locator_agent as locator  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import model_builder  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script  # noqa: E402
import plugin_robot  # noqa: E402
import step_reading  # noqa: E402
import test_data  # noqa: E402
import test_model as m  # noqa: E402

FRAMEWORKS = action_map.ui_names()


def element(key, text, scans=(1,), **extra):
    return {"key": key, "tag": "div", "role": "", "text": text, "accessible_name": text, "placeholder": "",
            "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
            "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
            "scans": list(scans), "occurrences": [{"scan": s, "key": key} for s in scans], **extra}


def step(description, action="Wait", number=1):
    return locator.build_step_contexts({"steps": [{"step": number, "action": action,
                                                    "description": description}]}, {})[0]


class TimeWaits(unittest.TestCase):

    def test_a_time_is_a_wait_of_that_time_not_an_element(self):
        for description, seconds in (("Wait for 5 seconds", 5), ("wait 2 minutes", 120), ("Wait 1.5 s", 1.5),
                                     ("Wait for 1 minute 30 seconds", 90), ("Wait 500 ms", 0.5)):
            with self.subTest(description):
                self.assertEqual(locator.classify_action("Wait", description), "WAIT_TIME")
                self.assertEqual(locator.wait_seconds(description), seconds)

    def test_a_wait_for_an_element_stays_one(self):
        self.assertEqual(locator.classify_action("Wait", "Wait for the Saved banner to appear"), "WAIT")
        self.assertIsNone(locator.wait_seconds("Wait for the Saved banner to appear"))
        # a quoted name is the element's, never a time
        self.assertEqual(locator.classify_action("Wait", 'Wait for the "10 s" badge to appear'), "WAIT")

    def test_a_time_naming_an_element_is_a_wait_for_the_element(self):
        """ARC-42: the time must be the whole object of the wait (catalog wait_times lead_words / clause_words)."""
        for description in ("Wait for the 5 seconds banner", "Wait for the 5 seconds banner to disappear"):
            with self.subTest(description):
                self.assertEqual(locator.classify_action("Wait", description), "WAIT")
                self.assertIsNone(locator.wait_seconds(description))
        for description, seconds in (("Wait 5 seconds for the page to load", 5),
                                     ("Wait 1 minute and 30 seconds.", 90), ("Then wait about 2 s", 2)):
            with self.subTest(description):
                self.assertEqual(locator.classify_action("Wait", description), "WAIT_TIME")
                self.assertEqual(locator.wait_seconds(description), seconds)

    def test_the_step_names_no_element_and_needs_no_data(self):
        reading = step_reading.read_step({"step": 1, "action": "Wait", "description": "Wait for 5 seconds"})
        self.assertEqual((reading["action_type"], reading["target"], reading["status"]), ("WAIT_TIME", [], "READY"))
        self.assertIn("WAIT_TIME", test_data.NO_DATA_ACTIONS)

    def test_the_locator_searches_no_element(self):
        with unittest.mock.patch("builtins.print"):
            result = locator.locate_steps(None, [step("Wait for 5 seconds")], [element("five", "5 seconds")])[0]
        self.assertEqual(result["status"], "NOT_REQUIRED")
        self.assertNotIn("element", result)

    def test_the_model_waits_the_time(self):
        plan = {"step": 1, "description": "Wait for 2 minutes", "action": "Wait", "action_type": "WAIT_TIME",
                "status": "NOT_REQUIRED"}
        ops, _ = model_builder.keyword_ops("WAIT_TIME", [plan], [], model_builder.Locators(), [])
        self.assertEqual(ops, [m.op("wait_time", m.text(120))])

    def test_a_project_adds_its_own_units(self):
        catalog = locator.load_action_catalog(extension={"wait_times": {"units": [{"words": ["sekunden"], "seconds": 1}]}})
        self.assertEqual(catalog["wait_units"]["sekunden"], 1.0)


class ElementWaits(unittest.TestCase):

    def test_a_wait_until_gone_waits_for_the_element_to_hide(self):
        for description in ("Wait until the loading spinner disappears", "Wait for the loading spinner to be gone"):
            with self.subTest(description):
                context = step(description)
                self.assertEqual((context["action_type"], context.get("wait_until")), ("WAIT", "hidden"))
                # the words saying what the wait is for name no element
                self.assertEqual(locator.target_tokens(context) - locator.STOPWORDS, {"loading", "spinner"})

    def test_a_wait_until_shown_has_no_until(self):
        self.assertNotIn("wait_until", step("Wait for the Saved banner to appear"))

    def plan(self, **extra):
        return {"step": 1, "description": "Wait", "action": "Wait", "action_type": "WAIT", "status": "MATCH",
                "element": element("spinner", "Loading"), **extra}

    def test_the_model_waits_hidden_or_visible(self):
        hidden, _ = model_builder.keyword_ops("WAIT", [self.plan(wait_until="hidden")], [],
                                              model_builder.Locators(), [])
        shown, _ = model_builder.keyword_ops("WAIT", [self.plan()], [], model_builder.Locators(), [])
        self.assertEqual([op["op"] for op in hidden], ["wait_hidden"])
        self.assertEqual([op["op"] for op in shown], ["wait_visible"])

    def test_the_located_result_keeps_until(self):
        context = step("Wait until the loading spinner disappears")
        with unittest.mock.patch("builtins.print"), \
                crawl_patch.object(locator, "page_reference", return_value=None):
            result = locator.locate_steps(None, [context], [])[0]
        self.assertEqual(result.get("wait_until"), "hidden")


class Reveals(unittest.TestCase):

    MENU = element("menu", "Products", scans=(1, 2))
    ITEM = element("item", "Gloves", scans=(2,))

    def test_a_crawl_hover_reveals_by_hovering(self):
        edges = {2: {"from_scan": 1, "key": "menu", "type": "hover", "added": ["item"]}}
        found, warning = locator.find_reveal_action(None, step("Click on Gloves", "Click"), self.ITEM,
                                                    [self.MENU, self.ITEM], 1, 2, edges)
        self.assertIsNone(warning)
        self.assertEqual((found["action"], found["key"], found["method"]), ("Hover", "menu", "crawl"))

    def test_a_crawl_click_still_reveals_by_clicking(self):
        menu = {**self.MENU, "tag": "button", "role": "button"}
        edges = {2: {"from_scan": 1, "key": "menu", "type": "click", "added": ["item"]}}
        found, _ = locator.find_reveal_action(None, step("Click on Gloves", "Click"), self.ITEM,
                                              [menu, self.ITEM], 1, 2, edges)
        self.assertEqual((found["action"], found["key"]), ("Click", "menu"))

    def ops(self, action):
        plan = {"step": 1, "element": self.ITEM,
                "pre_actions": [{"action": action, "key": "menu", "method": "crawl"}]}
        return model_builder.pre_action_ops(plan, {"menu": self.MENU}, model_builder.Locators())

    def test_the_model_hovers_or_reveals_with_a_click(self):
        self.assertEqual([op["op"] for op in self.ops("Hover")], ["hover"])
        self.assertEqual([op["op"] for op in self.ops("Click")], ["reveal_for"])


class EveryFramework(unittest.TestCase):

    def test_every_map_writes_a_time_wait(self):
        for framework in FRAMEWORKS:
            with self.subTest(framework):
                self.assertIsNotNone(action_map.template(action_map.load(framework), "wait_time"))

    def test_robot_and_typescript_lines(self):
        op = m.op("wait_time", m.text(5))
        self.assertEqual(plugin_robot.emit_keyword([], [op], {})[0], ["    Sleep    5s"])
        self.assertEqual(ts_script.emit_keyword([], [op], {})[0], ['await this.waitTime("5");'])


if __name__ == "__main__":
    unittest.main()
