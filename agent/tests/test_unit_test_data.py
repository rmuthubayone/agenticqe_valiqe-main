"""
Unit tests of the test data decisions (test_data.py, test_data.json): the settings file, data
markers, kind words, element shape, corrections and the decision of each quoted value by the
step text alone (rules 1 to 4; no crawl).

    python -m unittest agent.tests.test_unit_test_data -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import state_home  # noqa: E402
import test_data as td  # noqa: E402


def config_file(folder, content):
    path = Path(folder) / "data.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


class TheSettingsFile(unittest.TestCase):
    def test_shipped_settings_are_well_formed(self):
        raw = json.loads(state_home.test_data_file().read_text(encoding="utf-8"))
        config = td.load_config()
        self.assertTrue(config["open"] and config["close"])
        self.assertGreaterEqual(config["min_repeated_items"], 1)
        self.assertNotIn("//", config["kinds"])
        for kind, spec in raw["data_kinds"].items():
            if kind.startswith("//"):
                continue
            self.assertIn(kind, config["kinds"][kind]["step_words"], "a kind names itself")
            self.assertTrue(all(w == w.lower() for w in config["kinds"][kind]["element_words"]))
        self.assertTrue(config["chrome_words"])

    def test_own_marker_and_extra_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = config_file(tmp, {"marker": {"open": "[[", "close": "]]"}, "min_repeated_items": "5",
                                     "data_kinds": {"//": "note", "book": {"step_words": ["Books"]}, "bad": "x"}})
            config = td.load_config(path, {"author": {"step_words": ["writer"], "element_words": ["Byline"]},
                                           "book": {"element_words": ["isbn"]}})
        self.assertEqual((config["open"], config["close"], config["min_repeated_items"]), ("[[", "]]", 5))
        self.assertEqual(set(config["kinds"]), {"book", "author"})
        self.assertEqual(config["kinds"]["book"], {"step_words": {"book", "books"}, "element_words": {"book", "isbn"}})
        self.assertEqual(config["kinds"]["author"]["element_words"], {"author", "byline"})
        self.assertEqual(config["chrome_words"], set())

    def test_default_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = td.load_config(config_file(tmp, {}))
        self.assertEqual((config["open"], config["close"], config["min_repeated_items"]), ("||", "||", 3))

    def test_app_data_kinds_by_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps({"start_url": "https://shop.example.com/",
                                                          "data_kinds": {"book": {}}}), encoding="utf-8")
            (Path(tmp) / "b.json").write_text("{broken", encoding="utf-8")
            case = {"objective": "Buy at https://SHOP.example.com/x", "steps": []}
            self.assertEqual(td.app_data_kinds(case, tmp), {"book": {}})
            other = {"steps": [{"description": "Open https://other.example.com"}]}
            self.assertEqual(td.app_data_kinds(other, tmp), {})
            self.assertEqual(td.app_data_kinds({"steps": []}, tmp), {})


class Markers(unittest.TestCase):
    def setUp(self):
        self.config = {"open": "||", "close": "||", "kinds": {}}

    def test_marked_values(self):
        self.assertEqual(td.marked_values("Click ||Blue Shirt|| then || Red Hat ||", self.config),
                         ["Blue Shirt", "Red Hat"])
        self.assertEqual(td.marked_values("Click |||| now", self.config), [])
        self.assertEqual(td.marked_values(None, self.config), [])

    def test_unmark(self):
        self.assertEqual(td.unmark("Click ||Blue Shirt||.", self.config), 'Click "Blue Shirt".')
        self.assertEqual(td.unmark("Click Save", self.config), "Click Save")

    def test_marker_with_regex_characters(self):
        config = {"open": "[[", "close": "]]", "kinds": {}}
        self.assertEqual(td.marked_values("a [[x.y]] b", config), ["x.y"])

    def test_unmarked_copy(self):
        case = {"objective": "Buy ||Hat||", "expected_results": ["Shows ||Hat||"],
                "steps": [{"description": "Click ||Hat||"}, "junk", {"action": "Open"}]}
        result = td.unmarked_test_case(case, self.config)
        self.assertEqual(result["objective"], 'Buy "Hat"')
        self.assertEqual(result["expected_results"], ['Shows "Hat"'])
        self.assertEqual(result["steps"][0]["description"], 'Click "Hat"')
        self.assertEqual(case["steps"][0]["description"], "Click ||Hat||", "the original is unchanged")


class Kinds(unittest.TestCase):
    def setUp(self):
        self.config = td.load_config()

    def test_kind_before(self):
        self.assertEqual(td.kind_before('Read the "price" of the product "Blue Hat"', "Blue Hat", self.config),
                         "item")
        self.assertIsNone(td.kind_before('Read the "price" of the product "Blue Hat"', "price", self.config))
        self.assertIsNone(td.kind_before("Read the price", "price", self.config))

    def test_step_kind_goes_with_the_nearest_value(self):
        text = 'Click on the "Add" button for the size "7"'
        self.assertEqual(td.step_kind(text, "7", self.config), "size")
        self.assertIsNone(td.step_kind(text, "Add", self.config))
        self.assertIsNone(td.step_kind('Click "Add"', "Add", self.config))

    def test_element_words_and_signature(self):
        element = {"tag": "a", "role": "link", "classes": ["tile", "size-7"], "attributes": {"id": "productTile"},
                   "parent": {"tag": "li", "classes": ["grid-item"]}, "section": {"label": "Results"}}
        self.assertEqual(td.element_words(element),
                         {"tile", "size", "producttile", "grid", "item", "results"})
        same_shape = dict(element, classes=["tile", "size-9"])
        self.assertEqual(td.element_signature(element), td.element_signature(same_shape))
        self.assertNotEqual(td.element_signature(element), td.element_signature(dict(element, tag="button")))

    def test_the_shipped_kinds_name_no_kind_of_shop(self):
        self.assertIn("item", self.config["kinds"])
        self.assertNotIn("product", self.config["kinds"])

    def test_a_kind_recorded_under_its_old_name_is_read_as_the_new_one(self):
        """The general kind of an item was once named "product": a recorded decision or an application's config
        that still says so finds the same kind."""
        self.assertEqual(td.canonical_kind("product"), "item")
        self.assertEqual(td.canonical_kind("size"), "size")
        self.assertTrue(td.matches_kind({"tile"}, "product", self.config))
        config = td.load_config(None, {"product": {"step_words": ["article"], "element_words": ["card"]}})
        self.assertNotIn("product", config["kinds"])
        self.assertIn("article", config["kinds"]["item"]["step_words"])
        self.assertTrue(td.matches_kind({"card"}, "product", config))

    def test_chrome_and_kind_match(self):
        self.assertTrue(td.is_chrome({"section": {"role": "navigation"}}, self.config))
        self.assertTrue(td.is_chrome({"parent": {"classes": ["site-footer"]}}, self.config))
        self.assertFalse(td.is_chrome({"classes": ["product-tile"]}, self.config))
        self.assertTrue(td.matches_kind({"tile"}, "item", self.config))
        self.assertFalse(td.matches_kind({"tile"}, "nonexistent", self.config))


class Corrections(unittest.TestCase):
    def test_load_both_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(td.load_corrections(Path(tmp) / "missing.json"), {})
            path = Path(tmp) / td.CORRECTIONS_FILE
            path.write_text(json.dumps({"decisions": [{"step": 2, "value": " Blue  Hat ", "data": 0},
                                                      {"step": 3, "value": None, "data": True},
                                                      {"step": 4, "value": "x"}, "junk"]}), encoding="utf-8")
            self.assertEqual(td.load_corrections(path), {("2", "blue hat"): False})
            path.write_text(json.dumps([{"step": "5", "value": "Red", "data": True}]), encoding="utf-8")
            self.assertEqual(td.load_corrections(path), {("5", "red"): True})


class Decisions(unittest.TestCase):
    def setUp(self):
        self.config = td.load_config()

    def decide(self, steps, corrections=None):
        return td.settle(td.text_decisions({"steps": steps}, self.config, corrections))

    def test_each_rule(self):
        decisions = self.decide([
            {"action": "Open", "description": 'Open "https://example.com"'},
            {"action": "Click", "description": "Click ||Blue Hat||"},
            {"action": "Type", "description": 'Type "hello" in the "Search" field'},
            {"action": "Click", "description": 'Click on the size "7"'},
            {"action": "Click", "description": 'Click "Save"'},
            {"action": "Verify", "description": "Verify the total equals the price read in step 2"},
            {"action": "Type", "description": 'Type in the "Search" field', "data": "socks"},
        ])
        by_step = {(d["step"], d["value"]): d for d in decisions}
        self.assertNotIn(1, {d["step"] for d in decisions}, "an Open step has no data")
        self.assertEqual(by_step[(2, "Blue Hat")]["source"], "marker")
        self.assertEqual((by_step[(3, "hello")]["source"], by_step[(3, "hello")]["data"]), ("value", True))
        self.assertEqual((by_step[(4, "7")]["source"], by_step[(4, "7")]["kind"]), ("kind", "size"))
        self.assertEqual((by_step[(5, "Save")]["data"], by_step[(5, "Save")]["source"]), (False, "none"))
        self.assertIn("read in step 2", by_step[(6, "the price read in step 2")]["reason"])
        self.assertEqual(by_step[(7, "socks")]["data"], True)

    def test_one_data_value_per_step(self):
        decisions = self.decide([{"action": "Click", "description": 'Click the product "Hat" then the product "Cap"'}])
        self.assertEqual([(d["value"], d["data"]) for d in decisions], [("Hat", True)])

    def test_read_steps(self):
        decisions = self.decide([{"action": "Read", "description": 'Read the "price" of the product ||Blue Hat||'}])
        self.assertEqual([(d["value"], d["data"], d["source"]) for d in decisions],
                         [("price", False, "read"), ("Blue Hat", True, "marker")])

    def test_a_correction_wins(self):
        decisions = self.decide([{"action": "Click", "description": 'Click on the size "7"'}],
                                {("1", "7"): False})
        self.assertEqual((decisions[0]["data"], decisions[0]["source"]), (False, "correction"))

    def test_apply_and_review(self):
        steps = [{"action": "Click", "description": "Click ||Blue Hat||"},
                 {"action": "Type", "description": 'Type "hello" in the "Search" field'},
                 {"action": "Click", "description": 'Click on the size "7"'}]
        decisions = self.decide(steps)
        decisions[2]["example"] = {"text": "9"}
        applied = td.apply_to_test_case({"steps": steps}, decisions, self.config)["steps"]
        self.assertEqual(applied[0]["description"], 'Click "Blue Hat"')
        self.assertEqual(applied[0]["data"], "Blue Hat")
        self.assertNotIn("data", applied[1], "a step's own value is read from the step")
        self.assertEqual((applied[2]["data"], applied[2]["data_kind"], applied[2]["data_example"]), ("7", "size", "9"))
        report = td.review(decisions, self.config, "cases/t1/test_case.json")
        self.assertIn(td.CORRECTIONS_FILE, report["//"])
        self.assertTrue(all(None not in d.values() for d in report["decisions"]))

    def test_data_for_steps_keeps_the_first(self):
        found = td.data_for_steps([{"step": 1, "value": "a", "data": True}, {"step": "1", "value": "b", "data": True},
                                   {"step": 2, "value": "c", "data": False}])
        self.assertEqual(list(found), ["1"])
        self.assertEqual(found["1"]["value"], "a")

    def test_steps_without_value(self):
        missing = td.steps_without_value({"steps": [
            {"step": 1, "action": "Type", "description": 'Type your email in the "Email" field'},
            {"step": 2, "action": "Type", "description": 'Type your email in the "Email" field', "data": "a@example.com"},
            {"step": 3, "action": "Type", "description": 'Type ||a@example.com|| in the "Email" field'},
        ]}, self.config)
        self.assertEqual(missing, [{"step": 1, "described": "your email"}])


if __name__ == "__main__":
    unittest.main()
