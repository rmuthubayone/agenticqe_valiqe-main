"""
The framework action maps (framework_maps/*.json, action_map.py), the element kinds (element_kind.py) and the Robot
plug-in (plugin_robot.py): each language's code is written from the test model with the framework's own map - a
framework with other keywords is a change of its map - and the Robot written that way is the Robot the generator
writes, line for line, on every test the pipeline has built.
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
for _path in (_SRC, str(Path(__file__).resolve().parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import action_map  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script  # noqa: E402
import plugin_robot  # noqa: E402
import test_model as m  # noqa: E402
from element_kind import KINDS, element_kind  # noqa: E402
from test_plugin_playwright_ts import built_tests  # noqa: E402


class RobotLayoutIsMapData(unittest.TestCase):
    """ARC-68: the Web layer's keywords and file the Robot writer uses are the map's "layout", not the writer's."""

    def test_the_writer_reads_the_layout_keywords_from_the_map(self):
        import types
        import publish_engine as pe
        page = types.SimpleNamespace(name="Cart", locators={}, tests=set(), methods={}, flows={})
        amap = json.loads(json.dumps(action_map.load("robot-web")))
        default = pe.RobotWriter("shop", "Shop", amap=amap).page_file("Cart", page, {})[0]
        self.assertIn("Resource         ../../../../Resources/Web/Web.resource", default, "as the writer always wrote it")
        amap["layout"]["resource"] = "../Other/Layer.resource"
        other = pe.RobotWriter("shop", "Shop", amap=amap).page_file("Cart", page, {})[0]
        self.assertIn("Resource         ../Other/Layer.resource", other)
        self.assertNotIn("Web.resource", other)
        for key in ("suite_setup", "suite_teardown", "test_teardown", "session", "saved_session", "get_data"):
            self.assertTrue(action_map.load("robot-web")["layout"][key], key)

    def test_a_partial_layout_falls_back_key_by_key_and_headers_come_from_it(self):
        import types
        import publish_engine as pe
        page = types.SimpleNamespace(name="Cart", locators={}, tests=set(), methods={}, flows={})
        default = pe.RobotWriter("shop", "Shop").page_file("Cart", page, {})[0]
        amap = json.loads(json.dumps(action_map.load("robot-web")))
        amap["layout"] = {"resource": "../Other/Layer.resource", "header_keywords": "*** Keyword ***"}
        got = pe.RobotWriter("shop", "Shop", amap=amap).page_file("Cart", page, {})[0]
        self.assertIn("Resource         ../Other/Layer.resource", got)
        self.assertIn("*** Keyword ***", got)
        self.assertIn("*** Settings ***", got, "a key the map leaves out is the default's")
        self.assertEqual(default.replace("../../../../Resources/Web/Web.resource", "../Other/Layer.resource")
                         .replace("*** Keywords ***", "*** Keyword ***"), got)


class OnEveryBuiltTest(unittest.TestCase):

    def test_the_robot_written_from_the_model_and_map_is_the_generators(self):
        tests = built_tests()
        if not tests:
            self.skipTest("no generated test in agent/generated")
        amap, compared = action_map.load("robot"), 0
        for test, parts in tests:
            kinds = {locator["name"]: locator.get("kind") for locator in parts["locators"]}
            for keyword in parts["keywords"]:
                if keyword.get("calls"):
                    continue           # a task calling keywords: the flows' level, not an action's
                lines, unmapped = plugin_robot.emit_keyword(keyword["params"], keyword["ops"], kinds, amap,
                                                            keyword.get("notes") or ())
                self.assertEqual(lines, keyword["lines"], f"{test}: {keyword['name']}")
                self.assertEqual(unmapped, [])
                compared += 1
        self.assertGreater(compared, 200)

    def test_every_locator_has_its_elements_kind(self):
        for test, parts in built_tests():
            for locator in parts["locators"]:
                self.assertIn(locator.get("kind"), KINDS, f"{test}: {locator['name']}")


