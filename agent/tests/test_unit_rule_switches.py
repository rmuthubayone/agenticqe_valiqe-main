"""
Unit tests of the hand-written rule blocks' switches (RUL-08): each block decides as before with its switch on (the
default) and decides nothing with it off; a project's settings set a switch; the reuse of the route and the plan
follows the settings they read, and only those.

    python -m unittest agent.tests.test_unit_rule_switches -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent as la  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import qe_common  # noqa: E402


def element(key, tag="button", role="button", text="", **extra):
    return {"key": key, "tag": tag, "role": role, "text": text, "accessible_name": text,
            "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1], **extra}


def step(description, action="Click", **extra):
    return {"step": 1, "action": action, "action_type": action.upper(), "description": description, **extra}


class Defaults(unittest.TestCase):
    def test_every_switch_is_on_by_default(self):
        for name in ("RULE_NAMED_PLACE", "RULE_VALUE_CELL", "RULE_LINK_LANDING", "RULE_WORD_STEM"):
            self.assertIs(getattr(la, name), True, name)
        for name in ("RULE_PLACE_PHRASES", "RULE_STEP_PHRASES"):
            self.assertIs(getattr(qe_common, name), True, name)


class LocatorBlocks(unittest.TestCase):

    def test_closest_wording_is_no_longer_chosen_by_code(self):
        """Removed by the RUL-08 replay (no step decided otherwise without it): of several candidates the model
        decides, also where the code's closest wording would have chosen without asking."""
        from agent.tests.test_unit_locator_agent import FakeClient
        self.assertFalse(hasattr(la, "RULE_CLOSEST_BY_CODE"))
        steps = la.build_step_contexts({"steps": [{"step": 1, "action": "Click", "description": "Click Archive"}]}, {})
        pool = [element("archive", text="Archive"), element("archiveAll", text="Archive all")]
        client = FakeClient([{"selected_key": "archiveAll", "reason": "the model's choice"}])
        with mock.patch("builtins.print"):
            result = la.locate_steps(client, steps, pool)[0]
        self.assertTrue(client.prompts, "the model is asked")
        self.assertEqual(result["selected_key"], "archiveAll", "its answer stands")

    def test_named_place(self):
        verify = step('Verify that the charges in the daily totals are "$15,000.00"', "Verify",
                      expected_value="$15,000.00")
        posting = element("amount", "td", "", "$15,000.00", section={"role": "region", "label": "Transactions"},
                          parent={"tag": "td", "classes": []}, grandparent={"tag": "tr", "classes": []})
        click = step('Click on the item "4100000008" in the items table')
        printed = element("printed", "span", "", "4100000008", parent={"tag": "dd", "classes": []},
                          grandparent={"tag": "dl", "classes": []})
        self.assertTrue(la.outside_named_section(verify, posting))
        self.assertTrue(la.outside_named_table(click, printed))
        with crawl_patch.object(la, "RULE_NAMED_PLACE", False):
            self.assertFalse(la.outside_named_section(verify, posting))
            self.assertFalse(la.outside_named_table(click, printed))

    def test_value_cell_and_named_field(self):
        verify = step('Verify the application status is "Completed"', "Verify", expected_value="Completed")
        badge = element("badge", "span", "", "Cancelled", attributes={"data-testid": "application-status"})
        status_label = element("statusLabel", "dt", "term", "STATUS", nearby_text="Reference")
        status = element("statusValue", "dd", "definition", "Pending", nearby_text="STATUS")
        changing = step("Verify the transaction status is ||Requires Review||", "Verify",
                        expected_value="Requires Review")
        la.PLACE_ELEMENTS[:] = [badge, status_label, status]
        self.addCleanup(la.PLACE_ELEMENTS.clear)
        self.assertTrue(la.evaluate_named_field(verify, badge))
        self.assertTrue(la.evaluate_value_cell(changing, status))
        with crawl_patch.object(la, "RULE_VALUE_CELL", False):
            self.assertIsNone(la.evaluate_named_field(verify, badge))
            self.assertIsNone(la.evaluate_value_cell(changing, status))

    def test_link_landing(self):
        la.set_scan_pages([{"scan": n, "url": url} for n, url in
                           [(1, "https://app.example/list"), (2, "https://app.example/list"),
                            (3, "https://app.example/item")]])
        self.addCleanup(la.set_scan_pages, [])
        link = element("listLink", "a", "link", "List", href="/list")
        self.assertEqual(la.link_landing(link, 3), 1)
        with crawl_patch.object(la, "RULE_LINK_LANDING", False):
            self.assertIsNone(la.link_landing(link, 3), "off: the timeline stays at the click's state")

    def test_word_stem(self):
        self.assertEqual(la.word_stem("prices"), la.word_stem("price"))
        with crawl_patch.object(la, "RULE_WORD_STEM", False):
            self.assertEqual(la.word_stem("prices"), "prices")
            self.assertNotEqual(la.word_stem("prices"), la.word_stem("price"))


