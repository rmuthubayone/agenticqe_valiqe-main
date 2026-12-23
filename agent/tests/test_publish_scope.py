"""
NEW-279: one test's build or publish writes that test's own files only - its script, its data file, and in the page
and locator files the tests share only the methods, flows and locators it calls. Every other test's script and every
other method stays byte for byte as it is, also when the other test's last published model is older than its files.
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import learning_store  # noqa: E402
import method_merge  # noqa: E402
import publish_engine as pe  # noqa: E402
import test_model as m  # noqa: E402
from agent.tests.test_publish_engine import sign_in_model, with_step  # noqa: E402

TARGETS = ["robot", "playwright-ts", "playwright-js", "playwright-py"]
SUITE = "generated_test"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Published(unittest.TestCase):
    """Tests a and b published together (a full publish) into every framework; then one test's publish."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # A hand edit a publish learns from goes to this test's own store, never the repository's.
        patcher = mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.tmp / "learning")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"
        self.model("a", sign_in_model("a"))
        self.model("b", sign_in_model("b", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def model(self, test, model):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / f"{SUITE}.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def publish(self, test="a", **kwargs):
        return pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test=test, **kwargs)

    def files_of(self, test):
        names = pe.load_names_record(self.app).get(pe.handed_on.FILES) or {}
        found = [self.app / r for r, t in names.items() if t == test]
        return sorted(found + [p for p in (self.app / "Data").glob(f"{test}.*")])

    def pages(self):
        return {p.relative_to(self.app).as_posix(): p for p in self.app.rglob("*")
                if p.is_file() and "ShopLoginPage" in p.name and not p.name.endswith(".json")}

    def method_text(self, path, name):
        spec = method_merge.spec_for(Path(path).name)
        return method_merge.parse(Path(path).read_text(encoding="utf-8"), spec)["methods"].get(name)

    def b_only(self, path):
        """The name of the method only b calls, as its page file names it."""
        return "Tick Remember" if path.suffix in (".resource", ".robot") else \
            "tick_remember" if path.suffix == ".py" else "tickRemember"


class OneTestsPublish(Published):

    def test_a_rebuild_leaves_every_other_tests_files_and_methods_byte_identical(self):
        b_files = self.files_of("b")
        # its scripts, its data file and (NEW-320) the git-ignored file of its password beside it
        self.assertEqual(len(b_files), len(TARGETS) + 2, b_files)
        before = {p: sha(p) for p in b_files}
        pages = self.pages()
        b_methods = {r: self.method_text(p, self.b_only(p)) for r, p in pages.items()}
        self.assertTrue(all(b_methods.values()), b_methods)
        locators = self.app / "Pages" / "locators" / "ShopLoginPage.locators.json"
        remember = json.loads(locators.read_text(encoding="utf-8"))["remember"]

        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        written, warnings = self.publish("a")

        self.assertEqual({p: sha(p) for p in b_files}, before, "b's scripts and data: byte for byte as they were")
        for relative, path in pages.items():
            self.assertEqual(self.method_text(path, self.b_only(path)), b_methods[relative], relative)
        entries = json.loads(locators.read_text(encoding="utf-8"))
        self.assertEqual(entries["remember"], remember, "b's locator stays")
        self.assertEqual(entries["code"]["primary"], "#code", "a's new locator is written")
        ts = (self.app / "playwright-ts/pages/methods/ShopLoginPage.ts").read_text(encoding="utf-8")
        self.assertIn("async enterCode(value: any) {", ts)
        self.assertIn("enterCode(", (self.app / "playwright-ts/tests/a.spec.ts").read_text(encoding="utf-8"))
        names = {p.relative_to(self.app).as_posix() for p in written}
        self.assertFalse([n for n in names if "/b." in n or n.endswith("_b.py") or n.startswith("Data/b")], names)

    def test_another_tests_stale_model_never_overwrites_its_newer_files(self):
        # Round 90: b's last published model is older than its files (published from elsewhere since).
        stale = sign_in_model("b", remember=True)
        stale["locators"][-1]["selector"] = "#remember-old"
        stale["steps"][1]["ops"] = [m.comment("Step 2: an older wording")]
        (self.generated / "b" / pe.PUBLISHED_MODEL.format(suite=SUITE)).write_text(json.dumps(stale), encoding="utf-8")
        b_files = self.files_of("b")
        before = {p: sha(p) for p in b_files}
        pages = self.pages()
        b_methods = {r: self.method_text(p, self.b_only(p)) for r, p in pages.items()}
        locators = self.app / "Pages" / "locators" / "ShopLoginPage.locators.json"
        remember = json.loads(locators.read_text(encoding="utf-8"))["remember"]

        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        _, warnings = self.publish("a")

        self.assertEqual({p: sha(p) for p in b_files}, before)
        for relative, path in pages.items():
            self.assertEqual(self.method_text(path, self.b_only(path)), b_methods[relative], relative)
        self.assertEqual(json.loads(locators.read_text(encoding="utf-8"))["remember"], remember)
        self.assertFalse([w for w in warnings if "(not built now)" in w], warnings)

    def test_another_tests_method_edited_by_hand_stays_and_stays_theirs(self):
        page = self.app / "playwright-ts/pages/methods/ShopLoginPage.ts"
        text = page.read_text(encoding="utf-8")
        edited = text.replace('await this.checkAsUser(this.locate("remember"));',
                              'await this.checkAsUser(this.locate("remember")); // mine')
        self.assertNotEqual(edited, text)
        page.write_text(edited, encoding="utf-8")

        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        _, warnings = self.publish("a")
        self.assertIn("// mine", page.read_text(encoding="utf-8"))
        self.assertFalse([w for w in warnings if "tickRemember" in w], "not this test's method: nothing to say")
        # Still the person's for the next publish of every test: kept, and said.
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertIn("// mine", page.read_text(encoding="utf-8"))
        self.assertTrue([w for w in warnings if w.startswith(method_merge.MARKS["kept"]) and "tickRemember" in w],
                        warnings)

    def test_a_page_the_test_does_not_use_is_not_written(self):
        other = sign_in_model("b", remember=True)
        for keyword in other["keywords"]:
            keyword["page"] = "Account"
        for loc in other["locators"]:
            loc["pages"] = ["Account"]
        for step in other["steps"]:
            step["page"] = "Account"
        self.model("b", other)
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        account = sorted(p for p in self.app.rglob("*ShopAccountPage*") if p.is_file())
        self.assertTrue(account)
        other["locators"][0]["selector"] = "#user-old"         # b's last published model is older than its files
        (self.generated / "b" / pe.PUBLISHED_MODEL.format(suite=SUITE)).write_text(json.dumps(other), encoding="utf-8")
        before = {p: sha(p) for p in account}
        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        written, _ = self.publish("a")
        self.assertEqual({p: sha(p) for p in account}, before)
        self.assertFalse([p for p in written if "ShopAccountPage" in p.name])


    def test_a_page_only_another_tests_older_model_has_is_never_named_by_the_shared_files(self):
        stale = sign_in_model("b", remember=True)
        stale["keywords"][-2]["page"] = "Ghost"                  # Tick Remember, on a page no file holds
        stale["locators"][-1]["pages"] = ["Ghost"]
        (self.generated / "b" / pe.PUBLISHED_MODEL.format(suite=SUITE)).write_text(json.dumps(stale), encoding="utf-8")
        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        self.publish("a")
        self.assertFalse(list(self.app.rglob("*ShopGhostPage*")))
        for shared in ("playwright-ts/support/fixtures.ts", "Shop.resource"):
            self.assertNotIn("ShopGhostPage", (self.app / shared).read_text(encoding="utf-8"), shared)
            self.assertIn("ShopLoginPage", (self.app / shared).read_text(encoding="utf-8"), shared)


    def test_a_page_of_another_tests_newer_files_stays_named_by_the_shared_files(self):
        newer = sign_in_model("b", remember=True)
        newer["keywords"][-2]["page"] = "Account"                # b's files have Tick Remember on page Account
        newer["locators"][-1]["pages"] = ["Account"]
        self.model("b", newer)
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertTrue((self.app / "playwright-ts/pages/methods/ShopAccountPage.ts").exists())
        # b's last published model is older than its files: no page Account.
        (self.generated / "b" / pe.PUBLISHED_MODEL.format(suite=SUITE)).write_text(
            json.dumps(sign_in_model("b", remember=True)), encoding="utf-8")
        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        self.publish("a")
        for shared in ("playwright-ts/support/fixtures.ts", "Shop.resource"):
            self.assertIn("ShopAccountPage", (self.app / shared).read_text(encoding="utf-8"), shared)


class SharedMethodChanges(Published):
    """Rules 2-5: an extra input is optional with a default; a change every caller must take updates their call
    lines, listed; a caller that cannot be updated safely is left alone and listed; different behaviour for one test
    is a new method with a word name."""

    def a_files(self):
        return {p: p.read_text(encoding="utf-8") for p in self.files_of("a")
                if p.suffix != ".xlsx" and not p.name.endswith(pe.SECRET_DATA_SUFFIX)}     # its scripts

    def test_an_extra_input_is_optional_and_leaves_the_other_callers_as_they_are(self):
        before = self.a_files()
        self.model("b", sign_in_model("b", remember=True, extra=("Enter Code",)))
        _, warnings = self.publish("b")
        self.assertEqual(self.a_files(), before, "a's call of the flow stays valid: not written again")
        ts = (self.app / "playwright-ts/pages/methods/ShopLoginPage.ts").read_text(encoding="utf-8")
        self.assertIn("async signIn(user: any, password: any, withTickRemember: any = false, v0: any = \"\", "
                      "withEnterCode: any = false) {", ts, "the published order first, the added ones after it")
        robot = (self.app / "Pages/Resources/ShopLoginPage.resource").read_text(encoding="utf-8")
        self.assertIn("[Arguments]    ${user}    ${password}    ${with_tick_remember}=${False}    ${v0}=${EMPTY}    "
                      "${with_enter_code}=${False}", robot)
        py = (self.app / "playwright-py/pages/shop_login_page.py").read_text(encoding="utf-8")
        self.assertIn("def sign_in(self, user, password, with_tick_remember=False, v0=\"\", with_enter_code=False):",
                      py)
        self.assertFalse([w for w in warnings if w.startswith(tuple(pe.CALLERS.values()))], warnings)

    def broken_for_a(self):
        """b's rebuild drops a step of the shared flow: a's call must now switch that step on."""
        model = sign_in_model("b", remember=True)
        model["keywords"][-1]["ops"] = [op for op in model["keywords"][-1]["ops"]
                                        if op["args"][0]["text"] != "Enter Password"]
        model["keywords"][-1]["params"] = ["user"]
        model["steps"][1]["args"] = ["USER"]
        return model

    def test_a_change_every_caller_must_take_updates_their_call_lines_and_lists_them(self):
        before = self.a_files()
        self.model("b", self.broken_for_a())
        _, warnings = self.publish("b")
        after = self.a_files()
        for path, text in before.items():
            changed = [(o, n) for o, n in zip(text.split("\n"), after[path].split("\n")) if o != n]
            self.assertEqual(len(changed), 1, (path, changed))
            self.assertEqual(len(text.split("\n")), len(after[path].split("\n")))
        spec = after[self.app / "playwright-ts/tests/a.spec.ts"]
        self.assertIn("shopLoginPage.signIn(user, password, false, true)", spec)
        updated = [w for w in warnings if w.startswith(pe.CALLERS["updated"])]
        self.assertEqual(len(updated), len(TARGETS), warnings)
        self.assertTrue(all(w.startswith(f"{pe.CALLERS['updated']}a: ") for w in updated), updated)

    def test_a_caller_edited_by_hand_is_never_overwritten(self):
        path = self.app / "playwright-ts/tests/a.spec.ts"
        mine = path.read_text(encoding="utf-8").replace("  const values = ", "  // my note\n  const values = ", 1)
        path.write_text(mine, encoding="utf-8")
        page = self.app / "playwright-ts/pages/methods/ShopLoginPage.ts"
        sign_in = self.method_text(page, "signIn")
        self.model("b", self.broken_for_a())
        _, warnings = self.publish("b")
        self.assertEqual(path.read_text(encoding="utf-8"), mine)
        # The flow a's edited file calls keeps its arguments; b has a flow of its own (BUG-109), so a needs nothing.
        self.assertEqual(self.method_text(page, "signIn"), sign_in)
        self.assertTrue([w for w in warnings if "'b' has a flow of its own" in w], warnings)
        self.assertFalse([w for w in warnings if w.startswith("a: kept as edited by hand")],
                         "the flow a calls is not written by b's publish: nothing to update")

    def test_a_caller_whose_model_this_publish_does_not_read_is_left_alone_and_listed(self):
        self.model("c", sign_in_model("c"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        shutil.rmtree(self.generated / "c")                 # c was built from another folder of builds
        c_files = {p: sha(p) for p in self.files_of("c")}
        self.model("b", self.broken_for_a())
        _, warnings = self.publish("b")
        self.assertEqual({p: sha(p) for p in c_files}, c_files)
        self.assertIn(f"{pe.CALLERS['look']}ShopLoginPage.signIn and may need an update: c (built from a model "
                      f"this publish did not read)", warnings)
        self.assertTrue([w for w in warnings if w.startswith(f"{pe.CALLERS['updated']}a: ")], warnings)

    def test_different_behaviour_for_one_test_is_a_new_method_with_a_word_name(self):
        ts = self.app / "playwright-ts/pages/methods/ShopLoginPage.ts"
        enter_user = self.method_text(ts, "enterUser")
        model = sign_in_model("b", remember=True)
        model["locators"][0]["selector"] = "#login-name"        # b enters its user elsewhere
        self.model("b", model)
        self.publish("b")
        self.assertEqual(self.method_text(ts, "enterUser"), enter_user, "the shared method stays")
        names = method_merge.parse(ts.read_text(encoding="utf-8"), method_merge.spec_for("x.ts"))["order"]
        new = [n for n in names if n.startswith("enterUser") and n != "enterUser"]
        self.assertEqual(len(new), 1, names)
        self.assertFalse(any(c.isdigit() for c in new[0]), new)


class CounterNames(unittest.TestCase):
    """NEW-291: a published locator name holding a counter gives way to the element's word name in one test's
    publish too, when the other tests' older models carry the counter themselves: the methods that use it are
    written with the new name, and the rename is recorded, never undone. A name without a counter is never renamed."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        patcher = mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.tmp / "learning")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"
        self.model("a", self.counted(sign_in_model("a", remember=True)))     # first in the tests' order
        self.model("b", sign_in_model("b"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)

    def model(self, test, model):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / f"{SUITE}.parts.json").write_text(json.dumps(model), encoding="utf-8")

    @staticmethod
    def counted(model):
        """The model as an older build named it: REMEMBER_5 (a counter) for the element #remember."""
        return json.loads(json.dumps(model).replace('"REMEMBER"', '"REMEMBER_5"'))

    def rebuilt_b(self):
        """b, built today, clicks the same element: named by its words."""
        from agent.tests.test_publish_engine import locator, method
        model = sign_in_model("b")
        model["locators"].append(locator("REMEMBER", "#remember", kind="checkbox"))
        model["keywords"].insert(-1, method("Click Remember", [], m.op("click_as_user", m.loc("REMEMBER"))))
        model["steps"].append({"step": 3, "keyword": "Click Remember", "page": "Login", "args": [],
                               "ops": [m.comment("Step 3: click remember")]})
        return model

    def locators(self):
        return json.loads((self.app / "Pages/locators/ShopLoginPage.locators.json").read_text(encoding="utf-8"))

    def test_a_counter_gives_way_to_the_word_name_and_the_files_using_it_are_written(self):
        self.assertIn("remember5", self.locators())
        a_scripts = {p: sha(p) for p in self.app.rglob("*") if p.is_file() and p.stem in ("a", "test_a", "a.spec")}
        self.assertTrue(a_scripts)
        self.model("b", self.rebuilt_b())
        (self.generated / "a" / pe.PUBLISHED_MODEL.format(suite=SUITE)).write_text(
            json.dumps(self.counted(sign_in_model("a", remember=True))), encoding="utf-8")
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")

        entries = self.locators()
        self.assertIn("remember", entries)
        self.assertNotIn("remember5", entries, "the counter's entry is withdrawn")
        for page in ("playwright-ts/pages/methods/ShopLoginPage.ts", "playwright-js/pages/methods/ShopLoginPage.js",
                     "playwright-py/pages/shop_login_page.py", "Pages/Resources/ShopLoginPage.resource"):
            text = (self.app / page).read_text(encoding="utf-8")
            self.assertNotIn("remember5", text.lower().replace("_", ""), page)
        ts = (self.app / "playwright-ts/pages/methods/ShopLoginPage.ts").read_text(encoding="utf-8")
        self.assertIn('this.checkAsUser(this.locate("remember"))', ts, "a's method is written with the new name")
        self.assertEqual({p: sha(p) for p in a_scripts}, a_scripts, "a's scripts call the same methods: untouched")
        self.assertTrue([w for w in warnings if w.startswith("Locator renamed: ShopLoginPage: remember5 -> remember")],
                        warnings)
        self.assertEqual(len([w for w in warnings if "remember5" in w.lower()]), 1, "named once, as a rename (NEW-301)")
        self.assertEqual(pe.load_names_record(self.app)["Login"]["renamed"], {"REMEMBER_5": "REMEMBER"})

        # Never undone: a alone again, from its older model with the counter, then every test.
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="a")
        self.assertNotIn("remember5", self.locators())
        self.model("b", sign_in_model("b"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertNotIn("remember5", self.locators())
        self.assertIn("REMEMBER", pe.load_names_record(self.app)["Login"]["locators"].values())

    def test_a_method_edited_by_hand_keeps_the_old_entry_and_is_listed(self):
        page = self.app / "playwright-ts/pages/methods/ShopLoginPage.ts"
        text = page.read_text(encoding="utf-8")
        edited = text.replace('await this.checkAsUser(this.locate("remember5"));',
                              'await this.checkAsUser(this.locate("remember5")); // mine')
        self.assertNotEqual(edited, text)
        page.write_text(edited, encoding="utf-8")
        self.model("b", self.rebuilt_b())
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")
        self.assertIn("// mine", page.read_text(encoding="utf-8"))
        entries = self.locators()
        self.assertEqual(entries["remember5"]["primary"], "#remember", "still there for the method edited by hand")
        self.assertIn("remember", entries)
        self.assertTrue([w for w in warnings if "edited by hand and use locator remember5" in w
                         and "playwright-ts/pages/methods/ShopLoginPage.ts: tickRemember" in w], warnings)

    def test_a_name_without_a_counter_is_never_renamed(self):
        self.model("a", sign_in_model("a", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)      # a now: REMEMBER
        model = self.rebuilt_b()
        model["locators"][-1]["name"] = "REMEMBER_BOX"               # another word name, no counter
        model["keywords"][-2]["ops"][0]["args"][0] = m.loc("REMEMBER_BOX")
        self.model("b", model)
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")
        self.assertIn("remember", self.locators())
        self.assertNotIn("rememberBox", self.locators())
        self.assertFalse([w for w in warnings if w.startswith("Locator renamed")], warnings)

    def test_word_names_prefer_the_name_without_the_counter_whatever_the_order(self):
        from agent.tests.test_publish_engine import locator
        old = {"locators": [locator("LINK_5", "#go")]}
        new = {"locators": [locator("LINK", "#go")]}
        same = {"locators": [locator("LINK_5", "#go")]}
        for models in ([("a", old), ("b", new)], [("a", new), ("b", old)]):
            self.assertEqual(pe.word_names(models), {"login": {"#go": "LINK"}})
            self.assertEqual(list(pe.build_library(models).pages["Login"].locators), ["LINK"])
        self.assertEqual(pe.word_names([("a", old), ("b", same)]), {})      # all hold it: decided as before
        heading = {"locators": [locator("H1_TITLE", "#t")]}
        self.assertEqual(pe.word_names([("a", heading)], {"Login": {"locators": {"#t": "H1_TITLE"}}}), {})


class MethodCounterNames(unittest.TestCase):
    """NEW-295: a method name published with a counter gives way to the body's word name, whichever test names it
    first, by word_names' rule (word_of); the rename is written through the callers (a flow, another test's call
    line), recorded and never undone. A caller edited by hand is left and listed. A name without a counter stays."""

    PAGES = ("playwright-ts/pages/methods/ShopLoginPage.ts", "playwright-js/pages/methods/ShopLoginPage.js",
             "playwright-py/pages/shop_login_page.py", "Pages/Resources/ShopLoginPage.resource")
    OLD = {".ts": "tickRemember2(", ".js": "tickRemember2(", ".py": "tick_remember_2(",
           ".resource": "Tick Remember 2\n"}
    NEW = {".ts": "tickRemember(", ".js": "tickRemember(", ".py": "tick_remember(", ".resource": "Tick Remember\n"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        patcher = mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.tmp / "learning")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"
        self.model("a", self.counted())                     # first in the tests' order, the counter
        self.model("b", sign_in_model("b"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)

    def model(self, test, model):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / f"{SUITE}.parts.json").write_text(json.dumps(model), encoding="utf-8")

    @staticmethod
    def counted(test="a"):
        """a, as an older build named it: 'Tick Remember 2', called by its flow and by a step of its own."""
        model = json.loads(json.dumps(sign_in_model(test, remember=True)).replace('"Tick Remember"',
                                                                                  '"Tick Remember 2"'))
        model["steps"].append({"step": 3, "keyword": "Tick Remember 2", "page": "Login", "args": [],
                               "ops": [m.comment("Step 3: tick remember")]})
        return model

    def a_script(self):
        return self.app / "playwright-ts/tests/a.spec.ts"

    def test_the_word_name_wins_whatever_test_comes_first(self):
        word = sign_in_model("b", remember=True)
        for models in ([("a", self.counted()), ("b", word)], [("a", word), ("b", self.counted())]):
            methods = pe.build_library(models).pages["Login"].methods
            self.assertIn("Tick Remember", methods)
            self.assertFalse([n for n in methods if any(c.isdigit() for c in n)], list(methods))

    def test_one_tests_publish_renames_it_through_every_caller_and_never_undoes_it(self):
        for page in self.PAGES:
            self.assertIn(self.OLD[Path(page).suffix], (self.app / page).read_text(encoding="utf-8"), page)
        self.assertIn("shopLoginPage.tickRemember2()", self.a_script().read_text(encoding="utf-8"))
        self.model("b", sign_in_model("b", remember=True))              # b, built today: the word name
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")

        for page in self.PAGES:
            text = (self.app / page).read_text(encoding="utf-8")
            self.assertNotIn(self.OLD[Path(page).suffix], text, page)
            self.assertIn(self.NEW[Path(page).suffix], text, page)
        a_ts = self.a_script().read_text(encoding="utf-8")
        self.assertIn("shopLoginPage.tickRemember()", a_ts, "a's call line is written with the new name")
        self.assertNotIn("tickRemember2", a_ts)
        self.assertEqual(len([w for w in warnings if w.startswith(f"{pe.CALLERS['updated']}a: ")]), len(TARGETS),
                         warnings)
        self.assertIn("Method name changed: ShopLoginPage: Tick Remember 2 -> Tick Remember (a counter an older "
                      "build gave; the flows and tests that call it are written with the new name)", warnings)
        self.assertFalse([w for w in warnings if "only an earlier build" in w], "a rename is said once, as a rename "
                         "(NEW-301)")
        self.assertEqual(pe.load_names_record(self.app)["Login"][pe.RENAMED_METHODS],
                         {"Tick Remember 2": "Tick Remember"})

        # Never undone: a alone again from its model with the counter, then every test.
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="a")
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        for page in self.PAGES:
            self.assertNotIn(self.OLD[Path(page).suffix], (self.app / page).read_text(encoding="utf-8"), page)
        self.assertIn("shopLoginPage.tickRemember()", self.a_script().read_text(encoding="utf-8"))

    def test_a_full_publish_renames_it_too(self):
        self.model("b", sign_in_model("b", remember=True))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertIn("shopLoginPage.tickRemember()", self.a_script().read_text(encoding="utf-8"))
        self.assertTrue([w for w in warnings if w.startswith("Method name changed: ShopLoginPage: Tick Remember 2")],
                        warnings)
        self.assertEqual(pe.load_names_record(self.app)["Login"][pe.RENAMED_METHODS],
                         {"Tick Remember 2": "Tick Remember"})

    def test_a_caller_edited_by_hand_is_left_and_listed(self):
        for test in ("b", None):                            # one test's publish, then every test's
            with self.subTest(publish=test or "every test"):
                self.setUp()
                mine = self.a_script().read_text(encoding="utf-8").replace("  const values = ",
                                                                           "  // my note\n  const values = ", 1)
                self.a_script().write_text(mine, encoding="utf-8")
                self.model("b", sign_in_model("b", remember=True))
                _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test=test)
                self.assertIn("shopLoginPage.tickRemember2()", self.a_script().read_text(encoding="utf-8"))
                self.assertIn("// my note", self.a_script().read_text(encoding="utf-8"))
                self.assertIn(f"{pe.CALLERS['look']}ShopLoginPage.tickRemember2 (now tickRemember) and may need an "
                              f"update: a (its file was edited by hand)", warnings)

    def test_a_name_without_a_counter_is_never_renamed(self):
        self.model("a", sign_in_model("a", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)           # a now: Tick Remember
        renamed = pe.load_names_record(self.app)["Login"][pe.RENAMED_METHODS]
        model = json.loads(json.dumps(sign_in_model("b", remember=True)).replace('"Tick Remember"',
                                                                                 '"Tick Remember Box"'))
        self.model("b", model)                              # another word name for the same body, no counter
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")
        ts = (self.app / self.PAGES[0]).read_text(encoding="utf-8")
        self.assertIn("tickRemember(", ts)
        self.assertNotIn("tickRememberBox", ts)
        self.assertFalse([w for w in warnings if w.startswith("Method name changed")], warnings)
        self.assertEqual(pe.load_names_record(self.app)["Login"][pe.RENAMED_METHODS], renamed)


class FlowCounterNames(MethodCounterNames):
    """NEW-302: a flow's name holding a counter gives way to the word name the tests give the same calls (word_of),
    whichever test comes first, by the methods' one rename path; a switch a renamed method names keeps its place."""

    OLD = {".ts": "signIn2(", ".js": "signIn2(", ".py": "sign_in_2(", ".resource": "Sign In 2\n"}
    NEW = {".ts": "signIn(", ".js": "signIn(", ".py": "sign_in(", ".resource": "Sign In\n"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        patcher = mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.tmp / "learning")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"
        self.model("a", self.counted())                     # a's flow as an older build named it
        self.model("b", sign_in_model("b", remember=True))  # b's flow, other calls
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)

    @staticmethod
    def counted(test="a"):
        return json.loads(json.dumps(sign_in_model(test)).replace('"Sign In"', '"Sign In 2"'))

    def test_the_word_name_wins_whatever_test_comes_first(self):
        for models in ([("a", self.counted()), ("b", sign_in_model("b"))],
                       [("a", sign_in_model("a")), ("b", self.counted("b"))]):
            self.assertEqual(list(pe.build_library(models).pages["Login"].flows), ["Sign In"])

    def test_one_tests_publish_renames_it_through_every_caller_and_never_undoes_it(self):
        for page in self.PAGES:
            self.assertIn(self.OLD[Path(page).suffix], (self.app / page).read_text(encoding="utf-8"), page)
        self.model("b", sign_in_model("b"))                 # b, built today: a's calls, the word name
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="b")
        for page in self.PAGES:
            text = (self.app / page).read_text(encoding="utf-8")
            self.assertNotIn(self.OLD[Path(page).suffix], text, page)
            self.assertIn(self.NEW[Path(page).suffix], text, page)
        a_ts = self.a_script().read_text(encoding="utf-8")
        self.assertIn("shopLoginPage.signIn(", a_ts, "a's call line is written with the new name")
        self.assertNotIn("signIn2", a_ts)
        self.assertIn("Flow name changed: ShopLoginPage: Sign In 2 -> Sign In (a counter an older build gave; the "
                      "tests that call it are written with the new name)", warnings)
        self.assertFalse([w for w in warnings if "only an earlier build" in w and ("signIn2" in w or "sign_in_2" in w
                                                                                    or "Sign In 2" in w)], warnings)
        self.assertEqual(len([w for w in warnings if w.startswith(f"{pe.CALLERS['updated']}a: ")]), len(TARGETS))
        self.assertEqual(pe.load_names_record(self.app)["Login"][pe.RENAMED_METHODS], {"Sign In 2": "Sign In"})
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="a")
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        for page in self.PAGES:
            self.assertNotIn(self.OLD[Path(page).suffix], (self.app / page).read_text(encoding="utf-8"), page)

    def test_a_full_publish_renames_it_too(self):
        self.model("b", sign_in_model("b"))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertIn("shopLoginPage.signIn(", self.a_script().read_text(encoding="utf-8"))
        self.assertTrue([w for w in warnings if w.startswith("Flow name changed: ShopLoginPage: Sign In 2")], warnings)

    def test_a_caller_edited_by_hand_is_left_and_listed(self):
        for test in ("b", None):                            # one test's publish, then every test's
            with self.subTest(publish=test or "every test"):
                self.setUp()
                self.model("b", sign_in_model("b"))
                mine = self.a_script().read_text(encoding="utf-8").replace("  const values = ",
                                                                           "  // my note\n  const values = ", 1)
                self.a_script().write_text(mine, encoding="utf-8")
                _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test=test)
                self.assertIn("shopLoginPage.signIn2(", self.a_script().read_text(encoding="utf-8"))
                self.assertIn(f"{pe.CALLERS['look']}ShopLoginPage.signIn2 (now signIn) and may need an update: a "
                              f"(its file was edited by hand)", warnings)
                self.assertFalse([w for w in warnings if "calls flow 'Sign In" in w], "said by the rename's lines")

    def test_a_name_without_a_counter_is_never_renamed(self):
        model = json.loads(json.dumps(sign_in_model("b")).replace('"Sign In"', '"Sign In Now"'))   # no counter
        library = pe.build_library([("a", sign_in_model("a")), ("b", model)])
        self.assertEqual(sorted(library.pages["Login"].flows), ["Sign In", "Sign In Now"])
        self.assertEqual(library.pages["Login"].renamed_methods, {})

    def test_a_switch_a_renamed_method_names_keeps_its_place(self):
        models = [("a", MethodCounterNames.counted("a")), ("c", sign_in_model("c", extra=("Enter Code",))),
                  ("d", sign_in_model("d"))]
        record = pe.build_library(models).names_record()
        self.assertEqual(record["Login"]["flows"]["Sign In"]["signature"][-2:], ["with_tick_remember_2",
                                                                                 "with_enter_code"])
        later = pe.build_library(models + [("b", sign_in_model("b", remember=True))], record)
        self.assertEqual(later.pages["Login"].flows["Sign In"]["order"][-2:], ["with_tick_remember", "with_enter_code"],
                         "a call written before passes the switches in the same places")