class TheMaps(unittest.TestCase):

    def test_both_maps_write_every_action_of_the_model(self):
        language = {"comment", "unsupported", "resolve", "return", "call"}       # what a language writes itself
        for framework in ("robot", "playwright-ts"):
            amap = action_map.load(framework)
            self.assertEqual(amap["framework"], framework)
            missing = sorted(m.OPS - set(amap["actions"]) - language)
            self.assertEqual(missing, [], framework)

    def test_a_kind_of_its_own_wins_over_any(self):
        amap = {"actions": {"click_as_user": {"*": "Click As User    {0}", "link": "Click Link    {0}"}}}
        self.assertEqual(action_map.template(amap, "click_as_user", "link"), "Click Link    {0}")
        self.assertEqual(action_map.template(amap, "click_as_user", "button"), "Click As User    {0}")
        self.assertIsNone(action_map.template(amap, "hover", "link"))

    def test_the_kind_is_the_first_locators_or_the_resolved_ones(self):
        kinds = {"MENU": "link", "ITEM": "option"}
        self.assertEqual(action_map.kind_of(m.op("reveal_for", m.loc("MENU"), m.loc("ITEM")), kinds), "link")
        self.assertEqual(action_map.kind_of(m.op("click", m.var("item")), kinds, {"item": "ITEM"}), "option")
        self.assertEqual(action_map.kind_of(m.op("press_key", m.text("Enter")), kinds), "*")

    def test_a_customer_framework_is_a_change_of_its_map_only(self):
        # The customer's own keywords: a copy of the map with their lines, nothing else changed.
        folder = Path(tempfile.mkdtemp())
        try:
            own = action_map.load("robot")
            own = {**own, "actions": {**own["actions"],
                                      "click_as_user": {"*": "Click As User    {0}", "link": "Click Link    {0}"},
                                      "fill": {"*": "Type Into Field    {0}    {1}"}}}
            path = folder / "customer.json"
            path.write_text(json.dumps(own), encoding="utf-8")
            ops = [m.op("click_as_user", m.loc("HOME_LINK")), m.op("click_as_user", m.loc("SAVE")),
                   m.op("fill", m.loc("NAME"), m.var("name"))]
            kinds = {"HOME_LINK": "link", "SAVE": "button", "NAME": "textbox"}
            lines, _ = plugin_robot.emit_keyword(["name"], ops, kinds, action_map.load(str(path)))
            self.assertEqual(lines, ["    [Arguments]    ${name}", "    Click Link    ${HOME_LINK}",
                                     "    Click As User    ${SAVE}", "    Type Into Field    ${NAME}    ${name}"])
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_the_same_change_in_the_typescript_map(self):
        own = action_map.load("playwright-ts")
        own = {**own, "actions": {**own["actions"], "click_as_user": {"*": "await this.clickAsUser({0:target})",
                                                                       "link": "await this.followLink({0:target})"}}}
        body, _, unsupported = ts_script.emit_keyword(
            [], [m.op("click_as_user", m.loc("HOME_LINK"))], {"HOME_LINK": ("homeLink", [])}, amap=own,
            kinds={"HOME_LINK": "link"})
        self.assertEqual(body, ['await this.followLink(this.locate("homeLink"));'])
        self.assertEqual(unsupported, [])


class WritingTheModel(unittest.TestCase):

    def test_robot_values_reading_actions_and_notes(self):
        ops = [m.op("get_text", m.loc("TOTAL"), assign="text"), m.op("value_only", m.var("text"), assign="value"),
               m.op("selected_labels", m.loc("SIZE"), assign="sizes"), m.op("return", m.var("value"))]
        lines, unmapped = plugin_robot.emit_keyword([], ops, {}, notes=["a note"])
        self.assertEqual(lines, [                        # the note goes to the build report, not the script (RUL-11)
            "    ${text}=    Get Text    ${TOTAL}",
            "    ${value}=    Evaluate    re.split(' +[·|•] +', $text.split(':', 1)[-1].strip())[0].strip()"
            "    modules=re",
            "    ${options}=    Get Selected Options    ${SIZE}    label",
            "    ${sizes}=    Catenate    SEPARATOR=,${SPACE}    @{options}",
            "    RETURN    ${value}"])
        self.assertEqual(unmapped, [])

    def test_a_click_not_verified_is_written_commented_out_in_each_language(self):
        op = m.op("click_as_user", m.loc("MENU"), disabled=True)
        self.assertEqual(plugin_robot.emit_keyword([], [op], {})[0], ["    # Click As User    ${MENU}"])
        body = ts_script.emit_keyword([], [op], {"MENU": ("menu", [])})[0]
        self.assertEqual(body, ['// await this.clickAsUser(this.locate("menu"));'])

    def test_an_action_missing_its_value_says_it_cannot_run(self):
        op = m.op("fill", m.loc("NAME"), incomplete=True)
        self.assertEqual(plugin_robot.emit_keyword([], [op], {})[0], ["    Fill Text    ${NAME}"])
        body, _, unsupported = ts_script.emit_keyword([], [op], {"NAME": ("name", [])})
        self.assertEqual(unsupported, ["fill without the value it acts with"])
        self.assertTrue(body[0].startswith("throw new Error("))

    def test_an_action_a_map_lacks_is_named_not_dropped(self):
        amap = {"actions": {}}
        lines, unmapped = plugin_robot.emit_keyword([], [m.op("hover", m.loc("X"))], {}, amap)
        self.assertEqual(unmapped, ["hover"])
        self.assertIn("Fail", lines[0])
        _, _, unsupported = ts_script.emit_keyword([], [m.op("hover", m.loc("X"))], {}, amap=amap)
        self.assertEqual(unsupported, ["the action hover (no form in the framework map)"])