class SentenceBlocks(unittest.TestCase):

    def test_place_phrases(self):
        description = 'Click the "Save" button in the Edit dialog'
        self.assertEqual(qe_common.split_place(description), ('Click the "Save" button', "Edit dialog"))
        self.assertIsNotNone(la.place_relation('Click the "x" button next to "Help"'))
        with mock.patch.object(qe_common, "RULE_PLACE_PHRASES", False):
            self.assertEqual(qe_common.split_place(description), (description, ""))
            self.assertIsNone(la.place_relation('Click the "x" button next to "Help"'))

    def test_step_phrases(self):
        self.assertEqual(qe_common.extract_expected_value("Verify the total is $5.00", "VERIFY"), "$5.00")
        self.assertEqual(qe_common.extract_target("Click on the Save button", "CLICK"), "Save button")
        self.assertEqual(qe_common.read_reference("Verify the total is the price read in step 4")["step"], "4")
        with mock.patch.object(qe_common, "RULE_STEP_PHRASES", False):
            self.assertEqual(qe_common.extract_expected_value("Verify the total is $5.00", "VERIFY"), "")
            self.assertEqual(qe_common.extract_expected_value('Verify "Saved" is shown', "VERIFY"), "Saved",
                             "a quoted value is no phrasing: still read")
            self.assertEqual(qe_common.extract_target("Click on the Save button", "CLICK"),
                             "Click on the Save button")
            self.assertIsNone(qe_common.read_reference("Verify the total is the price read in step 4"))


class FromSettings(unittest.TestCase):
    """A switch is set in the platform's settings (QE_AGENT_OVERRIDES), in a fresh process as a stage runs."""

    def test_a_project_switches_a_block_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({"locator_agent.py": {"RULE_LINK_LANDING": False},
                                            "qe_common.py": {"RULE_PLACE_PHRASES": False,
                                                             "STOPWORDS": ["not a setting"]}}), encoding="utf-8")
            code = ("import json, locator_agent, qe_common; print(json.dumps([locator_agent.RULE_LINK_LANDING, "
                    "locator_agent.RULE_NAMED_PLACE, qe_common.RULE_PLACE_PHRASES, qe_common.RULE_STEP_PHRASES, "
                    "'the' in qe_common.STOPWORDS, qe_common.split_place('Click Save in the dialog')]))")
            env = dict(os.environ, QE_AGENT_OVERRIDES=str(settings), PYTHONIOENCODING="utf-8")
            out = subprocess.run([sys.executable, "-c", code], cwd=_SRC, env=env, capture_output=True, text=True,
                                 check=True).stdout.strip().splitlines()[-1]
        self.assertEqual(json.loads(out), [False, True, False, True, True, ["Click Save in the dialog", ""]],
                         "only the switches set change; qe_common's other constants are no setting")

    def test_every_block_the_replay_switches_off_is_a_setting_of_its_script(self):
        """replay_builds measures a block by switching it off through QE_AGENT_OVERRIDES: each must take effect."""
        import replay_builds
        data = {}
        for file, switch in replay_builds.RULE_BLOCKS.values():
            data.setdefault(file, {})[switch] = False
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps(data), encoding="utf-8")
            pairs = [(file[:-3], switch) for file, switch in replay_builds.RULE_BLOCKS.values()]
            code = ("import json, importlib; print(json.dumps([getattr(importlib.import_module(m), s) for m, s in "
                    f"{pairs!r}]))")
            env = dict(os.environ, QE_AGENT_OVERRIDES=str(settings), PYTHONIOENCODING="utf-8")
            out = subprocess.run([sys.executable, "-c", code], cwd=_SRC, env=env, capture_output=True, text=True,
                                 check=True).stdout.strip().splitlines()[-1]
        self.assertEqual(dict(zip(replay_builds.RULE_BLOCKS, json.loads(out))),
                         {name: False for name in replay_builds.RULE_BLOCKS})


