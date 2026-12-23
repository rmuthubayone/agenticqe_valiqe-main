"""One name per action on the portal screens (UX-01), and the crawl write-calls option on the Crawl configuration screen (SEC-49)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
OLD = ["Orchestrate", "Build automation", "Build jobs", "All build jobs", "Run jobs", "Run results",
       "Framework runs", "Scenario builder", "Script builder"]


def texts():
    for p in list(UI.glob("index.html")) + list((UI / "js").rglob("*.js")):
        yield p, p.read_text(encoding="utf-8")


class Names(unittest.TestCase):
    def test_no_old_name_remains(self):
        found = [(p.name, o) for p, t in texts() for o in OLD if o in t]
        self.assertEqual(found, [])

    def test_new_names_in_menu_and_header(self):
        nav = (UI / "js" / "nav.js").read_text(encoding="utf-8")
        for name in ["Builds", "Runs", "Results", "Suite runs", "Scenarios"]:
            self.assertRegex(nav, r'name: "%s"' % re.escape(name))
        self.assertNotIn("Single-framework scripts", nav, "the screen is removed (owner, 29 Nov)")
        html = (UI / "index.html").read_text(encoding="utf-8")
        self.assertIn('<span class="tl">Build</span>', html)
        self.assertIn('"New build"', (UI / "js" / "app.js").read_text(encoding="utf-8"))

    def test_routes_unchanged(self):
        nav = (UI / "js" / "nav.js").read_text(encoding="utf-8")
        for i in ["builds", "runs", "results", "suites", "scenario"]:
            self.assertIn('id: "%s"' % i, nav)
        self.assertNotIn('id: "onefw"', nav)


class ScenarioPageAndServerTexts(unittest.TestCase):
    def test_scenario_builder_page_uses_the_portal_names(self):
        t = (ROOT / "e2e" / "page" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("Scenario builder", t.replace("(Scenario builder,", ""))
        # the page has no menu of its own: its screens' names come from the edition (config/editions.json), which
        # uses the portal's name for the builder
        self.assertIn("edition.screens", t)
        editions = (ROOT / "config" / "editions.json").read_text(encoding="utf-8")
        self.assertIn('"name": "Scenarios"', editions)
        self.assertNotIn("Scenario builder", editions)

    def test_server_texts_people_read_use_the_new_names(self):
        """Every string of the server code but docstrings, in any case ("run jobs" too). "Scenario Builder"
        stays: the name of the separate application; "Scenario builder" was the portal menu's."""
        found = []
        for p in (ROOT / "qeip").rglob("*.py"):
            for n, text in _strings(p.read_text(encoding="utf-8")):
                if OLD_ANY_CASE.search(text) or "Scenario builder" in text:
                    found.append((p.name, n, text[:80]))
        self.assertEqual(found, [], "old action names in server texts")

    def test_screens_have_no_old_name_in_any_case(self):
        """The screens' texts (comments aside) in any case: "a run job", "build job(s) queued"."""
        found = []
        for p, t in texts():
            for n, line in enumerate(t.splitlines(), 1):
                code = line.strip()
                if code.startswith(("//", "*", "/*", "<!--")):
                    continue
                if OLD_ON_SCREENS.search(code):
                    found.append((p.name, n, code[:80]))
        self.assertEqual(found, [], "old action names on the screens")


# the old names in any case; on the screens "orchestrate" is also an icon's id ("Orchestrate": OLD above)
OLD_ANY_CASE = re.compile(r"\b(run jobs?|framework runs?|build jobs?|orchestrate|script builder)\b", re.I)
OLD_ON_SCREENS = re.compile(r"\b(run jobs?|framework runs?|build jobs?|script builder)\b", re.I)


def _strings(source):
    """(line, text) of a module's string constants, docstrings left out (not shown to people)."""
    import ast
    tree = ast.parse(source)
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.lineno, node.value


class WriteCallsOption(unittest.TestCase):
    def test_crawl_configuration_shows_the_option_with_a_warning(self):
        t = (UI / "js" / "views" / "health.js").read_text(encoding="utf-8")
        self.assertIn("allow_write_requests", t)
        self.assertIn("Allow write calls while exploring", t)
        self.assertIn("Warning:", t)


if __name__ == "__main__":
    unittest.main()
