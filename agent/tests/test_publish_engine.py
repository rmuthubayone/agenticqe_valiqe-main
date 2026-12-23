"""
The publish engine (publish_engine.py): the tests' models published as Page Object Model code in three levels -
page methods, flows of one page, tests - in Robot and Playwright TypeScript, each written from the model with its
framework's map; the library's merge rules; files edited by hand kept unless the build discards edits.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
# The selfheal repository beside this one (SELFHEAL_REPO: elsewhere, as from a worktree).
REAL_SELFHEAL = Path(os.environ.get("SELFHEAL_REPO") or Path(__file__).resolve().parents[3] / "selfheal")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import action_map  # noqa: E402
import publish_engine as pe  # noqa: E402
import test_model as m  # noqa: E402


def locator(name, selector, page="Login", kind="textbox"):
    return {"name": name, "selector": selector, "pages": [page], "kind": kind}


def method(name, params, *ops, page="Login"):
    return {"name": name, "page": page, "params": params, "notes": [], "ops": list(ops)}


def flow(name, params, calls, page="Login"):
    return {"name": name, "page": page, "params": [p.lower() for p in params],
            "ops": [m.op("call", m.text(c), *[m.var(a.lower()) for a in args]) for c, args in calls]}


def sign_in_model(test="a", remember=False, extra=()):
    keywords = [method("Open Login", ["url"], m.op("open")),
                method("Enter User", ["user"], m.op("fill", m.loc("USER"), m.var("user"))),
                method("Enter Password", ["password"], m.op("fill", m.loc("PASS"), m.var("password"))),
                method("Click Sign In", [], m.op("click_as_user", m.loc("SIGN_IN")))]
    calls = [("Enter User", ["USER"]), ("Enter Password", ["PASSWORD"])]
    locs = [locator("USER", "#user"), locator("PASS", "#pass"), locator("SIGN_IN", "#go", kind="button")]
    if remember:
        keywords.append(method("Tick Remember", [], m.op("check_as_user", m.loc("REMEMBER"))))
        locs.append(locator("REMEMBER", "#remember", kind="checkbox"))
        calls.append(("Tick Remember", []))
    for index, name in enumerate(extra):
        keywords.append(method(name, [f"v{index}"], m.op("fill", m.loc(f"X{index}"), m.var(f"v{index}"))))
        locs.append(locator(f"X{index}", f"#x{index}"))
        calls.append((name, [f"V{index}"]))
    calls.append(("Click Sign In", []))
    keywords.append(flow("Sign In", [a for _, args in calls for a in args], calls))
    steps = [{"step": 1, "keyword": "Open Login", "page": "Login", "args": ["APP_URL"], "ops": [m.comment("Step 1: open")]},
             {"step": 2, "keyword": "Sign In", "page": "Login", "args": [a for _, args in calls for a in args],
              "ops": [m.comment("Step 2: sign in")]}]
    data = {"APP_URL": "https://shop.example/login", "USER": "ann", "PASSWORD": "pw",
            **{f"V{i}": "x" for i in range(len(extra))}}
    return {"test_name": test, "locators": locs, "keywords": keywords, "steps": steps, "data": data}


class TheLibrary(unittest.TestCase):

    def test_the_three_levels(self):
        library = pe.build_library([("a", sign_in_model())])
        page = library.pages["Login"]
        self.assertEqual(list(page.methods), ["Open Login", "Enter User", "Enter Password", "Click Sign In"])
        self.assertEqual([c["method"] for c in page.flows["Sign In"]["calls"]],
                         ["Enter User", "Enter Password", "Click Sign In"])
        self.assertEqual([c["name"] for s in library.tests[0]["steps"] for c in s["calls"]], ["Open Login", "Sign In"])

    def test_the_same_action_under_another_name_is_one_method(self):
        other = sign_in_model("b")
        other["keywords"][1] = method("Type Username", ["name"], m.op("fill", m.loc("USER"), m.var("name")))
        other["keywords"][-1]["ops"][0]["args"][0] = m.text("Type Username")
        library = pe.build_library([("a", sign_in_model()), ("b", other)])
        self.assertNotIn("Type Username", library.pages["Login"].methods)
        self.assertEqual(library.pages["Login"].flows["Sign In"]["calls"][0]["method"], "Enter User")

    def test_a_flow_with_other_steps_takes_a_switch(self):
        library = pe.build_library([("a", sign_in_model("a")), ("b", sign_in_model("b", remember=True))])
        flow_ = library.pages["Login"].flows["Sign In"]
        self.assertEqual(flow_["flags"], ["with_tick_remember"])
        self.assertEqual([(c["method"], c["when"]) for c in flow_["calls"]],
                         [("Enter User", None), ("Enter Password", None), ("Tick Remember", "with_tick_remember"),
                          ("Click Sign In", None)])
        call = library.tests[1]["steps"][1]["calls"][0]
        self.assertEqual(library.call_args("b", call), [("var", "USER"), ("var", "PASSWORD"), ("bool", True)])
        self.assertEqual(library.call_args("a", library.tests[0]["steps"][1]["calls"][0]),
                         [("var", "USER"), ("var", "PASSWORD"), ("bool", False)])

    def test_past_five_arguments_the_flow_is_told_apart_by_a_word(self):
        library = pe.build_library([("a", sign_in_model("a")),
                                    ("b", sign_in_model("b", extra=("Enter A", "Enter B", "Enter C")))])
        flows = library.pages["Login"].flows
        self.assertEqual(sorted(flows), ["Sign In", "Sign In Enter"], "a word of the methods only it calls (RUL-01)")
        self.assertEqual(library.tests[1]["steps"][1]["calls"][0]["name"], "Sign In Enter")
        self.assertFalse([w for w in library.warnings if "number" in w])
        self.assertTrue(all(len(f["params"]) + len(f["flags"]) <= pe.MAX_FLOW_ARGS for f in flows.values()))

    def test_a_flow_never_calls_another_pages_method(self):
        model = sign_in_model()
        model["keywords"][3]["page"] = "Home"         # Click Sign In is on another page
        library = pe.build_library([("a", model)])
        # Not a flow: its step calls each method on its page, in order - none left out (BUG-108).
        self.assertNotIn("Sign In", library.pages["Login"].flows)
        self.assertEqual([(c["page"], c["name"]) for c in library.tests[0]["steps"][1]["calls"]],
                         [("Login", "Enter User"), ("Login", "Enter Password"), ("Home", "Click Sign In")])
        self.assertTrue(any("stays on one page" in w for w in library.warnings))

    def test_a_steps_own_pre_actions_are_a_method_called_first(self):
        model = sign_in_model()
        model["locators"].append(locator("MENU", "#menu", kind="button"))
        model["steps"][1]["ops"].append(m.op("click_as_user", m.loc("MENU")))
        library = pe.build_library([("a", model)])
        self.assertIn("Reveal For Sign In", library.pages["Login"].methods)
        self.assertEqual([c["name"] for c in library.tests[0]["steps"][1]["calls"]], ["Reveal For Sign In", "Sign In"])
        # The same action as a method the page has: that method, not another one.
        model["steps"][1]["ops"][-1] = m.op("click_as_user", m.loc("SIGN_IN"))
        again = pe.build_library([("a", model)])
        self.assertEqual([c["name"] for c in again.tests[0]["steps"][1]["calls"]], ["Click Sign In", "Sign In"])


class Publishing(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        generated = self.folder / "generated"
        for test, model in (("a", sign_in_model("a")), ("b", sign_in_model("b", remember=True))):
            (generated / test).mkdir(parents=True)
            (generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        self.generated, self.apps = generated, self.folder / "Apps"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self, **kwargs):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"],
                          **kwargs)

    def test_the_layout_and_both_languages_from_the_model(self):
        written, warnings = self.publish()
        names = {p.relative_to(self.apps / "shop").as_posix() for p in written}
        for expected in ("Pages/locators/ShopLoginPage.locators.json", "Pages/Resources/ShopLoginPage.resource",
                         "playwright-ts/pages/methods/ShopLoginPage.ts", "Tests/generated/a.robot",
                         "playwright-ts/tests/b.spec.ts", "Shop.resource", "Data/a.xlsx"):
            self.assertIn(expected, names)
        robot = (self.apps / "shop/Pages/Resources/ShopLoginPage.resource").read_text(encoding="utf-8")
        self.assertIn("Sign In\n    [Documentation]    A flow: Enter User, then Enter Password, then Tick Remember, "
                      "then Click Sign In.\n    [Arguments]    ${user}    ${password}    ${with_tick_remember}=${False}\n"
                      "    Enter User    ${user}\n    Enter Password    ${password}\n"
                      "    IF    ${with_tick_remember}    Tick Remember\n    Click Sign In\n", robot)
        self.assertIn("    Web Fill    ShopLoginPage.user    ${user}", robot)
        ts = (self.apps / "shop/playwright-ts/pages/methods/ShopLoginPage.ts").read_text(encoding="utf-8")
        self.assertIn("async signIn(user: any, password: any, withTickRemember: any = false) {", ts)
        self.assertIn("    if (withTickRemember) await this.tickRemember();", ts)
        spec = (self.apps / "shop/playwright-ts/tests/b.spec.ts").read_text(encoding="utf-8")
        self.assertIn('() => shopLoginPage.signIn(user, password, true));', spec)
        self.assertIn('import { ShopLoginPage } from "../pages/methods/ShopLoginPage";', spec)
        test_a = (self.apps / "shop/Tests/generated/a.robot").read_text(encoding="utf-8")
        self.assertIn("    ShopLoginPage.Sign In    ${user}    ${password}    ${False}", test_a)
        # NEW-320: a fresh data file says where a run gets the password it leaves out; nothing else is said
        self.assertEqual([w for w in warnings if "QE_SECRET_PASSWORD" not in w], [])

    def test_a_file_edited_by_hand_is_kept_unless_edits_are_discarded(self):
        self.publish()
        page = self.apps / "shop/Pages/Resources/ShopLoginPage.resource"
        page.write_text(page.read_text(encoding="utf-8") + "\nMy Own Keyword\n    No Operation\n", encoding="utf-8")
        _, warnings = self.publish()
        self.assertIn("My Own Keyword", page.read_text(encoding="utf-8"))
        self.assertTrue(any("kept, added by you: My Own Keyword" in w for w in warnings), warnings)
        _, warnings = self.publish()
        self.assertIn("My Own Keyword", page.read_text(encoding="utf-8"), "still kept on the next build")
        self.publish(discard_edits=True)
        self.assertNotIn("My Own Keyword", page.read_text(encoding="utf-8"))

    @unittest.skipUnless((REAL_SELFHEAL / "selfheal" / "__main__.py").is_file(), "the selfheal repository is not beside")
    def test_a_change_selfheal_accepted_survives_the_next_build(self):
        # SH-07 rule (a): a run's selfheal Accept on a file a build published is a hand edit to the publisher.
        import subprocess
        self.publish()
        locators = self.apps / "shop/Pages/locators/ShopLoginPage.locators.json"
        self.assertEqual(json.loads(locators.read_text(encoding="utf-8"))["signIn"]["primary"], "#go")
        output = self.folder / "run"
        env = {**os.environ, "PYTHONPATH": str(REAL_SELFHEAL), "PYTHONUTF8": "1"}
        record = ("from selfheal.records import Records; import sys; print(Records(sys.argv[1]).add({"
                  "'kind': '1b', 'kind_name': 'locator change', 'test': 'a', 'healed': True, 'old': '#go', "
                  "'new': '#sign-in', 'raw': '#go', 'root': sys.argv[2], 'adapter': 'playwright-ts', "
                  "'decision': {'by': 'code'}})['id'])")
        made = subprocess.run([sys.executable, "-c", record, str(output), str(self.apps / "shop")], env=env,
                              capture_output=True, text=True, check=True)
        config = self.folder / "selfheal.json"
        config.write_text(json.dumps({"state_dir": str(self.folder / ".selfheal")}), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "selfheal", "decide", str(output), "accept", made.stdout.strip(),
                               "--config", str(config)], env=env, cwd=self.folder, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(locators.read_text(encoding="utf-8"))["signIn"]["primary"], "#sign-in")

        _, warnings = self.publish()
        self.assertEqual(json.loads(locators.read_text(encoding="utf-8"))["signIn"]["primary"], "#sign-in",
                         "the next build keeps selfheal's change")
        self.assertTrue(any("ShopLoginPage.locators.json was edited by hand" in w for w in warnings), warnings)
        self.publish(discard_edits=True)
        self.assertEqual(json.loads(locators.read_text(encoding="utf-8"))["signIn"]["primary"], "#go",
                         "a build that discards edits writes the generated value again")

    def test_app_json_is_the_frameworks_once_written(self):
        self.publish()
        settings = self.apps / "shop" / "app.json"
        settings.write_text('{"baseUrl": {"default": "https://shop.example"}, "loginPath": "/sign-in"}', encoding="utf-8")
        self.publish()
        self.publish()
        self.assertIn("/sign-in", settings.read_text(encoding="utf-8"), "kept, never removed or written again")

    def test_data_in_the_frameworks_format(self):
        # A Robot framework whose config.json says TEST_DATA_FORMAT json gets its data as JSON, kept once written.
        (self.folder / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot"])
        data = self.apps / "shop" / "Data" / "a.json"
        rows = json.loads(data.read_text(encoding="utf-8"))["Data"]
        self.assertEqual(rows, [{"Environment": "QA", "Identifier": "DEFAULT", "User": "ann", "Password": ""}],
                         "NEW-320: a secret's value is never written")
        rows[0]["User"] = "bob"
        data.write_text(json.dumps({"Data": rows}), encoding="utf-8")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot"])
        self.assertEqual(json.loads(data.read_text(encoding="utf-8"))["Data"][0]["User"], "bob", "the framework's")
        self.assertFalse((self.apps / "shop" / "Data" / "a.xlsx").exists())

    def test_a_file_it_never_wrote_is_never_touched(self):
        own = self.apps / "shop/Tests/generated/a.robot"
        own.parent.mkdir(parents=True)
        own.write_text("mine\n", encoding="utf-8")
        _, warnings = self.publish()
        self.assertEqual(own.read_text(encoding="utf-8"), "mine\n")
        self.assertTrue(any("not written by this publisher" in w for w in warnings))


def renamed(model, old, new, value=None):
    """The model as a later build names a data field: variable old is new (its value kept, or value)."""

    model = json.loads(json.dumps(model))
    model["data"] = {(new if k == old else k): (value if k == old and value is not None else v)
                     for k, v in model["data"].items()}
    for step in model["steps"]:
        step["args"] = [new if a == old else a for a in step.get("args") or []]
    return model


def with_step(model, number, words, variable, value):
    """The model with one more step that enters a value (variable) in a field of its own, in those words."""

    model = json.loads(json.dumps(model))
    name = f"Enter {variable.title()}"
    model["keywords"].insert(-1, method(name, ["value"], m.op("fill", m.loc(variable), m.var("value"))))
    model["locators"].append(locator(variable, f"#{variable.lower()}"))
    model["steps"].append({"step": number, "keyword": name, "page": "Login", "args": [variable],
                           "ops": [m.comment(f"Step {number}: {words}")]})
    model["data"][variable] = value
    return model


class MethodNames(unittest.TestCase):
    def test_a_keyword_named_like_a_base_page_method_never_calls_itself(self):
        """BUG-07: "Go Back" and "Reload" are not named goBack / reload (BasePage's, which their bodies call)."""
        from types import SimpleNamespace
        page = SimpleNamespace(methods={"Go Back": {}, "Reload": {}, "Search Boots": {}}, flows={})
        names = pe.ScriptWriter(action_map.load("playwright-ts")).method_names("ShopPage", page)
        self.assertNotIn(names["Go Back"], ("goBack", "reload"))
        self.assertNotIn(names["Reload"], ("goBack", "reload"))
        self.assertEqual(names["Search Boots"], "searchBoots", "other names as before")
        self.assertEqual(len(set(names.values())), 3)


def clicking(test, selector):
    """A test whose one method, "Click Save", clicks the element at selector."""

    return {"test_name": test, "locators": [locator("SAVE", selector, page="Form", kind="button")],
            "keywords": [method("Click Save", [], m.op("click_as_user", m.loc("SAVE")), page="Form")],
            "steps": [{"step": 1, "keyword": "Click Save", "page": "Form", "args": [], "ops": []}], "data": {}}


class StableNames(unittest.TestCase):
    """BUG-08: method (and locator) names do not depend on the order tests are built in."""

    def names(self, library):
        page = library.pages["Form"]
        return {n: json.dumps(meth["ops"]) for n, meth in page.methods.items()}, \
            {n: loc["selector"] for n, loc in page.locators.items()}

    def test_the_same_models_in_any_order_get_the_same_names(self):
        models = [("m", clicking("m", "#save")), ("b", clicking("b", "#save-draft"))]
        self.assertEqual(self.names(pe.build_library(models)), self.names(pe.build_library(models[::-1])))

    def test_a_new_test_that_sorts_first_does_not_take_a_published_name(self):
        first = pe.build_library([("m", clicking("m", "#save"))])
        record = first.names_record()
        later = pe.build_library([("a", clicking("a", "#save-draft")), ("m", clicking("m", "#save"))], record)
        methods, locators = self.names(later)
        self.assertEqual(locators["SAVE"], "#save", "the published locator keeps its name")
        self.assertIn('"SAVE"', methods["Click Save"], "the published method keeps its name and body")
        self.assertEqual(len(methods), 2)
        self.assertEqual(len(pe.build_library([("a", clicking("a", "#save-draft"))]).pages["Form"].methods), 1)

    def test_publish_keeps_the_names_from_build_to_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"

            def build(*tests):
                for test, selector in tests:
                    (generated / test).mkdir(parents=True, exist_ok=True)
                    (generated / test / "generated_test.parts.json").write_text(
                        json.dumps(clicking(test, selector)), encoding="utf-8")
                pe.publish("shop", "Shop", generated, apps, "generated_test", ["robot"])
                return (apps / "shop" / "Pages" / "Resources" / "ShopFormPage.resource").read_text(encoding="utf-8")

            before = build(("m", "#save"))
            self.assertIn("Click Save\n", before)
            after = build(("a", "#save-draft"))
            test_m = (apps / "shop" / "Tests" / "generated" / "m.robot").read_text(encoding="utf-8")
            self.assertIn("ShopFormPage.Click Save\n", test_m.replace("    \n", "\n") + "\n")
            self.assertIn("ShopFormPage.save", after.split("Click Save\n", 1)[1].split("\n\n", 1)[0])
            self.assertTrue((apps / "shop" / pe.NAMES_RECORD).exists())



def reading(test, selector=None, name="Read Signing Code"):
    """A test whose one step reads a value and hands it on; no selector: published failing with no element."""

    ops = ([m.op("get_text", m.loc("CODE"), assign="value"), m.op("return", m.var("value"))] if selector
           else [m.op("fail", m.text("No element located"))])
    return {"test_name": test, "locators": [locator("CODE", selector, page="Form", kind="text")] if selector else [],
            "keywords": [method(name, [], *ops, page="Form")],
            "steps": [{"step": 1, "keyword": name, "page": "Form", "args": [], "assign": "READ_SIGNING_CODE",
                       "action": "Read", "ops": [m.comment('Step 1: Read the "Signing code"')]}], "data": {}}


class ReservedNames(unittest.TestCase):
    """NEW-126: a reservation keeps names stable; it never pushes a step's own newer version aside."""

    def methods(self, library):
        return {n: [op["op"] for op in meth["ops"]] for n, meth in library.pages["Form"].methods.items()}

    def test_a_step_first_published_failing_then_with_its_element_keeps_its_plain_name(self):
        record = pe.build_library([("p", reading("p"))]).names_record()
        later = pe.build_library([("p", reading("p", "#root span.mono"))], record)
        self.assertEqual(self.methods(later), {"Read Signing Code": ["get_text", "return"]})
        self.assertEqual(later.warnings, [])

    def test_a_stale_reservation_is_released_and_a_name_a_clash_made_gives_way(self):
        failing = pe.build_library([("p", reading("p"))]).names_record()["Form"]["methods"]
        found = pe.build_library([("p", reading("p", "#root span.mono"))]).names_record()["Form"]["methods"]
        record = {"Form": {"locators": {}, "methods": {**failing, **{k: "Read Signing Code Mono" for k in found}}}}
        self.assertEqual(list(pe.released([("p", reading("p", "#root span.mono"))], record)["Form"]["methods"]),
                         list(found), "the failing body no test publishes gives its name back")
        later = pe.build_library([("p", reading("p", "#root span.mono"))], record)
        self.assertEqual(list(self.methods(later)), ["Read Signing Code"])
        self.assertEqual(list(later.names_record()["Form"]["methods"].values()), ["Read Signing Code"])

    def test_a_test_kept_as_edited_by_hand_keeps_calling_the_old_name(self):
        found = pe.build_library([("p", reading("p", "#root span.mono"))]).names_record()["Form"]["methods"]
        record = {"Form": {"locators": {}, "methods": {k: "Read Signing Code Mono" for k in found}}}
        later = pe.build_library([("p", reading("p", "#root span.mono"))], record, kept={"p"})
        self.assertEqual(list(self.methods(later)), ["Read Signing Code Mono"])

    def test_a_reservation_another_test_still_publishes_holds(self):
        record = pe.build_library([("q", reading("q"))]).names_record()
        later = pe.build_library([("p", reading("p", "#root span.mono")), ("q", reading("q"))], record)
        names = self.methods(later)
        self.assertEqual(names["Read Signing Code"], ["fail"], "the published body keeps its reserved name")
        self.assertEqual(len(names), 2)
        self.assertFalse(any("Mono" in n for n in names), names)

    def test_a_step_that_hands_on_a_value_is_named_by_its_own_keyword_in_the_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            for test, model in (("p", reading("p", "#root span.mono")), ("a", reading("a"))):
                (generated / test).mkdir(parents=True)
                (generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            pe.publish("shop", "Shop", generated, apps, "generated_test", ["playwright-ts"])
            spec = (apps / "shop" / "playwright-ts" / "tests" / "p.spec.ts").read_text(encoding="utf-8")
        # Its page method is told apart from a's on the page; the step - and the value it hands on - keeps its name.
        self.assertIn('await step(page, "1", "Read Signing Code", () => shopFormPage.readSigningCodeValue()', spec)


class HandedOnNames(unittest.TestCase):
    """NEW-244: the name a test hands a value on under is its contract with the scenarios that use it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def model(self, test, model):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def publish(self, test=None):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["playwright-ts", "robot"],
                          test=test)

    def spec(self, test):
        return (self.app / "playwright-ts" / "tests" / f"{test}.spec.ts").read_text(encoding="utf-8")

    def robot(self, test):
        return (self.app / "Tests" / "generated" / f"{test}.robot").read_text(encoding="utf-8")

    def record(self):
        return json.loads((self.app / pe.NAMES_RECORD).read_text(encoding="utf-8"))

    def as_published_earlier(self, test, old, new):
        """The test's file as an earlier publish wrote it (label old for new), before the record kept names."""
        path = self.app / "playwright-ts" / "tests" / f"{test}.spec.ts"
        path.write_text(self.spec(test).replace(f'"{new}"', f'"{old}"'), encoding="utf-8")
        files, methods = pe.read_manifest(self.app)
        files[path.relative_to(self.app).as_posix()] = pe.digest(path.read_text(encoding="utf-8"))
        pe.write_manifest(self.app, files, methods)
        record = self.record()
        record.pop(pe.handed_on.HANDED_ON)
        (self.app / pe.NAMES_RECORD).write_text(json.dumps(record), encoding="utf-8")

    def test_a_rebuild_of_one_test_leaves_another_tests_handed_on_names_as_they_were(self):
        self.model("p", reading("p", "#root span.mono"))
        self.model("q", reading("q", "#q .code"))
        self.publish()
        # q was published when the engine named its step otherwise (a naming rule changed since): it hands its
        # value on as "Read Signing Code Mono", which the scenarios use.
        self.as_published_earlier("q", "Read Signing Code Mono", "Read Signing Code")
        written, warnings = self.publish(test="p")
        self.assertIn('await step(page, "1", "Read Signing Code Mono"', self.spec("q"))
        self.assertNotIn("playwright-ts/tests/q.spec.ts", {w.relative_to(self.app).as_posix() for w in written},
                         "q's file is not written again: nothing of its own changed")
        self.assertFalse([w for w in warnings if "q (not built now)" in w or "hands its value on" in w], warnings)
        self.assertEqual(self.record()[pe.handed_on.HANDED_ON]["q"]["1"]["keyword"], "Read Signing Code Mono")
        # A later rebuild of q itself keeps it too.
        written, warnings = self.publish(test="q")
        self.assertIn('await step(page, "1", "Read Signing Code Mono"', self.spec("q"))

    def test_a_rebuild_keeps_the_name_and_the_variable_when_the_build_names_the_same_step_otherwise(self):
        self.model("p", reading("p", "#root span.mono"))
        self.publish(test="p")
        renamed = reading("p", "#root span.mono", name="Read Code")
        renamed["steps"][0]["assign"] = "READ_CODE"
        self.model("p", renamed)
        _, warnings = self.publish(test="p")
        self.assertIn('await step(page, "1", "Read Signing Code"', self.spec("p"))
        self.assertIn("${READ_SIGNING_CODE}=", self.robot("p"), "a Robot test's variable (a capture names it) stays")
        self.assertFalse([w for w in warnings if "hands its value on" in w], warnings)

    def test_a_changed_step_changes_its_name_and_the_build_says_so(self):
        self.model("p", reading("p", "#root span.mono"))
        self.publish(test="p")
        changed = reading("p", "#root span.mono", name="Read Approval Code")
        changed["steps"][0]["ops"] = [m.comment('Step 1: Read the "Approval code"')]
        self.model("p", changed)
        _, warnings = self.publish(test="p")
        self.assertIn('await step(page, "1", "Read Approval Code"', self.spec("p"))
        line = next(w for w in warnings if "hands its value on" in w)
        self.assertIn("'Read Approval Code', no longer as 'Read Signing Code' (its step changed)", line)
        self.assertIn("each with Re-link", line)
        entry = self.record()[pe.handed_on.HANDED_ON]["p"]["1"]
        self.assertEqual((entry["was"], entry["was_variables"]), (["Read Signing Code"], []),
                         "the step's own variable was not changed by the build")

    def test_a_value_a_person_renames_is_handed_on_under_that_name_and_reported(self):
        self.model("p", reading("p", "#root span.mono"))
        self.publish(test="p")
        folder = self.generated / "p"
        self.assertEqual([(v["step"], v["label"], v["variable"], v["asked"]) for v in pe.handed_on.values_in(folder)],
                         [("1", "Read Signing Code", "READ_SIGNING_CODE", None)])
        for refused in ("", "9 Lives", "Code; drop", "Signing Code"):
            with self.subTest(name=refused), self.assertRaises(ValueError):
                pe.handed_on.ask(folder, "1", refused)
        with self.assertRaises(KeyError):
            pe.handed_on.ask(folder, "7", "Approval Code")
        self.assertEqual(pe.handed_on.ask(folder, "1", "Approval Code"),
                         {"step": "1", "from": "Read Signing Code", "to": "Read Approval Code"})
        self.assertIn('"Read Signing Code"', self.spec("p"), "nothing is published by the ask itself")
        _, warnings = self.publish(test="p")
        self.assertIn('await step(page, "1", "Read Approval Code"', self.spec("p"))
        self.assertIn("${READ_APPROVAL_CODE}=", self.robot("p"), "the Robot variable takes the new name too")
        self.assertNotIn("READ_SIGNING_CODE", self.robot("p"))
        line = next(w for w in warnings if "hands its value on" in w)
        self.assertIn("'Read Approval Code', no longer as 'Read Signing Code' (a person renamed it)", line)
        renames = pe.handed_on.renames_of(self.app / "playwright-ts" / "tests" / "p.spec.ts")
        self.assertEqual(renames, {"keyword": {"Read Signing Code": "Read Approval Code"},
                                   "variable": {"READ_SIGNING_CODE": "READ_APPROVAL_CODE"},
                                   "moved": {"keyword": {}, "variable": {}}})
        self.assertEqual(pe.handed_on.renames_of(self.app / "Tests" / "generated" / "p.robot"), renames,
                         "the same for every framework's test file")
        _, warnings = self.publish(test="p")             # the next rebuild keeps the person's name
        self.assertIn('await step(page, "1", "Read Approval Code"', self.spec("p"))
        self.assertFalse([w for w in warnings if "hands its value on" in w], warnings)

    def test_another_test_is_never_written_again_by_one_tests_publish(self):
        self.model("p", reading("p", "#root span.mono"))
        self.model("q", reading("q", "#q .code"))
        self.publish()
        before = self.spec("q")
        record = self.record()
        record[pe.handed_on.HANDED_ON]["q"]["1"]["keyword"] = "Read Signing Code Mono"   # what q handed on before
        (self.app / pe.NAMES_RECORD).write_text(json.dumps(record), encoding="utf-8")
        written, warnings = self.publish(test="p")
        # NEW-279: q's file is q's build's to write: as it was, whatever its record says.
        self.assertEqual(self.spec("q"), before)
        self.assertNotIn("playwright-ts/tests/q.spec.ts", {w.relative_to(self.app).as_posix() for w in written})
        self.assertFalse([w for w in warnings if "(not built now)" in w], warnings)

    def test_a_name_made_from_letters_of_a_record_id_is_not_kept(self):
        self.model("p", reading("p", "#root a.mono", name="Read Account Cf Fb Fea"))
        self.publish(test="p")
        plan = {"steps": [{"step": 1, "element": {"key": "accountLink", "attributes": {
            "href": "/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea"}}}]}
        (self.generated / "p" / "step_plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.model("p", reading("p", "#root a.mono", name="Read Account Opened"))      # named from words now
        _, warnings = self.publish(test="p")
        self.assertIn('await step(page, "1", "Read Account Opened"', self.spec("p"))
        line = next(w for w in warnings if "hands its value on" in w)
        self.assertIn("no longer as 'Read Account Cf Fb Fea' (its name held letters of a record ID: Cf Fb Fea)", line)
        self.assertEqual(pe.handed_on.id_letters("Read Signing Code Mono", "Read Signing Code",
                                                 ["/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea"]), [],
                         "a word that is no ID's letters keeps the earlier name")

    def test_labels_are_read_by_each_script_maps_own_pattern(self):
        for target in ("playwright-ts", "playwright-js", "playwright-py"):
            step_call = action_map.load(target)["files"]["step_call"]
            line = pe.script_language.fill(step_call, {"step": '"23"', "keyword": '"Read Signing Code Mono"',
                                                       "core": "x()"})
            self.assertEqual(pe.handed_on.labels_in("  value = " + line, step_call), {"23": "Read Signing Code Mono"},
                             target)


    def test_a_commented_out_step_call_is_no_step_in_every_script_framework(self):
        """NEW-261: a step call inside a line or block comment is not read; a comment mark inside a string is no comment."""
        for target in ("playwright-ts", "playwright-js", "playwright-py"):
            amap = action_map.load(target)
            step_call, lex = amap["files"]["step_call"], amap["method"]["lex"]
            mark = lex["line_comment"]

            def call(step, keyword):
                return pe.script_language.fill(step_call, {"step": json.dumps(step), "keyword": json.dumps(keyword),
                                                           "core": "x()"})
            text = "\n".join([mark + " " + call("1", "Old Step"),
                              "  " + call("2", "Kept Step") + " " + mark + " " + call("3", "Trailing Old"),
                              "  url = " + json.dumps("a " + mark + " b") + "; " + call("4", "After String")])
            if lex.get("block_comment"):
                text += "\n" + lex["block_comment"][0] + "\n" + call("5", "Block Old") + "\n" + lex["block_comment"][1]
            self.assertEqual(pe.handed_on.labels_in(text, step_call, lex),
                             {"2": "Kept Step", "4": "After String"}, target)
            self.assertIn("1", pe.handed_on.labels_in(text, step_call), "without the map's comment syntax: raw text")


class PageClasses(unittest.TestCase):
    """BUG-09: two pages never collapse into one class; a word from the page tells them apart, never a number."""

    def test_a_page_named_after_the_app_keeps_that_word_when_another_page_has_its_class(self):
        import framework_publisher as fp
        both = fp.page_classes("Shop", ["Shop Home", "Home"])
        self.assertEqual(both, {"Home": "ShopHomePage", "Shop Home": "ShopShopHomePage"})
        self.assertEqual(fp.page_classes("Shop", ["Home", "Shop Home"]), both, "whatever the order")
        self.assertEqual(fp.page_classes("Shop", ["Shop Home"]), {"Shop Home": "ShopHomePage"}, "alone: as before")

    def test_a_page_ending_with_the_class_word_does_not_take_it_twice(self):
        # NEW-291: 'Login Page' + the class's word is 'ShopLoginPage', never 'ShopLoginPagePage'; it keeps its own
        # word 'Page' only when another page ('Login') has that class - a word, never a number.
        import framework_publisher as fp
        self.assertEqual(fp.page_classes("Shop", ["Login Page"]), {"Login Page": "ShopLoginPage"})
        self.assertEqual(fp.page_classes("Shop", ["Shop Login Page"]), {"Shop Login Page": "ShopLoginPage"})
        both = fp.page_classes("Shop", ["Login Page", "Login"])
        self.assertEqual(both, {"Login": "ShopLoginPage", "Login Page": "ShopLoginPagePage"})
        self.assertEqual(fp.page_classes("Shop", ["Login", "Login Page"]), both, "whatever the order")
        self.assertEqual(fp.page_classes("Shop", ["Homepage"]), {"Homepage": "ShopHomepagePage"},
                         "a word ending in the letters only is its own word")

    def test_pages_no_word_tells_apart_are_refused_not_numbered(self):
        import framework_publisher as fp
        from publish_paths import PageNameClash
        with self.assertRaises(PageNameClash):
            fp.page_classes("Shop", ["Order list", "order_list"])

    def test_published_pages_stay_two_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            for test, page in (("a", "Shop Home"), ("b", "Home")):
                model = clicking(test, f"#{test}")
                for item in model["locators"]:
                    item["pages"] = [page]
                model["keywords"][0]["page"] = model["steps"][0]["page"] = page
                (generated / test).mkdir(parents=True)
                (generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            pe.publish("shop", "Shop", generated, apps, "generated_test", ["robot", "playwright-ts"])
            resources = apps / "shop" / "Pages" / "Resources"
            self.assertIn("#b", (apps / "shop/Pages/locators/ShopHomePage.locators.json").read_text(encoding="utf-8"))
            self.assertIn("#a", (apps / "shop/Pages/locators/ShopShopHomePage.locators.json").read_text(encoding="utf-8"))
            self.assertTrue((resources / "ShopShopHomePage.resource").exists())
            self.assertTrue((apps / "shop/playwright-ts/pages/methods/ShopShopHomePage.ts").exists())


class OneSetOfChecks(unittest.TestCase):
    """ARC-13: every publishing route has the same protections - the script targets ("playwright": Playwright Python,
    the engine's playwright-py since RUL-05) write through the engine's write_files; no route writes or removes a
    file outside its folder."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        (self.generated / "t").mkdir(parents=True)
        model = clicking("t", "#save")
        model["data"] = {"APP_URL": "https://shop.example.com/", "PASSWORD": "pw"}
        (self.generated / "t" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def scripts(self, **kwargs):
        import framework_publisher as fp
        return fp.publish_framework("shop", "Shop", self.generated, self.apps, targets=["playwright"], **kwargs)

    def test_a_script_edited_by_hand_is_kept_unless_edits_are_discarded(self):
        self.scripts()
        test = self.apps / "shop" / "playwright" / "tests" / "test_t.py"      # the older name keeps its folder
        test.write_text(test.read_text(encoding="utf-8") + "\n# my own line\n", encoding="utf-8")
        _, warnings = self.scripts()
        self.assertIn("# my own line", test.read_text(encoding="utf-8"))
        self.assertTrue(any("your changes outside the methods" in w for w in warnings), warnings)
        self.scripts(discard_edits=True)
        self.assertNotIn("# my own line", test.read_text(encoding="utf-8"))

    def test_a_script_no_longer_published_and_edited_is_not_deleted(self):
        self.scripts()
        test = self.apps / "shop" / "playwright" / "tests" / "test_t.py"
        test.write_text("# mine now\n", encoding="utf-8")
        shutil.rmtree(self.generated / "t")
        (self.generated / "u").mkdir(parents=True)
        (self.generated / "u" / "generated_test.parts.json").write_text(json.dumps(clicking("u", "#save")),
                                                                         encoding="utf-8")
        self.scripts()
        self.assertEqual(test.read_text(encoding="utf-8"), "# mine now\n", "kept: edited by hand")

    def test_the_data_record_never_holds_a_secret_value(self):
        self.scripts()
        record = (self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8")
        self.assertNotIn('"pw"', record)

    def test_a_manifest_naming_a_file_outside_is_never_touched(self):
        outside = self.folder / "keep.txt"
        outside.write_text("mine\n", encoding="utf-8")
        root = self.apps / "shop"
        root.mkdir(parents=True)
        (root / pe.MANIFEST).write_text(json.dumps({"../../keep.txt": None}), encoding="utf-8")
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot"])
        self.assertEqual(outside.read_text(encoding="utf-8"), "mine\n")
        self.assertTrue(any("outside" in w for w in warnings), warnings)

    def test_a_file_outside_the_folder_is_not_written(self):
        root = self.apps / "shop"
        warnings = []
        written, _ = pe.write_files(root, {root / ".." / "elsewhere.txt": "x\n", root / "in.txt": "y\n"}, {}, warnings)
        self.assertFalse((self.apps / "elsewhere.txt").exists())
        self.assertEqual([p.name for p in written], ["in.txt"])
        self.assertTrue(any("outside" in w for w in warnings), warnings)


class DataColumns(unittest.TestCase):
    """A test's data file stays the testers': its columns stay from build to build; one is added only for new data."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        self.build(sign_in_model("a"))

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def build(self, model):
        (self.generated / "a").mkdir(parents=True, exist_ok=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def publish(self):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"])

    @property
    def data(self):
        return self.apps / "shop" / "Data" / "a.xlsx"

    def table(self):
        return pe.read_data_table(self.data)

    def set_cell(self, column, value):
        from openpyxl import load_workbook
        workbook = load_workbook(self.data)
        sheet = workbook["Data"]
        index = [c.value for c in sheet[1]].index(column) + 1
        sheet.cell(row=2, column=index, value=value)
        workbook.save(self.data)

    def test_a_data_field_named_otherwise_by_a_later_build_keeps_its_column(self):
        self.publish()
        self.build(renamed(sign_in_model("a"), "PASSWORD", "SECRET"))
        _, warnings = self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password"], "no column added")
        self.assertEqual(warnings, [])
        spec = (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8")
        self.assertIn('values["Password"]', spec)
        self.assertNotIn('values["Secret"]', spec)
        import framework_data
        self.set_cell("Password", "typed-here")      # NEW-320: the file holds no secret until a person types one
        self.assertEqual(framework_data.framework_values(self.apps, "shop", "a", ["SECRET"])[0],
                         {"SECRET": "typed-here"}, "a run reads the renamed field from its column")

    def test_a_value_changed_by_hand_is_still_found_in_its_column(self):
        self.publish()
        self.set_cell("Password", "changed by a tester")
        self.build(renamed(sign_in_model("a"), "PASSWORD", "SECRET"))
        self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password"])
        self.assertEqual(rows[0]["Password"], "changed by a tester", "never overwritten")
        self.assertIn('values["Password"]', (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8"))

    def test_only_a_new_data_field_adds_a_column_and_an_unused_one_written_here_goes(self):
        self.publish()
        model = sign_in_model("a")
        model["data"]["OTP"] = "123456"
        self.build(model)
        _, warnings = self.publish()
        self.assertEqual(self.table()[0][-1], "Otp")
        self.assertIn("Data/a.xlsx: kept; column(s) for the test's new data added: Otp", warnings)
        self.assertTrue(any(w.startswith("Data/a.xlsx: the workbook was rewritten") for w in warnings), warnings)  # BUG-115
        # NEW-320: the new secret column's value is left out and said; the password's column was there: not again
        self.assertTrue(any("the secret value of Otp is not written" in w and "QE_SECRET_OTP" in w
                            and "Password" not in w for w in warnings), warnings)
        self.assertEqual(len(warnings), 3, warnings)
        _, warnings = self.publish()
        self.assertEqual(warnings, [], "the same build again adds nothing")
        self.build(sign_in_model("a"))                 # the field is gone; its column was never changed
        _, warnings = self.publish()
        self.assertNotIn("Otp", self.table()[0])
        self.assertTrue(any("no longer reads removed" in w and "Otp" in w for w in warnings), warnings)

    def test_leftovers_of_earlier_builds_go_when_nothing_is_lost(self):
        # A file from before the record: an earlier build's name for the user (the same value) and a column
        # whose value a tester entered. (A password's column holds no value since NEW-320, so the user's is used.)
        self.publish()
        from openpyxl import load_workbook
        workbook = load_workbook(self.data)
        sheet = workbook["Data"]
        sheet.cell(row=1, column=5, value="User Name")
        sheet.cell(row=2, column=5, value="ann")
        sheet.cell(row=1, column=6, value="Note")
        sheet.cell(row=2, column=6, value="ask Ann first")
        workbook.save(self.data)
        (self.apps / "shop" / pe.DATA_RECORD).unlink()
        _, warnings = self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password", "Note"])
        self.assertEqual(rows[0]["Note"], "ask Ann first")
        self.assertTrue(any("removed" in w and "User Name" in w for w in warnings), warnings)
        self.assertTrue(any("kept, as someone entered their values: Note" in w for w in warnings), warnings)
        _, warnings = self.publish()
        self.assertEqual(warnings, [], "said once")

    def test_a_column_is_named_from_the_test_cases_words_whatever_the_plan_calls_the_value(self):
        """NEW-126: the model's columns (the test case's own words) name the data file's columns and what both
        frameworks read; a fresh rebuild whose plan names the value otherwise reads the same column; a model
        without columns keeps the variable's own."""
        shutil.rmtree(self.apps, ignore_errors=True)
        model = renamed(sign_in_model("a"), "USER", "SEARCH_TERM_STEP_7")
        model["columns"] = {"SEARCH_TERM_STEP_7": "Search", "PASSWORD": "Password"}
        self.build(model)
        self.publish()
        headers, _ = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "Search", "Password"])
        spec = (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8")
        self.assertIn('values["Search"]', spec)
        self.assertNotIn("Step 7", spec)
        record = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertEqual(record["Data/a.xlsx"]["columns"]["SEARCH_TERM_STEP_7"], "Search")
        # A later build from scratch (no data file kept) whose plan calls the value otherwise.
        shutil.rmtree(self.apps, ignore_errors=True)
        later = renamed(sign_in_model("a"), "USER", "SEARCH_VALUE")
        later["columns"] = {"SEARCH_VALUE": "Search", "PASSWORD": "Password"}
        self.build(later)
        self.publish()
        self.assertEqual(self.table()[0], ["Environment", "Identifier", "Search", "Password"], "the same column")
        self.assertIn('values["Search"]', (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8"))
        import framework_data
        self.assertEqual(framework_data.framework_values(self.apps, "shop", "a", ["SEARCH_VALUE"])[0],
                         {"SEARCH_VALUE": "ann"}, "a run reads the value from its column")

    def test_a_kept_data_file_keeps_its_own_column_when_the_test_cases_words_name_it_otherwise(self):
        """NEW-126 with the testers' kept data file: a column a scenario or a tester already uses ("User") stays,
        and a data set may name the field by its new column."""
        self.publish()                                          # the data file as an earlier build wrote it
        later = sign_in_model("a")
        later["columns"] = {"USER": "Search", "PASSWORD": "Password"}
        self.build(later)
        _, warnings = self.publish()
        self.assertEqual(self.table()[0], ["Environment", "Identifier", "User", "Password"], "no column renamed")
        self.assertIn('values["User"]', (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8"))
        rows, notes = pe.model_data_sets({"data_sets": [{"name": "Gold", "Search": "bob"}]}, later["data"],
                                         pe.test_columns(later, later["data"]))
        self.assertEqual((rows[0][1]["USER"], notes), ("bob", []))

    # ---- NEW-256: a data column is tied to the field it feeds (its step, by the step's words: handed_on.pairs)

    def values(self, *variables):
        import framework_data
        return framework_data.framework_values(self.apps, "shop", "a", list(variables))[0]

    def test_two_fields_whose_column_names_a_build_swapped_keep_their_own_columns(self):
        self.publish()
        swapped = sign_in_model("a")
        swapped["columns"] = {"USER": "Password", "PASSWORD": "User"}
        self.build(swapped)
        _, warnings = self.publish()
        self.assertEqual(self.table()[0], ["Environment", "Identifier", "User", "Password"])
        self.assertEqual(self.values("USER", "PASSWORD"), {"USER": "ann", "PASSWORD": ""},
                         "each field reads its own values, never the other's (a password's: none, NEW-320)")
        self.assertEqual(warnings, [], "nothing changed for the testers or a scenario")

    def test_a_column_name_a_build_gives_to_a_new_field_while_its_field_keeps_it(self):
        self.publish()
        self.set_cell("User", "carol")
        later = with_step(sign_in_model("a"), 3, "enter the nickname", "NICK", "nick-1")
        later["columns"] = {"USER": "Login", "PASSWORD": "Password", "NICK": "User"}
        self.build(later)
        _, warnings = self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password", "User Nick"])
        self.assertEqual((rows[0]["User"], rows[0]["User Nick"]), ("carol", "nick-1"),
                         "the testers' value stays with its field; the new field never takes it")
        self.assertEqual(self.values("USER", "NICK"), {"USER": "carol", "NICK": "nick-1"})
        self.assertIn("Data/a.xlsx: this build names step 3's field 'User', the column step 2's field reads: step 3's "
                      "field reads a column of its own, 'User Nick', never the values in 'User' (a scenario that "
                      "gives 'User' still gives it to step 2's field)", warnings)
        _, warnings = self.publish()
        self.assertEqual([w for w in warnings if "this build names" in w], [], "said once: the field keeps its column")

    def test_a_column_name_a_build_gives_to_a_new_field_after_its_field_is_gone(self):
        self.build(with_step(sign_in_model("a"), 3, "enter the nickname", "NICK", "nick-1"))
        self.publish()
        self.set_cell("Nick", "dave")
        later = with_step(sign_in_model("a"), 4, "enter the alias", "ALIAS", "alias-1")
        later["columns"] = {"USER": "User", "PASSWORD": "Password", "ALIAS": "Nick"}
        self.build(later)
        _, warnings = self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password", "Nick", "Nick Alias"],
                         "the gone field's column stays (a person entered its value), no longer read")
        self.assertEqual((rows[0]["Nick"], rows[0]["Nick Alias"]), ("dave", "alias-1"))
        self.assertEqual(self.values("ALIAS"), {"ALIAS": "alias-1"}, "never the other field's sheet value")
        spec = (self.apps / "shop/playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8")
        self.assertIn('values["Nick Alias"]', spec)
        self.assertNotIn('values["Nick"]', spec, "the scenario check before a run finds 'Nick' unread")
        self.assertTrue(any(w.startswith("Data/a.xlsx: this build names step 4's field 'Nick', the column of a field "
                                         "the test no longer has (step 3 when the file was written)")
                            and "is stopped by the check before its run" in w for w in warnings), warnings)

    def test_a_field_whose_column_a_build_renamed_keeps_the_testers_values(self):
        self.publish()
        self.set_cell("User", "carol")
        later = renamed(sign_in_model("a"), "USER", "LOGIN", value="bob")
        later["columns"] = {"LOGIN": "Login Name", "PASSWORD": "Password"}
        self.build(later)
        _, warnings = self.publish()
        headers, rows = self.table()
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Password"], "no column added")
        self.assertEqual(self.values("LOGIN"), {"LOGIN": "carol"}, "the same field: its column and the testers' value")
        self.assertEqual(warnings, [])

    def test_test_columns_fall_back_and_never_share_a_column(self):
        self.assertEqual(pe.test_columns({}, {"APP_URL": "u", "CUSTOMER_ID": "1"}), {"CUSTOMER_ID": "Customer Id"})
        self.assertEqual(pe.test_columns({"columns": {"A": "Search", "B": "Search", "C": "Identifier"}},
                                         {"A": "1", "B": "2", "C": "3"}), {"A": "Search", "B": "B", "C": "C"})

    def test_a_new_file_is_recorded_with_its_columns(self):
        self.publish()
        record = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertEqual(record["Data/a.xlsx"]["columns"], {"USER": "User", "PASSWORD": "Password"})
        # The record never holds a password (SEC-16), nor its digest: NEW-320 leaves the value out of the file.
        self.assertEqual(record["Data/a.xlsx"]["written"], {"User": "ann", "Password": ""})


if __name__ == "__main__":
    unittest.main()