class ReuseFollowsTheSwitches(unittest.TestCase):
    """A stage built with a rule switched otherwise is not reused (its earlier answer was made with the other
    rule); a stage that does not read the switch is."""

    def setUp(self):
        import orchestrator
        self.orchestrator = orchestrator
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = Path(self._tmp.name) / "settings.json"
        self.addCleanup(self._tmp.cleanup)

    def inputs(self, settings, of):
        self.settings.write_text(json.dumps(settings), encoding="utf-8")
        with mock.patch.dict(os.environ, {self.orchestrator.OVERRIDES_ENV: str(self.settings)}):
            return of()

    def test_the_route_reads_the_element_check_and_how_a_step_is_read(self):
        route = lambda: self.orchestrator.settings_input(self.orchestrator.ROUTE_SETTINGS)    # noqa: E731
        self.assertEqual(self.inputs({"supervisor.py": {"SUPERVISE_PLAN": "off"}}, route), {}, "no switch: as before")
        on = self.inputs({"locator_agent.py": {"RULE_NAMED_PLACE": True}}, route)
        off = self.inputs({"locator_agent.py": {"RULE_NAMED_PLACE": False}}, route)
        phrases = self.inputs({"qe_common.py": {"RULE_STEP_PHRASES": False}}, route)
        self.assertNotEqual(on, off)
        self.assertIn("settings_sha256", phrases, "a qe_common switch routes again")
        self.assertTrue(self.orchestrator.changed_inputs({"x": 1, **on}, {"x": 1, **off}))

    def test_the_plan_reads_only_the_part_of_the_locator_it_uses(self):
        plan = lambda: self.orchestrator.plan_settings_input(self.orchestrator.MODEL_STAGE_CODE)    # noqa: E731
        found = self.orchestrator.used_definitions(Path(_SRC) / "locator_agent.py", Path(_SRC) / "local_Agent.py")
        self.assertIsNotNone(found)
        used = found[0]
        self.assertNotIn("RULE_LINK_LANDING", used, "Find elements' own choice: the plan never reads it")
        self.assertEqual(self.inputs({"locator_agent.py": {"RULE_LINK_LANDING": False}}, plan), {},
                         "a switch the plan does not read plans nothing again")
        one = self.inputs({"local_Agent.py": {"MAX_ATTEMPTS": 2}}, plan)
        two = self.inputs({"local_Agent.py": {"MAX_ATTEMPTS": 3}}, plan)
        self.assertNotEqual(one, two, "a setting of the plan's own file still does")
        phrases = self.inputs({"qe_common.py": {"RULE_STEP_PHRASES": False}}, plan)
        self.assertIn("settings_sha256", phrases, "how a step is read: the plan's prompt too")
        self.assertIn("build_step_contexts", used)

    def test_a_kept_plan_needs_the_same_settings(self):
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        out = Path(self._tmp.name)
        case = out / "test_case.expanded.json"
        case.write_text(json.dumps({"steps": [{"step": 1, "action": "Click", "description": "Click on Save.",
                                               "label": "1"}]}), encoding="utf-8")
        (out / self.orchestrator.ROUTE_PAGES_FILE).write_text("{}", encoding="utf-8")
        views = self.orchestrator.plan_step_views(case, out)
        plan = out / "capability_plan.json"
        built = {"code_sha256": {"local_Agent.py": "same"}, "settings_sha256": "with the rule on"}
        plan.write_text(json.dumps({"test_mapping": [{"source_step": 1, "capability": "Click Save", "arguments": {}}],
                                    "pages": [], "metadata": {"built_from": built, "step_views": views}}),
                        encoding="utf-8")
        context = {"out": out, "args": SimpleNamespace(fresh=False), "report": {"stages": {"plan": {}}}}
        with redirect_stdout(io.StringIO()):
            self.assertIsNotNone(self.orchestrator.keep_plan(context, plan, dict(built), views), "the same: kept")
            self.assertIsNone(self.orchestrator.keep_plan(context, plan, dict(built, settings_sha256="off"), views),
                              "other settings: the prompt was another, nothing kept")
            self.assertIsNone(self.orchestrator.keep_plan(
                context, plan, {"code_sha256": built["code_sha256"]}, views), "settings gone: nothing kept")


if __name__ == "__main__":
    unittest.main()
