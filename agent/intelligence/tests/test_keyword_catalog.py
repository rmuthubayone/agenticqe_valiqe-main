"""
Keyword catalog (4.4.10.1) on a mini Robot framework: shared resources, two
applications that both define "Log In", a flow, a page with its locator
file, a test suite with a keyword of its own.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import unittest

import helpers
from qeip.api import Platform

WEB = """*** Settings ***
Documentation    Web core.

*** Keywords ***
Web Click
    [Arguments]    ${element}
    No Operation

Web Fill
    [Arguments]    ${element}    ${value}    ${clear}=${TRUE}
    No Operation
"""

LOGIN_PAGE = """*** Settings ***
Resource         ../../../Resources/Web/Web.resource

*** Keywords ***
Submit Credentials
    [Documentation]    Fills the form and submits it.
    ...    Second line.
    [Arguments]    ${user}    ${password}
    Web Fill    ShopLoginPage.username    ${user}
    IF    $password
        Web Fill    ShopLoginPage.password    ${password}
    END
    Web Click    ShopLoginPage.submit

Select ${size} Size
    Web Click    ShopLoginPage.submit
"""

FLOW = """*** Settings ***
Resource         ../Pages/ShopLoginPage.resource

*** Keywords ***
Buy Product
    [Arguments]    ${product}
    ShopLoginPage.Select 42 Size
    ${price}=    Set Variable    10
    RETURN    ${price}
"""

SHOP = """*** Settings ***
Resource         ../../Resources/Web/Web.resource
Resource         Pages/ShopLoginPage.resource
Resource         Flows/ShopFlow.resource

*** Keywords ***
Log In
    [Arguments]    ${user}    ${password}
    ShopLoginPage.Submit Credentials    ${user}    ${password}
"""

OTHER = """*** Settings ***
Resource         Missing.resource

*** Keywords ***
Log In
    No Operation
"""

SUITE = """*** Settings ***
Resource          ../../Apps/shop/Shop.resource
Suite Setup       My Setup

*** Test Cases ***
Order
    ${product}=    Get Data    Product
    ${user}=    Get Data    User
    ${price}=    Buy Product    ${product}
    Log In    ${user}    secret
    Web Fill    ShopLoginPage.username    ${price}

*** Keywords ***
My Setup
    Log In    a    b
"""


class KeywordCatalogTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        root = self.paths.repo
        helpers.write(root / "Resources" / "Web" / "Web.resource", WEB)
        helpers.write(root / "Apps" / "shop" / "Pages" / "ShopLoginPage.resource", LOGIN_PAGE)
        helpers.write(root / "Apps" / "shop" / "Pages" / "ShopLoginPage.locators.json",
                      {"username": {"name": "Username", "role": "textbox", "primary": "#u"},
                       "password": {"name": "Password", "role": "textbox", "primary": "#p"}})
        helpers.write(root / "Apps" / "shop" / "Flows" / "ShopFlow.resource", FLOW)
        helpers.write(root / "Apps" / "shop" / "Shop.resource", SHOP)
        helpers.write(root / "Apps" / "other" / "Other.resource", OTHER)
        helpers.write(root / "Tests" / "E2E" / "Order.robot", SUITE)
        self.p = Platform(self.paths, start_threads=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def kw(self, c, file_name, name):
        return next(k for f in c["files"] if f["name"] == file_name for k in f["keywords"] if k["name"] == name)

    def test_catalog(self):
        c = self.p.keyword_catalog.catalog()
        self.assertEqual([(f["name"], f["app"], f["kind"]) for f in c["files"]], [
            ("Web.resource", None, "shared"), ("Order.robot", None, "test"),
            ("Other.resource", "other", "app"),
            ("Shop.resource", "shop", "app"), ("ShopFlow.resource", "shop", "flow"),
            ("ShopLoginPage.resource", "shop", "page")], "by application, type, then file name")
        self.assertEqual(c["apps"], ["other", "shop"])
        self.assertEqual(c["counts"]["keywords"], 8)
        self.assertEqual(c["unresolved_imports"], ["Apps\\other\\Other.resource: Missing.resource"]
                         if "\\" in c["files"][0]["file"] else ["Apps/other/Other.resource: Missing.resource"])

        submit = self.kw(c, "ShopLoginPage.resource", "Submit Credentials")
        self.assertEqual([a["name"] for a in submit["args"]], ["${user}", "${password}"])
        self.assertEqual(submit["doc"], "Fills the form and submits it.\nSecond line.")
        self.assertEqual(len(submit["calls"]), 3, "the call inside IF counts")
        self.assertEqual([e["ref"] for e in submit["elements"]], ["ShopLoginPage.username", "ShopLoginPage.password"],
                         "submit is not in the locator file")
        self.assertEqual(submit["tests"], [])
        self.assertEqual(len(submit["tests_indirect"]), 1, "through Log In")

        fill = self.kw(c, "Web.resource", "Web Fill")
        self.assertEqual(fill["args"][2], {"name": "${clear}", "default": "${TRUE}", "spec": "${clear}=${TRUE}"})

        buy = self.kw(c, "ShopFlow.resource", "Buy Product")
        self.assertEqual(buy["returns"], ["${price}"])
        use = buy["used_in_tests"][0]
        self.assertEqual((use["test"], use["args"], use["sources"]), ("Order", ["${product}"], [{"data": "Product"}]))
        self.assertTrue(buy["calls"][0]["resolved"].endswith("::Select ${size} Size"), "embedded argument")

        shop_login = self.kw(c, "Shop.resource", "Log In")
        other_login = self.kw(c, "Other.resource", "Log In")
        self.assertEqual(other_login["used_in_tests"], [], "the suite imports shop only")
        uses = shop_login["used_in_tests"]
        self.assertEqual(uses[0]["sources"], [{"data": "User"}, None])
        self.assertEqual([c_["name"] for c_ in shop_login["called_by"]], ["My Setup"])

        web_fill_use = [u for u in fill["used_in_tests"] if u["test"] == "Order"][0]
        self.assertEqual(web_fill_use["sources"][1], {"step": "Buy Product", "line": 9}, "a value from an earlier step")

        setup = self.kw(c, "Order.robot", "My Setup")
        self.assertEqual(setup["used_in_tests"][0]["where"], "SuiteSetup")

    def test_kwc_d_a_value_read_through_a_suite_keyword_that_wraps_the_data_read_shows_its_column(self):
        helpers.write(self.paths.repo / "Tests" / "E2E" / "Wrapped.robot", """*** Settings ***
