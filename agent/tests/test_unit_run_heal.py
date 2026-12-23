"""
Unit tests of run heal (run_heal.py), the listener that finds a step's element again while a test
runs: the base selector, the step a selector belongs to, which keywords are healed, and the record
of a heal - with a fake browser and a fake finder (no browser, no model, no Robot run).

    python -m unittest agent.tests.test_unit_run_heal -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import run_heal  # noqa: E402

try:
    import robot.libraries.BuiltIn  # noqa: F401
    HAS_ROBOT = True
except ImportError:
    HAS_ROBOT = False


def element(key, selector, kind="id"):
    return {"key": key, "selector": selector, "selectors": [{"selector": selector, "kind": kind, "unique": True}]}


def build_folder(tmp, locators, steps, parts_name="generated_test.parts.json"):
    out = Path(tmp)
    (out / parts_name).write_text(json.dumps({"locators": locators}), encoding="utf-8")
    (out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
    return out


class FakeBrowser:
    """Element counts per selector; records the calls a heal makes."""

    def __init__(self, counts=None, scan=None):
        self.counts = counts or {}
        self.scan = scan or {"elements": []}
        self.screenshots = []

    def get_element_count(self, selector):
        if selector == "broken":
            raise RuntimeError("bad selector")
        return self.counts.get(selector, 0)

    def evaluate_javascript(self, _, script):
        return json.dumps(self.scan)

    def get_url(self):
        return "https://example.com/form"

    def take_screenshot(self, filename, fullPage):
        self.screenshots.append(filename)


class BaseSelector(unittest.TestCase):
    def test_suffixes_come_off_in_any_order(self):
        self.assertEqual(run_heal.base_selector("#save >> visible=true"), "#save")
        self.assertEqual(run_heal.base_selector("#save >> nth=0"), "#save")
        self.assertEqual(run_heal.base_selector("#save >> visible=true >> nth=0"), "#save")
        self.assertEqual(run_heal.base_selector("#save >> nth=0 >> visible=true"), "#save")
        self.assertEqual(run_heal.base_selector("#save >> nth=1"), "#save >> nth=1", "only what the generator adds")
        self.assertEqual(run_heal.base_selector(5), "5")

    def test_step_selectors(self):
        entry = {"element": {"selector": ".save", "selectors": [{"selector": "#save", "kind": "id"},
                                                                {"selector": "x", "kind": "id", "unique": False}]}}
        self.assertEqual(run_heal.step_selectors(entry), {"#save", ".save"})
        self.assertEqual(run_heal.step_selectors({}), {""})

    def test_load_json_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_heal.load_json(Path(tmp) / "none.json", {"a": 1}), {"a": 1})
            (Path(tmp) / "bad.json").write_text("{", encoding="utf-8")
            self.assertEqual(run_heal.load_json(Path(tmp) / "bad.json", []), [])


class Listener(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        steps = [
            {"step": 1, "status": run_heal.LOCATED, "element": element("save", "#save")},
            {"step": 2, "status": "NO_MATCH"},
            {"step": 3, "label": "3.1", "status": run_heal.LOCATED, "element": element("total", "#total")},
            {"step": 4, "status": run_heal.LOCATED, "element": element("save", "#save")},
        ]
        locators = [{"name": "SAVE", "selector": "#save"}, {"name": "ITEM", "selector": 'text="{{item}}"'}, {"name": "X"}]
        self.out = build_folder(self._tmp.name, locators, steps)
        self.listener = run_heal.run_heal(self.out)

    def tearDown(self):
        self._tmp.cleanup()

    def test_what_it_reads(self):
        self.assertEqual(self.listener.locators, {"#save", 'text="${item}"'}, "as the Robot run writes them")
        self.assertEqual([label for label, _ in self.listener.order], ["1", "3.1", "4"])
        self.assertEqual(self.listener.folder, self.out / "captures" / run_heal.HEAL_DIR)

    def test_step_of_moves_forward(self):
        self.assertEqual(self.listener.step_of("#save >> visible=true"), "1")
        self.assertEqual(self.listener.step_of("#total"), "3.1")
        self.assertEqual(self.listener.step_of("#save"), "4", "the next step on it from where the run is")
        self.assertEqual(self.listener.cursor, 2)
        self.listener.cursor = 3
        self.assertEqual(self.listener.step_of("#total"), "3.1", "else the first step on it")
        self.assertIsNone(self.listener.step_of("#nothing"))

    def test_a_build_without_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            listener = run_heal.run_heal(tmp)
        self.assertEqual((listener.locators, listener.order), (set(), []))

    def test_shows(self):
        browser = FakeBrowser({"#a": 1})
        self.assertTrue(run_heal.run_heal.shows(browser, "#a", wait=0))
        self.assertFalse(run_heal.run_heal.shows(browser, "#b", wait=0))
        self.assertFalse(run_heal.run_heal.shows(browser, "broken", wait=0))

    def heal(self, found, counts):
        browser = FakeBrowser(counts)
        with mock.patch.object(run_heal, "scan_script", return_value="scan()"), \
                mock.patch.object(run_heal.run_repair, "find_again", return_value=found) as find, \
                mock.patch.object(run_heal, "warn") as warn:
            new = self.listener.heal(browser, "3.1", "#total", "Get Text")
        return new, browser, find, warn

    def test_a_heal_is_recorded(self):
        found = {"element": element("sum", ".sum", kind="class"), "by": "code", "why": "same words"}
        new, browser, find, warn = self.heal(found, {".sum >> visible=true": 1})
        self.assertEqual(new, ".sum >> visible=true")
        folder = self.listener.folder / "3.1"
        self.assertEqual(find.call_args.args, (self.out, "3.1", folder / "1.scan.json"))
        record = json.loads((self.listener.folder / run_heal.HEALS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(record["failed"], [])
        heal = record["heals"][0]
        self.assertEqual((heal["label"], heal["old"], heal["new"], heal["key"], heal["by"]),
                         ("3.1", "#total", ".sum >> visible=true", "sum", "code"))
        capture = json.loads((folder / run_heal.CAPTURE_FILE).read_text(encoding="utf-8"))
        self.assertTrue(capture["healed"])
        self.assertTrue((folder / run_heal.SCAN_FILE).exists())
        self.assertEqual(len(browser.screenshots), 1)
        self.assertIn("healed", warn.call_args.args[0])

    def test_nothing_found(self):
        new, _, _, warn = self.heal({"element": None, "why": "no candidate"}, {})
        self.assertIsNone(new)
        record = json.loads((self.listener.folder / run_heal.HEALS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(record["failed"], [{"label": "3.1", "old": "#total", "why": "no candidate"}])
        self.assertIn("not healed", warn.call_args.args[0])

    def test_found_but_not_on_the_page(self):
        new, _, _, _ = self.heal({"element": element("sum", "#sum"), "by": "code", "why": "x"}, {})
        self.assertIsNone(new)
        self.assertIn("does not show on the page", self.listener.record["failed"][0]["why"])

    def test_a_finder_error_fails_the_step_as_before(self):
        with mock.patch.object(run_heal, "scan_script", return_value="scan()"), \
                mock.patch.object(run_heal.run_repair, "find_again", side_effect=KeyError("steps")), \
                mock.patch.object(run_heal, "warn"):
            self.assertIsNone(self.listener.heal(FakeBrowser(), "1", "#save", "Click"))
        self.assertTrue(self.listener.record["failed"][0]["why"].startswith("KeyError"))


@unittest.skipUnless(HAS_ROBOT, "Robot Framework is not installed")
class Hook(unittest.TestCase):
    """start_library_keyword: which Browser keywords are looked at, with Robot's BuiltIn faked."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        out = build_folder(self._tmp.name, [{"name": "SAVE", "selector": "#save"}],
                           [{"step": 1, "status": run_heal.LOCATED, "element": element("save", "#save")}])
        self.listener = run_heal.run_heal(out)

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, name, args, owner=run_heal.BROWSER, browser=None, shown=True):
        data = SimpleNamespace(name=name, args=tuple(args))
        implementation = SimpleNamespace(owner=SimpleNamespace(name=owner))
        builtin = mock.Mock()
        builtin.replace_variables.side_effect = lambda value: value
        builtin.get_library_instance.return_value = browser or FakeBrowser({"#save": 1})
        with mock.patch("robot.libraries.BuiltIn.BuiltIn", return_value=builtin), \
                mock.patch.object(self.listener, "shows", return_value=shown), \
                mock.patch.object(self.listener, "heal", return_value="#new") as heal:
            self.listener.start_library_keyword(data, implementation, None)
        return data, heal

    def test_keywords_left_alone(self):
        for name, args, owner in (("Click", ["#save"], "BuiltIn"), ("Get Element Count", ["#save"], run_heal.BROWSER),
                                  ("Wait For Elements State", ["#save", "hidden"], run_heal.BROWSER),
                                  ("Click", [], run_heal.BROWSER), ("Click", ["#unknown"], run_heal.BROWSER)):
            data, heal = self.call(name, args, owner=owner, browser=FakeBrowser())
            heal.assert_not_called()
            self.assertEqual(data.args, tuple(args))

    def test_a_shown_element_is_not_healed(self):
        data, heal = self.call("Click", ["#save"])
        heal.assert_not_called()

    def test_a_missing_element_is_healed_once_then_replaced(self):
        data, heal = self.call("Click", ["#save", "left"], shown=False)
        heal.assert_called_once()
        self.assertEqual(data.args, ("#new", "left"))
        self.assertEqual(self.listener.healed, {"#save": "#new"})
        data, heal = self.call("Get Text", ["#save"], shown=False)
        heal.assert_not_called()
        self.assertEqual(data.args, ("#new",))

    def test_a_failed_heal_is_not_tried_again(self):
        self.listener.tried.add(("#save", "1"))
        _, heal = self.call("Click", ["#save"], shown=False)
        heal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
