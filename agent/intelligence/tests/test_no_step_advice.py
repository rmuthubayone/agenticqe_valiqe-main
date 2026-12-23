"""NEW-196: VALIQE never tells the person to rewrite, reword, edit or change a test case or a scenario's steps. A message
says what is wrong and what VALIQE can do (re-link a value, rebuild the test, choose another test). The advice phrases
are data (below); the source of the portal and the Scenario Builder holds none of them."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = [                     # lower case; each is a way the person was told to change their own test or steps
    "change the step yourself", "edit the step yourself", "edit this scenario on the page",
    "edit them in the scenario", "edit it in the scenario", "edit it in the test case", "change it in the test case",
    "edit this one in the json", "edit it in the json", "rewrite the step", "reword the step", "rewrite your step",
    "change your step", "edit your step", "edit your test case", "change your test case", "rewrite the test case",
    "reword the test case", "change the scenario's steps", "edit the scenario's steps",
    "add it to the scenario data", "map it in the step's", "give it in the test data", "fill it in the scenario's test data",
    "give it to the step that needs it", "re-link the value to it in the scenario editor", "an earlier step must produce it",
    # NEW-212: an empty scenario, an empty editor tab or a template locator was told to add or change steps
    "add a step first", "add steps first", "add steps to compare", "add the tests this scenario runs",
    "add tests from the left", "remove the step instead", "change it in the test or the crawl", "edit the steps (one per line",
]
SKIP = {"tests", "__pycache__", "node_modules", "vendor"}


def sources():
    for folder in ("e2e", "qeip", "ui"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.suffix in (".py", ".js", ".html") and not (SKIP & set(path.relative_to(ROOT).parts)):
                yield path


class NoStepAdviceTests(unittest.TestCase):
    def test_no_text_tells_the_person_to_change_their_steps(self):
        found = []
        for path in sources():
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                low = line.lower()
                found += [f"{path.relative_to(ROOT)}:{n}: {p}" for p in FORBIDDEN if p in low]
        self.assertEqual(found, [], "VALIQE says what is wrong and what it can do, never 'change your step'")

    def test_the_old_text_is_caught(self):
        self.assertTrue(any(p in "no known fix: change the step yourself" for p in FORBIDDEN))
        self.assertTrue(any(p in "edit this scenario on the page" for p in FORBIDDEN))
        for old in ("add it to the scenario data, map it in the step's \"data\"", "give it in the test data, or take it",
                    "fill it in the scenario's test data", "give it to the step that needs it as a variable",
                    "the scenario 'x' has no steps yet: add a step first", "add steps first.",
                    "a test needs at least one line: remove the step instead"):
            self.assertTrue(any(p in old for p in FORBIDDEN), old)

    def test_an_empty_scenario_says_what_is_missing_and_what_valiqe_does(self):
        """NEW-212: a scenario with no steps is said to have none and that VALIQE has nothing to check or run in it."""
        import json
        import tempfile
        import helpers  # noqa: F401  (the platform folder on the path)
        from e2e import config
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Empty.json"
            path.write_text(json.dumps({"name": "Empty", "steps": []}), encoding="utf-8")
            with self.assertRaises(config.EmptyScenario) as caught:
                config.load_scenario(path, {})
        text = str(caught.exception).lower()
        self.assertIn("has no steps yet", text)
        self.assertIn("nothing to check or run", text)
        self.assertFalse([p for p in FORBIDDEN if p in text] or "add " in text, text)

    def test_a_message_without_a_fix_offers_what_valiqe_can_do(self):
        text = (ROOT / "e2e" / "server.py").read_text(encoding="utf-8")
        self.assertIn("re-link a value", text)
        self.assertIn("rebuild the test", text)


if __name__ == "__main__":
    unittest.main()