class ClashWordNames(unittest.TestCase):
    """NEW-300: a published name a clash made gives way to the step's own name once no published body holds that
    (NEW-126) by NEW-295's one path: recorded, its callers written with the new name, said once as a rename."""

    def test_the_rename_is_recorded_and_written_through_the_callers(self):
        from agent.tests.test_publish_engine import reading
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            app = apps / "shop"

            def model(test, value):
                (generated / test).mkdir(parents=True, exist_ok=True)
                (generated / test / f"{SUITE}.parts.json").write_text(json.dumps(value), encoding="utf-8")

            model("p", reading("p"))                            # published failing: it holds the step's name
            model("q", reading("q", "#root span.mono"))         # so q's body took a clash word
            pe.publish("shop", "Shop", generated, apps, SUITE, ["playwright-ts"])
            clashed = pe.load_names_record(app)["Form"]["methods"][
                pe.body_key([], [m.op("get_text", m.loc("CODE"), assign="value"), m.op("return", m.var("value"))])]
            self.assertNotEqual(clashed, "Read Signing Code")
            q_spec = app / "playwright-ts/tests/q.spec.ts"
            old_call = next(line for line in q_spec.read_text(encoding="utf-8").splitlines() if "shopFormPage." in line)
            model("p", reading("p", "#root span.mono"))         # p's element found: the same body as q's
            _, warnings = pe.publish("shop", "Shop", generated, apps, SUITE, ["playwright-ts"], test="p")
            self.assertEqual(pe.load_names_record(app)["Form"][pe.RENAMED_METHODS], {clashed: "Read Signing Code"})
            self.assertIn(f"Method name changed: ShopFormPage: {clashed} -> Read Signing Code (a clash word no clash "
                          f"needs now; the flows and tests that call it are written with the new name)", warnings)
            q_text = q_spec.read_text(encoding="utf-8")
            # q's step hands its value on under its own label, which stays; only the method's name changes.
            self.assertIn('"Read Signing Code", () => shopFormPage.readSigningCode()', q_text, (old_call, warnings))
            self.assertTrue([w for w in warnings if w.startswith(f"{pe.CALLERS['updated']}q: ")], warnings)
            self.assertFalse([w for w in warnings if "only an earlier build" in w], "said once, as a rename (NEW-301)")
            page = (app / "playwright-ts/pages/methods/ShopFormPage.ts").read_text(encoding="utf-8")
            self.assertNotIn(old_call.split("shopFormPage.")[1].split("(")[0] + "(", page)