class ElementKinds(unittest.TestCase):

    def test_the_kinds_of_common_elements(self):
        cases = [({"tag": "input", "type": "email"}, "textbox"), ({"tag": "input"}, "textbox"),
                 ({"tag": "textarea"}, "textbox"), ({"tag": "input", "type": "submit"}, "button"),
                 ({"tag": "button"}, "button"), ({"tag": "a"}, "link"), ({"tag": "div", "role": "link"}, "link"),
                 ({"tag": "select"}, "dropdown"), ({"tag": "div", "role": "combobox"}, "dropdown"),
                 ({"tag": "input", "type": "checkbox"}, "checkbox"), ({"tag": "input", "type": "radio"}, "radio"),
                 ({"tag": "li", "role": "option"}, "option"), ({"tag": "input", "type": "file"}, "file"),
                 ({"tag": "h1"}, "text"), ({"tag": "div", "attributes": {"contenteditable": "true"}}, "textbox"),
                 ({}, "text")]
        for element, kind in cases:
            self.assertEqual(element_kind(element), kind, element)


class PinnedRequirements(unittest.TestCase):
    """GAP-85: a generated Python or Robot project lists its packages with the versions VALIQE is tested with, the
    ones pyproject.toml pins for the core and the robot extra (a package it does not list may stay without a version)."""

    @staticmethod
    def project_requirements(extras=("robot",)):
        import third_party_notices
        return [r.split(";")[0].strip() for r in third_party_notices.direct_requirements(extras=extras)]

    def root_pins(self):
        return {line.split("==")[0].lower(): line for line in self.project_requirements() if "==" in line}

    def test_the_robot_api_pins_follow_the_robot_extra(self):
        """RUL-24: package_versions.json's Robot entry carries the version of pyproject.toml's robot extra."""
        robot = json.loads((Path(__file__).resolve().parents[1] / "src" / "script_support" / "api" /
                            "package_versions.json").read_text(encoding="utf-8"))["robot"]
        self.assertIn(self.root_pins()["robotframework"], robot)

    def test_the_notices_cover_the_robot_extra(self):
        import third_party_notices
        self.assertIn("robotframework", third_party_notices.python_packages())

    def test_robot_packages_are_not_required_by_the_core_requirements(self):
        """RUL-24: a Playwright project installs the core (pip install .) without Robot Framework; Robot's packages
        are the robot extra."""
        core = " ".join(self.project_requirements(extras=())).lower()
        robot = self.project_requirements(extras=("robot",))[len(self.project_requirements(extras=())):]
        self.assertNotIn("robotframework", core)
        for name in ("robotframework==", "robotframework-browser==", "robotframework-pabot=="):
            self.assertTrue(any(r.lower().startswith(name) for r in robot), name)

    def check(self, lines, where):
        root = self.root_pins()
        for line in lines:
            name = line.split("==")[0].lower()
            if name in root:
                self.assertEqual(line, root[name], f"{where}: {name} is not at the tested version")

    def test_the_playwright_python_map_pins_the_tested_versions(self):
        text = action_map.load("playwright-py")["runtime"]["texts"]["requirements.txt"]
        import script_language
        text = text.replace("{playwright_version}", script_language.playwright_version())  # as publish fills it
        lines = text.split()
        self.check(lines, "playwright-py map")
        self.assertIn("playwright==", text)

    def test_node_ci_installs_from_the_lock_file_when_there_is_one(self):
        """GAP-84: the CI templates of the Node frameworks run npm ci when package-lock.json exists."""
        for name in ("playwright-ts", "playwright-js"):
            text = json.dumps(action_map.load(name))
            self.assertIn("if [ -f package-lock.json ]; then npm ci; else npm install; fi", text, name)
            self.assertNotIn("run: npm install", text, name)

    def test_api_projects_pin_the_tested_versions(self):
        import api_test_generator
        for target in ("robot", "pytest", "playwright"):
            lines = api_test_generator.python_requirements(target).split()
            self.assertTrue(lines)
            self.check(lines, target)
            self.assertTrue(all("==" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