Resource          ../../Apps/shop/Shop.resource

*** Test Cases ***
Wrapped
    ${customer}=    Read Customer
    ${both}=    Read Both
    ${plain}=    Compute Total
    ${number}=    Read Order Number
    Log In    ${customer}    ${both}
    Log In    ${number}    x

*** Keywords ***
Read Customer
    ${v}=    Get Data    Customer
    RETURN    ${v}
Read Both
    ${a}=    Get Data    First
    ${b}=    Get Data    Second
    RETURN    ${a}
Compute Total
    RETURN    1
Read Order Number
    ${n}=    Get Data    Customer
    ${order}=    Set Variable    ORD-${n}
    RETURN    ${order}
""")
        c = self.p.keyword_catalog.catalog()
        login = [u for u in self.kw(c, "Shop.resource", "Log In")["used_in_tests"] if u["test"] == "Wrapped"][0]
        self.assertEqual(login["sources"][0], {"data": "Customer"}, "read through the suite keyword that wraps Get Data")
        self.assertEqual(login["sources"][1], {"data": "First"}, "it returns exactly what its first read gave")
        second = [u for u in self.kw(c, "Shop.resource", "Log In")["used_in_tests"] if u["test"] == "Wrapped"][1]
        self.assertEqual(second["sources"][0]["step"], "Read Order Number",
                         "reads one column but returns a derived value: not that column")
        total = [u for u in self.kw(c, "Wrapped.robot", "Compute Total")["used_in_tests"]]
        self.assertEqual(len(total), 1)
        import inspect
        from qeip import keyword_catalog
        self.assertNotIn('"getdata"', inspect.getsource(keyword_catalog), "no second, hardcoded Get Data tracker")

    def test_one_robot_parser_and_one_cache(self):
        """NEW-60: the Keywords catalog reads files through e2e/catalog.py's RobotFile (shared()), not a parser of its own."""
        import inspect
        from e2e import catalog as e2e_catalog
        from qeip import keyword_catalog
        source = inspect.getsource(keyword_catalog)
        for word in ("robot.api", "get_model", "get_resource_model", "robot.parsing", "_parsed", '".robot"', '".resource"'):
            self.assertNotIn(word, source, f"qeip/keyword_catalog.py must not parse Robot files itself ({word})")
        self.assertIs(keyword_catalog.shared, e2e_catalog.shared)
        c = self.p.keyword_catalog.catalog()
        cat = e2e_catalog.shared(self.paths.framework)
        parsed = cat.file(self.paths.framework / "Tests" / "E2E" / "Order.robot")
        self.assertIs(parsed, cat.file(self.paths.framework / "Tests" / "E2E" / "Order.robot"), "one cache of parsed files")
        self.assertIs(e2e_catalog.shared(self.paths.framework), cat, "the catalog's files are the shared one's")
        self.assertTrue(parsed.test_defs and parsed.imports, "line numbers, tests and imports come from RobotFile")
        login = self.kw(c, "Shop.resource", "Log In")
        defined = next(k for k in cat.file(self.paths.framework / "Apps" / "shop" / "Shop.resource").keywords
                       if k.name == "Log In")
        self.assertEqual((login["line"], login["doc"], login["tags"], login["returns"]),
                         (defined.line, defined.doc, defined.tags, defined.returns))

    def test_broken_file_and_settings(self):
        (self.paths.repo / "Tests" / "Bad.robot").write_bytes(b"\x81\xff not utf-8 \xfe")
        c = self.p.keyword_catalog.catalog()
        self.assertEqual(c["counts"]["keywords"], 8, "one file that cannot be read hides nothing else")
        self.assertEqual([e["file"].replace("\\", "/") for e in c["errors"]], ["Tests/Bad.robot"])
        self.p.settings.save({"catalog.resource_dirs": ["Resources"], "catalog.test_dirs": ["Tests"]})
        c = self.p.keyword_catalog.catalog()
        self.assertEqual([f["name"] for f in c["files"]], ["Web.resource", "Order.robot"])


if __name__ == "__main__":
    unittest.main()