class PublishedClasses(unittest.TestCase):
    """NEW-291 cause 3: an application published when 'Login Page' became the class ShopLoginPagePage keeps that
    class when it is published again: no second class, no files of it left behind; the record holds the class."""

    def setUp(self):
        import framework_publisher as fp
        self.tmp = Path(tempfile.mkdtemp())
        patcher = mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.tmp / "learning")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.generated, self.apps = self.tmp / "generated", self.tmp / "Apps"
        self.app = self.apps / "shop"
        self.model("a", self.login_page(sign_in_model("a")))
        self.model("b", self.login_page(sign_in_model("b", remember=True)))
        earlier = fp.page_name
        with mock.patch.object(fp, "page_name", lambda app, page, keep_app=False, keep_suffix=False:
                               earlier(app, page, keep_app, True)):            # the rule before NEW-291
            pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        record = pe.load_names_record(self.app)
        record["Login Page"].pop("class")                                       # a record from before it held one
        (self.app / pe.NAMES_RECORD).write_text(json.dumps(record), encoding="utf-8")

    model = CounterNames.model

    @staticmethod
    def login_page(model):
        return json.loads(json.dumps(model).replace('"Login"', '"Login Page"'))

    def classes(self):
        return sorted({p.name.split(".")[0] for p in self.app.rglob("*") if "ShopLogin" in p.name
                       or "shop_login" in p.name})

    def test_the_published_class_is_kept_by_one_tests_publish_and_by_every_tests(self):
        self.assertEqual(self.classes(), ["ShopLoginPagePage", "shop_login_page_page"])
        self.model("a", self.login_page(with_step(sign_in_model("a"), 3, 'Enter "1" in "Code"', "CODE", "1")))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="a")
        self.assertEqual(self.classes(), ["ShopLoginPagePage", "shop_login_page_page"])
        self.assertIn("enterCode(", (self.app / "playwright-ts/pages/methods/ShopLoginPagePage.ts").read_text(
            encoding="utf-8"))
        self.assertEqual(pe.load_names_record(self.app)["Login Page"]["class"], "ShopLoginPagePage")
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertEqual(self.classes(), ["ShopLoginPagePage", "shop_login_page_page"])
        self.assertFalse([p for p in self.tmp.rglob("*") if p.name.split(".")[0] in ("ShopLoginPage", "shop_login_page")])

    def test_a_new_application_takes_the_class_word_once(self):
        shutil.rmtree(self.app)
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertEqual(self.classes(), ["ShopLoginPage", "shop_login_page"])
        self.assertEqual(pe.load_names_record(self.app)["Login Page"]["class"], "ShopLoginPage")


