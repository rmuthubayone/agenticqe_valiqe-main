"""
Keyword usage (4.9.9) on a mini framework: which keywords each test uses, directly, through other keywords and
in suite / test setup; and, when asked, the keyword steps of the project's Scenario Builder scenarios (one scenario
model, ARC-26 stage 3).

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_builder -v
"""

import json
import unittest

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip.api import Platform  # noqa: E402

WEB = """*** Settings ***
Documentation    Web core.

*** Keywords ***
Web Suite Setup
    No Operation

Web Suite Teardown
    No Operation

Web Click
    [Arguments]    ${element}
    No Operation

Start App Session
    [Arguments]    ${app}    ${role}=${NONE}
    No Operation
"""

DEMO = """*** Settings ***
Resource         ../../Resources/Web/Web.resource
Resource         Pages/DemoHomePage.resource
Resource         Pages/DemoListingPage.resource
Resource         Pages/DemoProductPage.resource
"""

HOME = """*** Settings ***
Resource         ../../../Resources/Web/Web.resource

*** Keywords ***
Open Menu
    Web Click    DemoHomePage.menuButton

Click Boots
    Web Click    DemoHomePage.bootsLink

Verify Home
    No Operation
"""

LISTING = """*** Settings ***
Resource         ../../../Resources/Web/Web.resource

*** Keywords ***
Click Product
    [Arguments]    ${product}
    Web Click    DemoListingPage.productLink
"""

PRODUCT = """*** Settings ***
Resource         ../../../Resources/Web/Web.resource

*** Keywords ***
Read Price
    ${price}=    Set Variable    10
    RETURN    ${price}

Add To Bag
    [Arguments]    ${size}    ${price}    ${gift}=no
    Web Click    DemoProductPage.addButton

Verify Product
    No Operation
"""

SUITE = """*** Settings ***
Resource          ../../Demo.resource
Suite Setup       Web Suite Setup
Suite Teardown    Web Suite Teardown
Test Setup        Start App Session    demo    shopper

*** Test Cases ***
Buy
    ${product}=    Get Data    Product
    ${size}=    Get Data    Size
    Click Boots
    Click Product    ${product}
    ${p}=    Read Price
    Add To Bag    ${size}    ${p}

Buy Again
    Click Boots
    Click Product    x
"""


class KeywordUsageTests(unittest.TestCase):
    def setUp(self):
        self._e2e_project = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        root = self.paths.repo
        for rel, text in (("Resources/Web/Web.resource", WEB), ("Apps/demo/Demo.resource", DEMO),
                          ("Apps/demo/Pages/DemoHomePage.resource", HOME), ("Apps/demo/Pages/DemoListingPage.resource", LISTING),
                          ("Apps/demo/Pages/DemoProductPage.resource", PRODUCT), ("Apps/demo/Tests/shop/Buy.robot", SUITE)):
            helpers.write(root / rel, text)
        self.p = Platform(self.paths, start_threads=False)
        # the project's scenario folder: its framework is the platform's
        self.folder = root / "Scenario Folder"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Demo": {"path": str(self.paths.framework)}}})
        helpers.write(self.folder / "Scenarios" / "Buy boots.json", {"name": "Buy boots", "steps": [
            {"id": "demo1", "framework": "Demo", "keywords": [{"keyword": "Open Menu"}]}]})
        self.p.settings.save({"scenario.project": str(self.folder)})

    def tearDown(self):
        self.p.close()
        e2e.config.use_project(self._e2e_project)
        self._repo.__exit__(None, None, None)

    def test_keyword_usage(self):
        u = self.p.keyword_usage.usage(include_scenarios=True)
        by_kw = {k["name"]: k for k in u["keywords"]}
        self.assertEqual(by_kw["Click Boots"]["direct"], 2)
        web_click = {(x["name"], x["how"], x["via"]) for x in by_kw["Web Click"]["uses"]}
        self.assertIn(("Buy", "through", "Click Boots"), web_click)
        self.assertEqual({x["how"] for x in by_kw["Web Suite Setup"]["uses"]}, {"suite setup"})
        self.assertEqual({x["how"] for x in by_kw["Start App Session"]["uses"]}, {"test setup"})
        self.assertIn(("Buy boots", "through", "Open Menu"), web_click, "a scenario's keyword step counts")
        self.assertEqual([(x["name"], x["how"]) for x in by_kw["Open Menu"]["uses"] if x["kind"] == "scenario"],
                         [("Buy boots", "direct")])
        self.assertEqual(by_kw["Verify Home"]["uses"], [])
        buy = next(c for c in u["cases"] if c["name"] == "Buy")
        self.assertEqual(buy["keywords"][0]["depth"], 0)
        self.assertEqual(u["counts"]["scenarios"], 1)
        self.assertEqual(self.p.keyword_usage.usage()["counts"]["scenarios"], 0, "scenarios only when asked")
        csv_text = self.p.keyword_usage.csv(True).decode("utf-8-sig")
        self.assertIn("Buy,test,Apps", csv_text.replace("\\", "/"))
        self.assertIn("Buy boots,scenario,", csv_text)
        self.assertIn("Verify Home", csv_text)
        json.dumps(u)


class TesterWordsOnTheScreen(unittest.TestCase):
    def test_the_engineer_settings_sit_behind_an_advanced_part_in_plain_words(self):
        """UX-34: 'independent' and 'pool' are not on a tester's screen as such; the settings are under Advanced."""
        folder = helpers.PLATFORM / "ui" / "js" / "views" / "e2e"
        # the editor is scenarios.js and the pieces in editor/ (every word is checked over all of them)
        files = [folder / "scenarios.js"] + sorted((folder / "editor").glob("*.js"))
        text = "\n".join(f.read_text(encoding="utf-8") for f in files)
        start = text.index("data-indep")
        shown = text[text.rindex("<details", 0, start):text.index("</details>", start)]
        self.assertIn("Advanced", shown)
        self.assertIn("data-pool", shown)
        for engineer_word in ("Independent", "Pool of rows", "Shared with"):
            self.assertNotIn(engineer_word, text)


if __name__ == "__main__":
    unittest.main()