class EarlierBuilds(Published):
    """NEW-287: one test's publish brings a page file's 'Tests:' note up to date, and withdraws to .agent/removed the
    methods and pages only the test's earlier build used - never one another test uses, never one edited by hand."""

    PAGES = ("playwright-ts/pages/methods/ShopLoginPage.ts", "playwright-js/pages/methods/ShopLoginPage.js",
             "playwright-py/pages/shop_login_page.py", "Pages/Resources/ShopLoginPage.resource")

    def with_code(self):
        return with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123")

    def removed(self):
        return sorted(p.relative_to(self.tmp).as_posix() for p in (self.tmp / ".agent").rglob("*") if p.is_file()
                      and p.suffix != ".xlsx") if (self.tmp / ".agent").exists() else []

    def test_the_tests_note_lists_the_tests_that_use_the_page(self):
        shutil.rmtree(self.app)
        shutil.rmtree(self.generated / "b")
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)        # a alone
        for page in self.PAGES:
            self.assertIn("Tests: a\n", (self.app / page).read_text(encoding="utf-8").replace("\r", ""), page)
        self.model("b", sign_in_model("b", remember=True))
        self.publish("b")
        for page in self.PAGES:
            self.assertIn("Tests: a, b", (self.app / page).read_text(encoding="utf-8"), page)

    def test_a_tests_note_edited_by_hand_stays(self):
        ts = self.app / self.PAGES[0]
        mine = ts.read_text(encoding="utf-8").replace(" * Tests: a, b", " * Tests: a, b (mine)")
        ts.write_text(mine, encoding="utf-8")
        self.model("c", sign_in_model("c"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test="c")
        self.assertIn(" * Tests: a, b (mine)", ts.read_text(encoding="utf-8"))
        self.assertIn("Tests: a, b, c", (self.app / self.PAGES[1]).read_text(encoding="utf-8"))

    def test_a_method_only_the_earlier_build_used_is_withdrawn(self):
        self.model("a", self.with_code())
        self.publish("a")
        ts = self.app / self.PAGES[0]
        self.assertIn("async enterCode(", ts.read_text(encoding="utf-8"))
        b_method = self.method_text(ts, "tickRemember")
        self.model("a", sign_in_model("a"))
        _, warnings = self.publish("a")
        for page in self.PAGES:
            text = (self.app / page).read_text(encoding="utf-8")
            self.assertNotIn("Code", text.replace("Code field", ""), page)
        self.assertEqual(self.method_text(ts, "tickRemember"), b_method, "b's method stays")
        locators = json.loads((self.app / "Pages/locators/ShopLoginPage.locators.json").read_text(encoding="utf-8"))
        self.assertNotIn("code", locators, "its locator goes with it")
        self.assertIn("remember", locators)
        self.assertEqual(len([r for r in self.removed() if "ShopLoginPage" in r or "shop_login_page" in r]),
                         len(self.PAGES), self.removed())
        self.assertTrue([w for w in warnings if "enterCode only an earlier build of this test used, withdrawn" in w],
                        warnings)

    def test_a_method_another_test_uses_or_one_edited_by_hand_is_never_withdrawn(self):
        self.model("a", self.with_code())
        self.model("b", with_step(sign_in_model("b", remember=True), 3, 'Enter "1" in "Code"', "CODE", "1"))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.model("a", sign_in_model("a"))
        self.publish("a")
        self.assertIn("async enterCode(", (self.app / self.PAGES[0]).read_text(encoding="utf-8"), "b uses it")

        self.model("b", sign_in_model("b", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.model("a", self.with_code())
        self.publish("a")
        ts = self.app / self.PAGES[0]
        ts.write_text(ts.read_text(encoding="utf-8").replace(
            'await this.fill(this.locate("code"), value);', 'await this.fill(this.locate("code"), value); // mine'),
            encoding="utf-8")
        self.assertIn("// mine", ts.read_text(encoding="utf-8"))
        self.model("a", sign_in_model("a"))
        _, warnings = self.publish("a")
        self.assertIn("// mine", ts.read_text(encoding="utf-8"), "edited by hand: kept")
        self.assertIn("code", json.loads((self.app / "Pages/locators/ShopLoginPage.locators.json").read_text(
            encoding="utf-8")), "the locator the kept method uses stays")
        self.assertTrue([w for w in warnings if w.startswith(method_merge.MARKS["gone"]) and "enterCode" in w],
                        warnings)
        self.assertNotIn("Code", (self.app / self.PAGES[1]).read_text(encoding="utf-8").replace("Code field", ""))

    def account(self, model):
        """The model with one more step on a page of its own (Account)."""
        from agent.tests.test_publish_engine import locator, method
        model = json.loads(json.dumps(model))
        model["locators"].append(locator("NOTE", "#note", page="Account"))
        model["keywords"].insert(-1, method("Read Note", [], m.op("click_as_user", m.loc("NOTE")), page="Account"))
        model["steps"].append({"step": 3, "keyword": "Read Note", "page": "Account", "args": [],
                               "ops": [m.comment("Step 3: read the note")]})
        return model

    def test_a_page_only_the_earlier_build_used_is_withdrawn(self):
        self.model("a", self.account(sign_in_model("a")))
        self.publish("a")
        account = sorted(p.relative_to(self.app).as_posix() for p in self.app.rglob("*")
                         if p.is_file() and "ShopAccountPage" in p.name or "shop_account_page" in p.name)
        self.assertEqual(len(account), len(TARGETS) + 1, account)         # a page file each, and its locator file
        self.model("a", sign_in_model("a"))
        self.publish("a")
        self.assertFalse([p for p in self.app.rglob("*") if "ShopAccountPage" in p.name
                          or "shop_account_page" in p.name])
        self.assertEqual(len([r for r in self.removed() if "ShopAccountPage" in r or "shop_account_page" in r]),
                         len(account), self.removed())
        for shared in ("playwright-ts/support/fixtures.ts", "Shop.resource"):
            self.assertNotIn("ShopAccountPage", (self.app / shared).read_text(encoding="utf-8"), shared)

    def test_nothing_is_withdrawn_while_a_held_tests_model_is_not_read(self):
        self.model("a", self.account(sign_in_model("a")))
        self.publish("a")
        shutil.rmtree(self.generated / "b")                 # b was built from another folder of builds
        self.model("a", sign_in_model("a"))
        self.publish("a")
        self.assertTrue((self.app / "playwright-ts/pages/methods/ShopAccountPage.ts").exists())
        self.assertFalse(self.removed())

    def edit(self, page, line):
        """A person's edit in the page file's method holding the line."""
        text = (self.app / page).read_text(encoding="utf-8")
        self.assertIn(line, text)
        (self.app / page).write_text(text.replace(line, line + " // mine"), encoding="utf-8")

    def locators(self, page_class):
        return json.loads((self.app / f"Pages/locators/{page_class}.locators.json").read_text(encoding="utf-8"))

    def test_a_full_publish_keeps_an_entry_a_method_edited_by_hand_still_uses(self):
        # NEW-296: the locator file is written whole; b no longer ticks remember, so no model has that element.
        self.edit(self.PAGES[0], 'await this.checkAsUser(this.locate("remember"));')
        self.model("b", sign_in_model("b"))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertIn("// mine", (self.app / self.PAGES[0]).read_text(encoding="utf-8"))
        self.assertEqual(self.locators("ShopLoginPage")["remember"]["primary"], "#remember")
        self.assertTrue([w for w in warnings if "edited by hand and use locator remember, kept" in w
                         and "playwright-ts/pages/methods/ShopLoginPage.ts: tickRemember" in w], warnings)

    def test_a_full_publish_drops_an_entry_no_method_edited_by_hand_uses(self):
        self.model("b", sign_in_model("b"))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS)
        self.assertNotIn("remember", self.locators("ShopLoginPage"))
        self.assertFalse([w for w in warnings if "use locator" in w], warnings)

    def test_a_page_no_model_has_keeps_the_entries_a_method_edited_by_hand_uses(self):
        for test in ("a", None):                        # one test's publish withdraws the page; every test's too
            with self.subTest(publish=test or "every test"):
                self.setUp()
                self.addCleanup(shutil.rmtree, self.tmp, True)
                self.model("a", self.account(sign_in_model("a")))
                self.publish("a")
                self.edit("playwright-ts/pages/methods/ShopAccountPage.ts", 'this.locate("note"));')
                self.model("a", sign_in_model("a"))
                _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, SUITE, TARGETS, test=test)
                self.assertIn("// mine", (self.app / "playwright-ts/pages/methods/ShopAccountPage.ts").read_text(
                    encoding="utf-8"))
                self.assertEqual(list(self.locators("ShopAccountPage")), ["$page", "note"])
                self.assertTrue([w for w in warnings if "edited by hand and use locator note, kept" in w
                                 and "ShopAccountPage.ts: readNote" in w], warnings)
                self.assertFalse((self.app / "playwright-js/pages/methods/ShopAccountPage.js").exists())


class TheBuildReport(Published):
    """Rule 6: the publish stage keeps the files the publish wrote; the callers' lines are its warnings."""

    def test_the_publish_stage_lists_the_files_written_relative_to_the_application(self):
        import contextlib
        import io
        import framework_publisher as fp
        import stages_publish
        self.model("a", with_step(sign_in_model("a"), 3, 'Enter "123" in the "Code" field', "CODE", "123"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fp.main(["--app", "shop", "--generated", str(self.generated), "--apps", str(self.apps), "--suite", SUITE,
                     "--targets", "playwright-ts", "--test", "a"])
        log = self.tmp / "publish.log"
        log.write_text(out.getvalue() + "WARNING: a line that is not a file\n", encoding="utf-8")
        written = stages_publish.written_files(log, self.app)
        self.assertIn("playwright-ts/tests/a.spec.ts", written)
        self.assertIn("playwright-ts/pages/methods/ShopLoginPage.ts", written)
        self.assertFalse([w for w in written if "/b." in w or w.endswith("b.xlsx")], written)
        self.assertEqual(stages_publish.written_files(self.tmp / "none.log", self.app), [])


class UpdateCalls(unittest.TestCase):
    """update_calls: a line is changed only when it can be brought to the new form safely."""

    def pattern(self, page, name):
        import re
        return re.compile(re.escape(f"p.{name}") + r"(?![\w$])")

    def call(self, line, forms=(), values=()):
        return {"page": "P", "name": "go", "line": line, "forms": [line, *forms], "values": list(values)}

    def test_a_line_in_a_shorter_form_that_does_the_same_stays(self):
        text = "const user = 1;\n  step(1, () => p.go(user));\n"
        out = pe.update_calls(text, [self.call("  step(1, () => p.go(user, false));",
                                               ["  step(1, () => p.go(user));"], ["user"])], {("P", "go")}, self.pattern)
        self.assertEqual(out, (text, [], []))

    def test_a_value_the_file_does_not_have_is_never_written_in(self):
        text = "const user = 1;\n  step(1, () => p.go(user));\n"
        out = pe.update_calls(text, [self.call("  step(1, () => p.go(user, code));", values=["user", "code"])],
                              {("P", "go")}, self.pattern)
        self.assertEqual(out, (text, [], [(("P", "go"), "it has no value for code")]))

    def test_a_call_brought_to_the_new_form_changes_only_its_line(self):
        text = "const user = 1;\n    step(1, () => p.go(user));\n  p.gone();\n"
        out = pe.update_calls(text, [self.call("  step(1, () => p.go(user, true));", values=["user"])],
                              {("P", "go")}, self.pattern)
        self.assertEqual(out[0], "const user = 1;\n    step(1, () => p.go(user, true));\n  p.gone();\n")
        self.assertEqual(out[1], [("P", "go")])


class MergeOnly(unittest.TestCase):
    """method_merge.merge_only: the named methods from the generation, every other one as it is."""

    SPEC = method_merge.spec_for("x.ts")
    HEAD = ['import { BasePage } from "../../support/basePage";', "", "export class P extends BasePage {",
            '  protected locators = "P";', ""]

    def text(self, *members):
        lines = list(self.HEAD)
        for index, (name, body) in enumerate(members):
            lines += ([""] if index else []) + [f"  /** {name} */", f"  async {name}() {{", f"    {body}", "  }"]
        return "\n".join(lines + ["}", ""])

    def test_a_new_method_goes_after_its_predecessor_with_its_doc_line_and_the_others_stay(self):
        current = self.text(("one", "await a(); // edited"), ("three", "await c();"))
        generated = self.text(("one", "await a();"), ("two", "await b();"), ("three", "await c2();"))
        record = method_merge.record(self.text(("one", "await a();"), ("three", "await c();")), self.SPEC)
        out = method_merge.merge_only(generated, current, self.SPEC, record, {"two"})
        self.assertEqual(out["text"], self.text(("one", "await a(); // edited"), ("two", "await b();"),
                                                ("three", "await c();")))
        self.assertEqual(out["added"], ["two"])
        self.assertNotEqual(out["record"]["methods"]["one"], method_merge.record(current, self.SPEC)["methods"]["one"],
                            "one stays the person's edit")

    def test_a_new_first_method_keeps_the_old_first_ones_doc_line(self):
        current = self.text(("two", "await b();"))
        generated = self.text(("one", "await a();"), ("two", "await b();"))
        out = method_merge.merge_only(generated, current, self.SPEC, method_merge.record(current, self.SPEC), {"one"})
        self.assertEqual(out["text"], generated)

    def test_a_new_file_holds_the_named_methods_alone(self):
        generated = self.text(("one", "await a();"), ("two", "await b();"))
        out = method_merge.merge_only(generated, None, self.SPEC, None, {"two"})
        self.assertEqual(out["text"], self.text(("two", "await b();")))

    def test_a_named_method_the_person_edited_is_kept_unless_discarded(self):
        published = self.text(("one", "await a();"))
        current = self.text(("one", "await a(); // mine"))
        generated = self.text(("one", "await a2();"))
        record = method_merge.record(published, self.SPEC)
        out = method_merge.merge_only(generated, current, self.SPEC, record, {"one"})
        self.assertEqual((out["text"], out["kept"]), (current, ["one"]))
        out = method_merge.merge_only(generated, current, self.SPEC, record, {"one"}, discard=True)
        self.assertEqual((out["text"], out["updated"]), (generated, ["one"]))


if __name__ == "__main__":
    unittest.main()
