"""
Learning store (agent/src/learning_store.py, RUL-07): a supervisor's fix is kept as a correction, verified only by a
live run that passed, and then shown to the local model for similar steps; nothing else is ever shown. No model
is called: the prompts are built and compared, and Claude is a stand-in.

    python -m unittest agent.tests.test_unit_learning_store -v
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import learning_store  # noqa: E402
import local_Agent  # noqa: E402
import locator_agent  # noqa: E402
import orchestrator  # noqa: E402
import secret_values  # noqa: E402
import supervisor  # noqa: E402


APP = "Shop"        # the application a build is for (its --framework): it learns in it and is shown its records
SAVE_STEP = {"step": 4, "action": "Click", "action_type": "CLICK", "description": "Click Save in the Edit dialog"}
CANDIDATES = [{"key": "e1", "tag": "button", "text": "Save", "selectors": []},
              {"key": "e2", "tag": "a", "text": "Save draft", "selectors": []}]


class Store(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "learning"
        mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.dir), learning_store.APP_ENV: APP}).start()
        mock.patch.multiple(learning_store, LEARNING="on", HOLD_OUT_TEST=False, MAX_EXAMPLES=3,
                            MAX_EXAMPLE_CHARS=1200, MIN_SIMILARITY=0.25,
                            MEANING="off").start()      # the words alone; the embeddings are tested apart (Meaning)

    def tearDown(self):
        mock.patch.stopall()
        self._tmp.cleanup()

    def correction(self, test="t1", fix="4|choose|e1||", step="Click Save in the dialog", answer="a 'Save draft'",
                   corrected="button 'Save' in dialog 'Edit'", stage="locate", **extra):
        return learning_store.record_fix(test, fix, stage, {"step": step, "action": "Click"}, answer, corrected,
                                         reason="the draft link is not the dialog's button", **extra)

    # ---------------- what is kept

    def test_only_a_verified_correction_is_shown(self):
        rid = self.correction()
        self.assertEqual(learning_store.examples("locate", SAVE_STEP), [], "provisional: never shown")
        self.assertEqual(learning_store.verify([rid], {"build": "b2", "run": "live", "at": "now"}), [rid])
        shown = learning_store.examples("locate", SAVE_STEP)
        self.assertEqual([r["id"] for r in shown], [rid])
        self.assertEqual(shown[0]["proof"]["run"], "live")
        self.assertEqual(learning_store.examples("plan", SAVE_STEP), [], "another stage's correction")

        self.assertEqual(learning_store.reject([rid], "undone"), [rid])
        self.assertEqual(learning_store.examples("locate", SAVE_STEP), [], "undone: never shown again")
        self.assertEqual(learning_store.verify([rid], {"build": "b3"}), [], "and never verified again")

    def test_the_same_fix_is_one_record_and_keeps_its_proof(self):
        rid = self.correction()
        learning_store.verify([rid], {"build": "b2"})
        self.assertEqual(self.correction(), rid)                  # the next build applies the same fix again
        self.assertEqual(learning_store.records()[rid]["status"], "verified")
        lines = (self.dir / learning_store.FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2, "nothing appended for a fix already kept")

    def test_secret_values_are_hidden(self):
        secret_values.SECRETS.clear()
        secret_values.remember("password", "Hunter2Pass")
        try:
            self.correction(step='Type "Hunter2Pass" in Password, then "4111 1111" in Card',
                            answer="field 'Hunter2Pass'", secrets={"4111 1111"})
        finally:
            secret_values.SECRETS.clear()
        text = (self.dir / learning_store.FILE).read_text(encoding="utf-8")
        self.assertNotIn("Hunter2Pass", text)
        self.assertNotIn("4111 1111", text)
        self.assertIn(learning_store.MASK, text)

    def test_builds_writing_at_once_lose_no_line(self):
        errors = []

        def write(n):
            try:
                for i in range(15):
                    self.correction(test=f"t{n}", fix=f"{i}|choose|k{n}||", step=f"Click item {i} of list {n}")
            except Exception as error:     # noqa: BLE001 - reported by the test
                errors.append(error)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # Builds are processes: three more write at once beside them.
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import learning_store as s\n"
                  "for i in range(10): s.record_fix('p' + sys.argv[2], str(i), 'locate', {'step': 'x'}, 'a', 'b')")
        processes = [subprocess.Popen([sys.executable, "-c", script, _SRC, str(n)]) for n in range(3)]
        self.assertEqual([p.wait(timeout=60) for p in processes], [0, 0, 0])
        self.assertEqual(errors, [])
        lines = (self.dir / learning_store.FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 120)
        self.assertEqual(len({json.loads(line)["id"] for line in lines}), 120)
        with learning_store._locked(self.dir / learning_store.FILE):      # nobody holds it any more
            pass

    # ---------------- what is shown

    def test_the_most_similar_first_within_the_limits(self):
        near = self.correction(fix="a", step="Click Save in the Edit dialog")
        far = self.correction(fix="b", step="Click Save in the Address dialog")
        other = self.correction(fix="c", step="Type the city in the address form")
        learning_store.verify([near, far, other], {"build": "b"})
        self.assertEqual([r["id"] for r in learning_store.examples("locate", SAVE_STEP)], [near, far])

        learning_store.MAX_EXAMPLES = 1
        self.assertEqual([r["id"] for r in learning_store.examples("locate", SAVE_STEP)], [near])
        learning_store.MAX_EXAMPLES = 3
        learning_store.MAX_EXAMPLE_CHARS = 200
        block = learning_store.prompt_block("locate", [SAVE_STEP])
        self.assertEqual(block.count("- step: "), 1, "only what fits the size limit")

    def test_the_examples_a_stage_is_shown_are_written_to_the_builds_log_and_summed(self):
        """NEW-77: a build records which verified fixes its prompts were given (counts per stage, plus the ids)."""
        log = self.dir.parent / "learning_shown.jsonl"
        near = self.correction(fix="a", step="Click Save in the Edit dialog")
        learning_store.verify([near], {"build": "b"})
        env = {learning_store.SHOWN_LOG_ENV: str(log), learning_store.BUILD_ENV: "b7", learning_store.STAGE_ENV: "locate"}
        with mock.patch.dict(os.environ, env):
            self.assertTrue(learning_store.prompt_block("locate", [SAVE_STEP]))
            self.assertTrue(learning_store.prompt_block("locate", [SAVE_STEP]))
            self.assertEqual(learning_store.prompt_block("plan", [{"description": "Open the home page"}]), "",
                             "nothing shown: nothing written")
        got = learning_store.shown_summary(log, "b7")
        self.assertEqual((got["prompts"], got["ids"], got["stages"]["locate"]), (2, [near], {"prompts": 2, "ids": [near]}))
        self.assertEqual(learning_store.shown_summary(log, "another build")["prompts"], 0)
        self.assertEqual(learning_store.shown_summary(self.dir.parent / "none.jsonl")["prompts"], 0)
        self.assertEqual(log.read_text(encoding="utf-8").count(chr(10)), 2)
        learning_store.prompt_block("locate", [SAVE_STEP])               # no log named: a call outside a build writes nothing
        self.assertEqual(log.read_text(encoding="utf-8").count(chr(10)), 2)

    def test_learning_off_shows_nothing(self):
        learning_store.verify([self.correction()], {"build": "b"})
        learning_store.LEARNING = "off"
        self.assertEqual(learning_store.examples("locate", SAVE_STEP), [])
        self.assertEqual(learning_store.prompt_block("locate", [SAVE_STEP]), "")
        self.assertEqual(learning_store.reuse_input("locate", [SAVE_STEP], "t9"), {})

    def test_a_replay_holds_out_the_tests_own_corrections(self):
        mine = self.correction(test="t1", fix="a")
        theirs = self.correction(test="t2", fix="b")
        learning_store.verify([mine, theirs], {"build": "b"})
        learning_store.HOLD_OUT_TEST = True
        self.assertEqual([r["id"] for r in learning_store.examples("locate", SAVE_STEP, test="t1")], [theirs])

    # ---------------- the local model's prompts

    def test_a_verified_correction_changes_the_locate_prompt(self):
        before = locator_agent.build_decide_prompt(SAVE_STEP, CANDIDATES)
        rid = self.correction()
        self.assertEqual(locator_agent.build_decide_prompt(SAVE_STEP, CANDIDATES), before, "provisional: unchanged")
        learning_store.verify([rid], {"build": "b"})
        after = locator_agent.build_decide_prompt(SAVE_STEP, CANDIDATES)
        self.assertIn("CORRECTED EARLIER ANSWERS", after)
        self.assertIn("right: button 'Save' in dialog 'Edit'", after)
        self.assertLess(after.index("CORRECTED EARLIER ANSWERS"), after.index("\nSTEP:"))
        self.assertIn("right: button 'Save' in dialog 'Edit'", locator_agent.build_choose_prompt(SAVE_STEP, CANDIDATES))
        learning_store.LEARNING = "off"
        self.assertEqual(locator_agent.build_decide_prompt(SAVE_STEP, CANDIDATES), before)

    def test_a_verified_correction_changes_the_plan_prompt(self):
        case = {"steps": [SAVE_STEP]}
        before = local_Agent.build_prompt(case, {4})
        rid = self.correction(stage="plan", fix="4|rename|Click Thing|Save Edit Dialog|",
                              answer="keyword 'Click Thing'", corrected="keyword 'Save Edit Dialog'")
        learning_store.verify([rid], {"build": "b"})
        after = local_Agent.build_prompt(case, {4})
        self.assertNotEqual(after, before)
        self.assertIn("answered: keyword 'Click Thing'", after)
        self.assertIn("right: keyword 'Save Edit Dialog'", after)
        self.assertEqual(local_Agent.build_prompt(case, {4}, learned=False), before)

    # ---------------- reuse of an earlier answer

    def test_an_earlier_answer_made_without_the_corrections_is_not_reused(self):
        self.assertEqual(learning_store.reuse_input("locate", [SAVE_STEP], "t9"), {}, "none: reused as before")
        learning_store.verify([self.correction()], {"build": "b"})
        made = learning_store.reuse_input("locate", [SAVE_STEP], "t9")
        self.assertIn("learning_sha256", made)
        self.assertEqual(orchestrator.changed_inputs({"x": 1}, {"x": 1, **made}),
                         ["the verified corrections shown to the model changed (learning_store.py)"])


class OneApplicationsRecords(unittest.TestCase):
    """NEW-322: a record keeps the application it was learned in (the build's --framework APP); only the current
    application's verified records are ever shown, through every way a prompt or a reuse key reads them; a record with
    no application (an older store) is shown to none until an owner assigns it; a caller that names no application gets
    nothing, never every application's."""

    def setUp(self):
        Store.setUp(self)
        os.environ.pop(learning_store.PROJECT_ENV, None)       # a build started outside the portal: no project

    tearDown = Store.tearDown

    def verified(self, app, test="t1", fix="a", corrected="button 'Save' in dialog 'Edit'", project=None):
        rid = learning_store.record_fix(test, fix, "locate", {"step": "Click Save in the dialog", "action": "Click"},
                                        "a 'Save draft'", corrected, reason="r", app=app, project=project)
        learning_store.verify([rid], {"build": "b"}, app=app, project=project)    # a passing run of that scope
        return rid

    def every_way(self, app):
        """What each reader gives a prompt of the application: examples, prompt_block, shown_ids, reuse_input, and the
        stages' own prompt builders (locate, plan), which read the build's application."""
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: app}):
            return {"examples": [r["id"] for r in learning_store.examples("locate", SAVE_STEP)],
                    "examples_named": [r["id"] for r in learning_store.examples("locate", SAVE_STEP, app=app)],
                    "block": learning_store.prompt_block("locate", [SAVE_STEP]),
                    "ids": learning_store.shown_ids("locate", [SAVE_STEP]),
                    "reuse": learning_store.reuse_input("locate", [SAVE_STEP], "t9"),
                    "locate_prompt": "CORRECTED EARLIER ANSWERS" in locator_agent.build_decide_prompt(SAVE_STEP,
                                                                                                     CANDIDATES)}

    def test_two_applications_with_the_same_page_and_label_see_only_their_own(self):
        mine = self.verified("Shop", fix="a", corrected="button 'Save' in dialog 'Edit'")
        theirs = self.verified("Bank", test="t2", fix="b", corrected="button 'Save' in dialog 'Payee'")
        self.assertEqual(learning_store.records()[mine]["app"], "Shop")
        shop, bank = self.every_way("Shop"), self.every_way("Bank")
        self.assertEqual((shop["examples"], shop["examples_named"], shop["ids"]), ([mine], [mine], [mine]))
        self.assertEqual((bank["examples"], bank["examples_named"], bank["ids"]), ([theirs], [theirs], [theirs]))
        self.assertIn("dialog 'Edit'", shop["block"])
        self.assertNotIn("Payee", shop["block"], "another application's label never reaches this one's prompt")
        self.assertNotIn("dialog 'Edit'", bank["block"])
        self.assertNotEqual(shop["reuse"], bank["reuse"])
        self.assertEqual(self.every_way("Docs"), {"examples": [], "examples_named": [], "block": "", "ids": [],
                                                  "reuse": {}, "locate_prompt": False})

    def test_a_record_with_no_application_is_shown_to_none_until_an_owner_assigns_it(self):
        old = self.verified("")                       # as a store written before records kept their application
        with open(self.dir / learning_store.FILE, encoding="utf-8") as handle:
            self.assertTrue(all("app" not in json.loads(line) or json.loads(line)["app"] is None for line in handle))
        self.assertIsNone(learning_store.records()[old].get("app"))
        for app in ("Shop", "Bank"):
            self.assertEqual(self.every_way(app)["ids"], [], app)
        self.assertEqual(learning_store.assign_app("Shop", tests=["another test"]), [], "only the tests named")
        self.assertEqual(learning_store.assign_app("Shop", tests=["t1"]), [old])
        self.assertEqual((self.every_way("Shop")["ids"], self.every_way("Bank")["ids"]), ([old], []))
        self.assertEqual(learning_store.assign_app("Bank", tests=None), [], "a record of an application never moves")
        with self.assertRaises(ValueError):
            learning_store.assign_app("  ")

    def test_a_caller_that_names_no_application_gets_nothing(self):
        self.verified("Shop")
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: ""}):
            self.assertEqual(learning_store.examples("locate", SAVE_STEP), [])
            self.assertEqual(learning_store.prompt_block("locate", [SAVE_STEP]), "")
            self.assertEqual(learning_store.shown_ids("locate", [SAVE_STEP]), [])
            self.assertEqual(learning_store.reuse_input("locate", [SAVE_STEP], "t9"), {})
            self.assertNotIn("CORRECTED", locator_agent.build_decide_prompt(SAVE_STEP, CANDIDATES))
            self.assertEqual(learning_store.app_records(), [])
        self.assertEqual([r["app"] for r in learning_store.app_records("Shop")], ["Shop"])
        self.assertEqual(learning_store.app_records("Bank"), [])
        os.environ.pop(learning_store.APP_ENV, None)
        self.assertEqual(learning_store.examples("locate", SAVE_STEP), [], "no application in the environment")
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: "Shop"}):
            self.assertEqual(learning_store.examples("locate", SAVE_STEP, app=""), [], "named as none: none")
            self.assertEqual(learning_store.examples("locate", SAVE_STEP, app="Bank"), [], "the caller's name wins")

    def test_a_record_written_in_a_build_keeps_the_builds_application(self):
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: " Bank "}):
            rid = learning_store.record_fix("t1", "a", "locate", {"step": "s"}, "x", "y")
        self.assertEqual(learning_store.records()[rid]["app"], "Bank")
        self.assertEqual(learning_store.record_fix("t1", "a", "locate", {"step": "s"}, "x", "y", app="Bank"), rid)
        self.assertEqual(len((self.dir / learning_store.FILE).read_text(encoding="utf-8").splitlines()), 1,
                         "the same correction in the same application: nothing appended")

    def test_the_build_gives_its_stages_and_its_reuse_key_its_application(self):
        out = Path(self._tmp.name) / "Edit_record"
        context = {"logs": out, "out": out, "build": "b", "args": SimpleNamespace(framework="Shop")}
        self.assertEqual(orchestrator.usage_env(context, "locate")[learning_store.APP_ENV], "Shop")
        self.assertEqual(orchestrator.usage_env({"logs": out, "out": out}, "locate")[learning_store.APP_ENV], "",
                         "a build without a framework application: nothing shown, a record keeps none")
        import stages_plan
        self.verified("Shop", test="other")
        case = Path(self._tmp.name) / "test_case.json"
        case.write_text(json.dumps({"steps": [SAVE_STEP]}), encoding="utf-8")
        os.environ.pop(learning_store.APP_ENV, None)          # the orchestrator's own process has none set
        self.assertIn("learning_sha256", stages_plan.learned_input(context, "locate", case))
        context["args"] = SimpleNamespace(framework="Bank")
        self.assertEqual(stages_plan.learned_input(context, "locate", case), {})

    def test_the_plan_prompt_and_the_command_line_show_only_the_applications_own(self):
        rid = learning_store.record_fix("t1", "4|rename|Click Thing|Save Edit Dialog|", "plan",
                                        {"step": SAVE_STEP["description"], "action": "Click"}, "keyword 'Click Thing'",
                                        "keyword 'Save Edit Dialog'", reason="r", app="Shop")
        learning_store.verify([rid], {"build": "b"})
        case = {"steps": [SAVE_STEP]}
        prompts = {}
        for app in ("Shop", "Bank", ""):
            with mock.patch.dict(os.environ, {learning_store.APP_ENV: app}):
                prompts[app] = local_Agent.build_prompt(case, {4})
        self.assertIn("right: keyword 'Save Edit Dialog'", prompts["Shop"])
        self.assertNotIn("Save Edit Dialog", prompts["Bank"])
        self.assertEqual(prompts[""], prompts["Bank"], "no application: the prompt as without a store")
        for argv, shown in ((["--app", "Shop"], True), (["--app", "Bank"], False), ([], False)):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                learning_store.main(argv + ["--stage", "plan", "--step", SAVE_STEP["description"]])
            self.assertEqual("Save Edit Dialog" in out.getvalue(), shown, argv)

    def test_the_owner_assigns_old_records_from_the_command_line(self):
        old = self.verified("")
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            learning_store.main(["--assign-app", "Shop"])            # neither --tests nor --all: refused
        with mock.patch("sys.stdout"):
            self.assertEqual(learning_store.main(["--assign-app", "Shop", "--all"]), 0)
        self.assertEqual(learning_store.records()[old]["app"], "Shop")

    def in_project(self, project, app="Shop"):
        """What every reader gives a prompt of app in the project (as the portal starts a job: QE_LEARNING_PROJECT)."""
        with mock.patch.dict(os.environ, {learning_store.PROJECT_ENV: project}):
            found = self.every_way(app)
            found["named"] = [r["id"] for r in learning_store.examples("locate", SAVE_STEP, app=app, project=project)]
            found["records"] = [r["id"] for r in learning_store.app_records(app)]
            found["plan"] = local_Agent.build_prompt({"steps": [SAVE_STEP]}, {4})
            return found

    def test_two_projects_with_the_same_application_name_in_one_store_see_only_their_own(self):
        """Review of NEW-322: projects from before workspaces share the agent's folders and so one store, and the one
        installation-wide Framework application setting can give both their builds the same application name."""
        alpha = self.verified("Shop", test="t1", fix="a", corrected="button 'Save' in dialog 'Edit'", project="alpha")
        beta = self.verified("Shop", test="t2", fix="b", corrected="button 'Save' in dialog 'Payee'", project="beta")
        self.assertEqual(learning_store.scope_of(learning_store.records()[alpha]), ("alpha", "Shop"))
        a, b_, none = self.in_project("alpha"), self.in_project("beta"), self.in_project("")
        for found, mine, label in ((a, alpha, "'Edit'"), (b_, beta, "'Payee'")):
            self.assertEqual((found["examples"], found["named"], found["ids"], found["records"]),
                             ([mine], [mine], [mine], [mine]))
            self.assertIn(label, found["block"])
        self.assertNotIn("Payee", a["block"], "another project's label never reaches this project's prompt")
        self.assertNotIn("dialog 'Edit'", b_["block"])
        self.assertNotEqual(a["reuse"], b_["reuse"])
        self.assertEqual((none["ids"], none["block"], none["reuse"], none["locate_prompt"]), ([], "", {}, False),
                         "a build with no project is shown neither project's")
        self.assertNotIn("CORRECTED", none["plan"])
        with mock.patch.dict(os.environ, {learning_store.PROJECT_ENV: "alpha"}):
            self.assertEqual([r["id"] for r in learning_store.examples("locate", SAVE_STEP, app="Shop",
                                                                       project="beta")], [beta], "the caller's wins")
        for argv, shown in ((["--project", "alpha"], "'Edit'"), (["--project", "beta"], "'Payee'")):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                learning_store.main(argv + ["--app", "Shop", "--stage", "locate", "--step", SAVE_STEP["description"]])
            self.assertIn(shown, out.getvalue(), argv)
            self.assertNotIn("'Payee'" if shown == "'Edit'" else "'Edit'", out.getvalue(), argv)

    def test_a_writer_that_names_no_application_never_moves_a_record(self):
        """Review of NEW-322: a test of unknown application (the locator health list) or a build without --framework
        wrote the record of the same test and fix again with no application, and --assign-app --all then gave it to
        another application. Since the second review each scope keeps its own record: a writer of another scope, or
        of none, writes its own and never touches this one."""
        rid = learning_store.record_fix("t1", "a", "locate", {"step": "Click Save"}, "x", "y", app="Shop",
                                        project="alpha")
        alpha = learning_store.records()[rid]
        others = set()
        for app, project in (("", "alpha"), ("", ""), ("Bank", "alpha"), ("Shop", "beta"), ("Shop", ""),
                             (None, None)):
            with mock.patch.dict(os.environ, {learning_store.APP_ENV: "", learning_store.PROJECT_ENV: ""}):
                others.add(learning_store.record_fix("t1", "a", "locate", {"step": "Click Save"}, "x", "z",
                                                     app=app, project=project))
            self.assertEqual(learning_store.records()[rid], alpha, (app, project))
        self.assertEqual(len(others), 5, "each scope its own record ((None, None) here is ('', ''))")
        self.assertNotIn(rid, others)
        self.assertNotIn(rid, learning_store.assign_app("AppC"), "an owner's --all never takes it")
        self.assertNotIn(rid, learning_store.assign_app("AppC", project="alpha"))
        learning_store.verify([rid], {"build": "b"}, app="Shop", project="alpha")
        self.assertEqual(self.in_project("alpha")["records"], [rid], "still the application's own")
        # its own application and project still change it
        learning_store.record_fix("t1", "a", "locate", {"step": "Click Save"}, "x", "z", app="Shop", project="alpha")
        self.assertEqual(learning_store.records()[rid]["corrected"], "z")

    def test_two_scopes_with_the_same_test_and_fix_keep_their_own_record(self):
        """Second review of NEW-322: the record id was the test and fix alone, so a second project's (or a second
        application's) correction of the same test and fix was never kept, and its passing run verified - or its undo
        rejected - the first scope's record. Each scope now keeps its own; verify and reject act only on theirs."""
        def write(app, project, corrected):
            return learning_store.record_fix("login", "fix1", "locate", {"step": "Click Save in the dialog"}, "x",
                                             corrected, app=app, project=project)
        alpha, beta, shop = (write("Bank", "alpha", "button 'Save' in dialog 'Edit'"),
                             write("Bank", "beta", "button 'Save' in dialog 'Payee'"),
                             write("Shop", "alpha", "button 'Save' in dialog 'Cart'"))
        self.assertEqual(len({alpha, beta, shop}), 3, "each scope's correction is kept")
        known = learning_store.records()
        self.assertEqual([learning_store.scope_of(known[r]) for r in (alpha, beta, shop)],
                         [("alpha", "Bank"), ("beta", "Bank"), ("alpha", "Shop")])
        self.assertIn("Payee", known[beta]["corrected"])
        # verify: a run proves only its own scope's records, whichever ids it is handed
        self.assertEqual(learning_store.verify([alpha, beta, shop], {"build": "b"}, app="Bank", project="beta"),
                         [beta])
        self.assertEqual(learning_store.verify_run({alpha: None, shop: None}, None, {"build": "b"}, app="Bank",
                                                   project="beta")[0], [])
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: "", learning_store.PROJECT_ENV: ""}):
            self.assertEqual(learning_store.verify([alpha], {"build": "b"}), [], "a caller of no scope: nothing")
            self.assertEqual(learning_store.reject([alpha], "undone"), [])
        self.assertEqual([r["id"] for r in learning_store.app_records("Bank", project="alpha")], [],
                         "beta's passing run never shows alpha's record in alpha's prompts")
        self.assertEqual([r["id"] for r in learning_store.app_records("Bank", project="beta")], [beta])
        # reject: an undo in one scope never touches another's record
        self.assertEqual(learning_store.reject([alpha, beta, shop], "undone", app="Bank", project="beta"), [beta])
        known = learning_store.records()
        self.assertEqual([known[r]["status"] for r in (alpha, beta, shop)], ["provisional", "rejected", "provisional"])
        self.assertEqual(learning_store.verify([alpha], {"build": "b"}, app="Bank", project="alpha"), [alpha])
        self.assertEqual([r["id"] for r in learning_store.app_records("Bank", project="alpha")], [alpha])
        self.assertEqual(learning_store.app_records("Shop", project="alpha"), [])

    def test_a_self_healing_pass_settles_and_verifies_only_its_own_scopes_accepted_fix(self):
        """Second review of NEW-322: selfheal_settle keyed the accepted fixes by test, was and now alone, so a run of
        one project verified another project's accepted fix of the same test and locators."""
        import selfheal_settle
        ids = {project: learning_store.record_chosen_element("pays", "1", "Click Pay", "#old", "#new", "self-healing",
                                                             app="Bank", project=project)
               for project in ("alpha", "beta")}
        self.assertNotEqual(ids["alpha"], ids["beta"])
        folder = Path(self._tmp.name) / "run"
        (folder / selfheal_settle.FOLDER).mkdir(parents=True)
        (folder / selfheal_settle.FOLDER / "tests-1.jsonl").write_text(json.dumps({"test": "pays", "at": "1"}) + "\n",
                                                                         encoding="utf-8")
        report = {"records": [{"id": "r1", "test": "pays", "keyword": "Click Pay", "healed": True}],
                  "proposals": [{"id": "p1", "action": "locator", "old": "#old", "new": "#new", "records": ["r1"],
                                 "healed": True}]}
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: "", learning_store.PROJECT_ENV: ""}):
            self.assertEqual(selfheal_settle.accepted_fixes(learning_store), {}, "a run of no scope: none")
            self.assertEqual(selfheal_settle.settle(learning_store, folder, report, {}), {})
        self.assertEqual(selfheal_settle.accepted_fixes(learning_store, "Bank", "beta"),
                         {("pays", "#old", "#new"): ids["beta"]})
        self.assertEqual(selfheal_settle.settle(learning_store, folder, report, {}, "job", app="Bank", project="beta"),
                         {"p1": ["r1"]})
        known = learning_store.records()
        self.assertEqual((known[ids["alpha"]]["status"], known[ids["beta"]]["status"]), ("provisional", "verified"))

    def test_an_assigned_old_record_keeps_its_id_and_is_never_moved(self):
        """An old record (written with no scope, so under the id records had then) given an application by an owner:
        its own scope's writer still finds it under that id; a writer naming none never rewrites or moves it."""
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: "", learning_store.PROJECT_ENV: ""}):
            old = learning_store.record_fix("t2", "b", "locate", {"step": "Click Save"}, "x", "y")
            self.assertEqual(old, learning_store.record_id("t2", "b", "", ""))
            self.assertEqual(learning_store.assign_app("Shop", tests=["t2"], project="alpha"), [old])
            before = (self.dir / learning_store.FILE).read_text(encoding="utf-8")
            self.assertEqual(learning_store.record_fix("t2", "b", "locate", {"step": "Click Save"}, "x", "w"), old)
            self.assertEqual((self.dir / learning_store.FILE).read_text(encoding="utf-8"), before, "not rewritten")
        self.assertEqual(learning_store.scope_of(learning_store.records()[old]), ("alpha", "Shop"))
        self.assertEqual(learning_store.find_id("t2", "b", app="Shop", project="alpha"), old)
        self.assertEqual(learning_store.record_fix("t2", "b", "locate", {"step": "Click Save"}, "x", "w", app="Shop",
                                                   project="alpha"), old, "its own scope's writer finds it")
        self.assertEqual(learning_store.records()[old]["corrected"], "w")
        self.assertNotEqual(learning_store.find_id("t2", "b", app="Shop", project="beta"), old,
                            "never another scope's")

    def test_a_project_record_of_no_application_assigned_by_an_owner_is_found_again(self):
        """Review of NEW-322: a portal job always has a project, so a choice whose test's application is unknown is
        kept as (project, ""); once an owner assigned it, find_id did not find it again, a writer of its new scope
        made a second record of the same test and fix, and an undo rejected that one while the assigned one stayed
        shown."""
        def write(corrected="button 'Save' in dialog 'Edit'", app="Shop", project="alpha"):
            return learning_store.record_fix("t3", "c", "locate", {"step": "Click Save in the dialog"}, "x",
                                             corrected, app=app, project=project)
        first = write(app="")
        self.assertEqual(first, learning_store.record_id("t3", "c", "", "alpha"))
        self.assertEqual(learning_store.assign_app("Shop", tests=["t3"], project="alpha"), [first])
        self.assertEqual(learning_store.verify([first], {"build": "b"}, app="Shop", project="alpha"), [first])
        self.assertEqual(learning_store.find_id("t3", "c", app="Shop", project="alpha"), first)
        self.assertEqual(write(), first, "its scope's writer finds the assigned record")
        self.assertEqual(write("button 'Save' in dialog 'Payee'"), first)
        self.assertEqual([r["id"] for r in learning_store.records().values() if r.get("test") == "t3"], [first],
                         "one record of the test and fix in the scope")
        for app, project in (("Bank", "alpha"), ("Shop", "beta"), ("Shop", "")):
            self.assertNotEqual(learning_store.find_id("t3", "c", app=app, project=project), first, (app, project))
        self.assertEqual(learning_store.reject([first], "undone", app="", project="alpha"), [],
                         "the scope it was written in no longer holds it")
        rid = learning_store.find_id("t3", "c", app="Shop", project="alpha")
        self.assertEqual(learning_store.reject([rid], "undone", app="Shop", project="alpha"), [first])
        self.assertEqual(learning_store.records()[first]["status"], "rejected")
        self.assertEqual(learning_store.app_records("Shop", project="alpha"), [], "no longer shown")

    def test_an_owner_assigns_old_records_within_one_project(self):
        old = self.verified("")                                     # before records kept an application or project
        kept = self.verified("", test="t2", fix="b", project="beta")  # no application known, written in beta
        self.assertEqual(learning_store.assign_app("Shop", project="alpha"), [old], "beta's stays beta's")
        self.assertEqual(learning_store.scope_of(learning_store.records()[old]), ("alpha", "Shop"))
        self.assertEqual(self.in_project("alpha")["records"], [old])
        self.assertEqual(self.in_project("")["records"], [], "assigned to alpha: not the no-project scope's")
        with mock.patch("sys.stdout"):
            learning_store.main(["--assign-app", "Shop", "--project", "beta", "--all"])
        self.assertEqual(learning_store.scope_of(learning_store.records()[kept]), ("beta", "Shop"))
        self.assertEqual(self.in_project("beta")["records"], [kept])


class TheStoreLock(unittest.TestCase):
    """NEW-323: the store is written under the pipeline's one file lock (safe_files.file_lock): a folder that refuses
    the lock file is a clear error at once, never a spin; a lock left by a killed build is no wait; a held lock
    times out; and the build goes on without learning."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "learning"
        mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.dir), learning_store.APP_ENV: APP}).start()
        mock.patch.multiple(learning_store, LEARNING="on", HOLD_OUT_TEST=False, MEANING="off", LOCK_SECONDS=1).start()

    def tearDown(self):
        mock.patch.stopall()
        self._tmp.cleanup()

    def in_a_thread(self, call):
        """call() in a thread given 10 seconds; (finished, error or None)."""
        got = {}

        def run():
            try:
                got["value"] = call()
            except BaseException as error:  # noqa: BLE001 - reported by the test
                got["error"] = error
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(10)
        return not thread.is_alive(), got

    def refusing(self):
        """The folder refuses to create the lock file (every way a lock file is opened)."""
        real_open, real_os_open = open, os.open

        def refuse(opener):
            def opened(file, *args, **kwargs):
                if str(file).endswith(".lock"):
                    raise PermissionError(13, "Access is denied", str(file))
                return opener(file, *args, **kwargs)
            return opened
        return mock.patch.multiple("builtins", open=refuse(real_open)), mock.patch.object(os, "open",
                                                                                           refuse(real_os_open))

    def test_a_folder_that_refuses_the_lock_file_is_a_clear_error_at_once(self):
        first, second = self.refusing()
        with first, second:
            done, got = self.in_a_thread(lambda: learning_store.record_correction(
                "t1", "1|choose|a||", "locate", {"step": "Click Save"}, "a", "b"))
        self.assertTrue(done, "the writer spins instead of giving up")
        self.assertIsInstance(got.get("error"), PermissionError)
        self.assertIn(".lock", str(got["error"]))

    def test_the_build_goes_on_without_learning_when_the_lock_is_refused(self):
        # The supervisor keeping a fix, and a publish keeping a hand edit: both go on, with one log line.
        import io
        from contextlib import redirect_stderr
        first, second = self.refusing()
        log = io.StringIO()
        files = {"parts": self.dir / "none.json"}
        with first, second, redirect_stderr(log), \
                mock.patch.object(supervisor, "decision", return_value="right"), \
                mock.patch.object(supervisor, "situation", return_value=({"step": "Click Save"}, "model")), \
                mock.patch.object(supervisor, "step_secrets", return_value=()):
            done, got = self.in_a_thread(lambda: supervisor.learn(
                "locate", {"step": 1, "fix": {"type": "choose"}}, files, {}, "wrong", "out/t1", "b1"))
            self.assertTrue(done)
            self.assertIsNone(got.get("value"))
            self.assertNotIn("error", got)
            done, got = self.in_a_thread(lambda: learning_store.record_hand_edits(
                "t1", "tests/t1.py", "line one\nline two\n", "line one\nline 2\n"))
            self.assertTrue(done)
            self.assertEqual(got.get("value"), [])
        self.assertIn("not kept for learning", log.getvalue())

    def test_embeddings_are_used_when_their_file_cannot_be_locked(self):
        rid = learning_store.record_correction("t1", "a", "locate", {"step": "Click Save"}, "wrong", "right")
        learning_store.verify([rid], {"build": "b"})
        first, second = self.refusing()
        with first, second, mock.patch.object(learning_store, "MEANING", "on"), \
                mock.patch.object(learning_store, "_post_embed", side_effect=lambda t: [[1.0, 0.0]] * len(t)), \
                mock.patch("model_backend.embed_model", return_value="fake-embed"), \
                mock.patch.dict(learning_store._embed_state, {"down_until": 0.0, "logged": False}), \
                redirect_stderr_quiet():
            done, got = self.in_a_thread(lambda: learning_store.vectors(["Click Save", "Press Submit"]))
        self.assertTrue(done, "the writer spins instead of giving up")
        self.assertEqual(got.get("value"), {"Click Save": [1.0, 0.0], "Press Submit": [1.0, 0.0]})

    def test_a_lock_left_by_a_killed_build_is_no_wait(self):
        path = self.dir / learning_store.FILE
        self.dir.mkdir(parents=True)
        script = ("import sys, time; sys.path.insert(0, sys.argv[1]); import learning_store as s\n"
                  "with s._locked(sys.argv[2]):\n    print('held', flush=True); time.sleep(60)")
        holder = subprocess.Popen([sys.executable, "-c", script, _SRC, str(path)], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(TimeoutError):            # held: waited for LOCK_SECONDS, then a clear error
                learning_store.record_correction("t1", "x", "locate", {"step": "Click Save"}, "a", "b")
        finally:
            holder.kill()
            holder.wait(timeout=30)
            holder.stdout.close()
        started = __import__("time").monotonic()
        learning_store.record_correction("t1", "y", "locate", {"step": "Click Save"}, "a", "b")
        self.assertLess(__import__("time").monotonic() - started, 1.0, "the killed build's lock let go at once")
        self.assertIn(learning_store.record_id("t1", "y"), learning_store.records())

    def test_a_lock_file_left_by_the_earlier_lock_is_no_wait(self):
        # The lock before NEW-323 was a file that existed while held: one left behind (a killed build) is fresh.
        self.dir.mkdir(parents=True)
        Path(str(self.dir / learning_store.FILE) + ".lock").write_text("4242", encoding="ascii")
        done, got = self.in_a_thread(lambda: learning_store.record_correction(
            "t1", "z", "locate", {"step": "Click Save"}, "a", "b"))
        self.assertTrue(done)
        self.assertNotIn("error", got)


def redirect_stderr_quiet():
    import io
    from contextlib import redirect_stderr
    return redirect_stderr(io.StringIO())


class FromTheSupervisor(unittest.TestCase):
    """A supervisor fix kept, verified by a passing live run only, then shown for a similar step of another test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.out = root / "Edit_record"
        self.out.mkdir()
        mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(root / "learning"), learning_store.APP_ENV: APP}).start()
        mock.patch.multiple(learning_store, LEARNING="on", HOLD_OUT_TEST=False, MEANING="off").start()
        mock.patch.object(supervisor, "FINDINGS_LOG", root / "findings.jsonl").start()
        mock.patch.object(supervisor, "SUPERVISE_LOCATE", "fix").start()
        mock.patch.object(supervisor.model_backend, "find_claude", return_value="claude").start()
        mock.patch.object(supervisor.model_backend, "activity", return_value={"use": "claude"}).start()
        save = {"key": "saveButton", "tag": "button", "role": "button", "text": "Save", "scans": [1],
                "section": {"role": "dialog", "label": "Edit"}, "accessible_name": "Save",
                "selectors": [{"selector": "#saveButton", "kind": "id", "unique": True}], "occurrences": [{"scan": 1}]}
        draft = {"key": "draftLink", "tag": "a", "role": "link", "text": "Save draft", "scans": [1],
                 "section": {"role": "contentinfo"}, "accessible_name": "Save draft",
                 "selectors": [{"selector": "#draftLink", "kind": "id", "unique": True}], "occurrences": [{"scan": 1}]}
        step = {"step": 1, "label": "1", "action": "Click", "action_type": "CLICK",
                "description": "Click Save in the Edit dialog"}
        self.write("test_case.expanded.json", {"steps": [step]})
        self.write("merged_elements.json", {"metadata": {"sources": [{"scan": 1, "page": "editor"}]},
                                            "elements": [save, draft]})
        self.write("step_plan.json", {"steps": [{**step, "status": "MATCH", "selected_key": "draftLink",
                                                 "element": draft, "scan": 1, "decisions": [{"key": "draftLink"}],
                                                 "rounds": [{"round": "prefilter",
                                                             "candidates": ["draftLink", "saveButton"]}]}]})
        self.finding = {"step": "1", "kind": "wrong element sharing words", "problem": "a footer link, not the "
                        "dialog's button", "fix": {"type": "choose", "key": "saveButton"}}

    def tearDown(self):
        mock.patch.stopall()
        self._tmp.cleanup()

    def write(self, name, data):
        (self.out / name).write_text(json.dumps(data), encoding="utf-8")

    def claude(self, prompt):
        return [self.finding], {"model": "stand-in", "prompt_tokens": 1, "output_tokens": 1, "seconds": 0}

    def test_a_fix_is_kept_verified_by_a_live_pass_and_shown(self):
        result = supervisor.check("locate", self.out, build="b1", asker=self.claude)
        self.assertEqual(len(result["applied"]), 1)
        (record,) = learning_store.records().values()
        self.assertEqual((record["status"], record["stage"], record["decider"], record["test"]),
                         ("provisional", "locate", "model", "Edit_record"))
        self.assertEqual(record["answer"], "a link 'Save draft' in contentinfo")
        self.assertEqual(record["corrected"], "button 'Save' in dialog 'Edit'")
        self.assertEqual(record["situation"]["candidates"], ["a link 'Save draft' in contentinfo",
                                                             "button 'Save' in dialog 'Edit'"])
        other = {"step": 7, "action": "Click", "description": "Click Save in the Edit dialog of the profile"}
        self.assertNotIn("CORRECTED EARLIER ANSWERS", locator_agent.build_decide_prompt(other, CANDIDATES))

        # A dry run, a failed run and a partial build prove nothing.
        for report in ({"robot": {"mode": "dry", "result": "PASS"}}, {"robot": {"mode": "live", "result": "FAIL"}},
                       {"robot": {"mode": "live", "result": "PASS"}, "partial": {"until_step": 1}}):
            self.assertEqual(orchestrator.verify_learned(self.out, report, "b2", "generated_test"), [])
        self.assertEqual(learning_store.records()[record["id"]]["status"], "provisional")

        report = {"robot": {"mode": "live", "result": "PASS"}}
        self.assertEqual(orchestrator.verify_learned(self.out, report, "b2", "generated_test"), [record["id"]])
        self.assertEqual(report["learning"], {"verified": [record["id"]]})
        self.assertEqual(learning_store.records()[record["id"]]["proof"]["build"], "b2")
        self.assertIn("right: button 'Save' in dialog 'Edit'", locator_agent.build_decide_prompt(other, CANDIDATES))

    def test_a_fix_no_longer_in_place_is_not_verified(self):
        supervisor.check("locate", self.out, build="b1", asker=self.claude)
        plan = json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))
        plan["steps"][0]["selected_key"] = "draftLink"          # made again without the fix
        plan["steps"][0]["element"] = {"tag": "a", "role": "link", "text": "Save draft",
                                       "section": {"role": "contentinfo"}}
        self.write("step_plan.json", plan)
        (self.out / "supervisor" / "locate.json").unlink()
        self.assertEqual(orchestrator.verify_learned(self.out, {"robot": {"mode": "live", "result": "PASS"}},
                                                     "b2", "generated_test"), [])

    def run_report(self, step_status, result, **entry):
        """A build report whose run entry is the framework-neutral one (RUN_ENTRY) with the step's result on it."""
        return {"run_result": {"mode": "live", "result": result, **entry},
                "steps": [{"step": 1, "label": "1", "run": step_status}]}

    def test_a_correction_is_verified_by_the_step_that_passed_not_by_the_whole_run(self):
        # The run failed later (another step), but this correction's step passed with it in place.
        report = self.run_report("PASS", "FAIL")
        supervisor.check("locate", self.out, build="b1", asker=self.claude)
        (record,) = learning_store.records().values()
        self.assertEqual(orchestrator.verify_learned(self.out, report, "b2", "generated_test"), [record["id"]])
        proof = learning_store.records()[record["id"]]["proof"]
        self.assertEqual((proof["step"], proof["step_result"], proof["result"]), ("1", "PASS", "FAIL"))

    def test_a_correction_whose_step_did_not_pass_stays_unverified_even_in_a_run_that_passed_other_steps(self):
        supervisor.check("locate", self.out, build="b1", asker=self.claude)
        (record,) = learning_store.records().values()
        for status in ("FAIL", "WARN", "NOT RUN", "NOT BUILT"):
            self.assertEqual(orchestrator.verify_learned(self.out, self.run_report(status, "FAIL"), "b2",
                                                         "generated_test"), [], status)
        # a run whose steps say nothing of this step's label
        report = {"run_result": {"mode": "live", "result": "FAIL"}, "steps": [{"step": 9, "label": "9", "run": "PASS"}]}
        self.assertEqual(orchestrator.verify_learned(self.out, report, "b2", "generated_test"), [])
        # a failing run with no step results proves nothing; a dry or errored run neither
        self.assertEqual(orchestrator.verify_learned(self.out, {"run_result": {"mode": "live", "result": "FAIL"}},
                                                     "b2", "generated_test"), [])
        self.assertEqual(orchestrator.verify_learned(self.out, self.run_report("PASS", "ERROR"), "b2",
                                                     "generated_test"), [])
        self.assertEqual(learning_store.records()[record["id"]]["status"], "provisional")

    def test_the_run_result_of_any_framework_is_read_through_run_entry(self):
        supervisor.check("locate", self.out, build="b1", asker=self.claude)
        (record,) = learning_store.records().values()
        report = {"run_result": {"mode": "live", "result": "PASS", "framework": "playwright-ts"},
                  "steps": [{"step": 1, "label": "1", "run": "PASS"}]}
        self.assertEqual(orchestrator.verify_learned(self.out, report, "b2", "generated_test"), [record["id"]])

    def test_verify_run_ties_each_correction_to_its_own_step(self):
        a = learning_store.record_correction("t", "1|x", "locate", {"step": "one"}, "a", "b")
        b = learning_store.record_correction("t", "2|x", "locate", {"step": "two"}, "a", "c")
        verified, why = learning_store.verify_run({a: "1", b: "3"}, {"1": "PASS", "2": "PASS", "3": "FAIL"},
                                                  {"build": "b9"})
        self.assertEqual(verified, [a])
        self.assertIn("step 3 did not pass", why[b])
        self.assertEqual(learning_store.records()[b]["status"], "provisional")
        self.assertEqual(learning_store.records()[a]["proof"], {"build": "b9", "step": "1", "step_result": "PASS"})

    def two_corrections(self):
        return (learning_store.record_correction("t", "1|x", "locate", {"step": "one"}, "a", "b"),
                learning_store.record_correction("t", "2|x", "locate", {"step": "two"}, "a", "c"))

    def test_a_pass_read_from_its_task_does_not_verify(self):
        a, b = self.two_corrections()
        verified, why = learning_store.verify_run({a: "1", b: "2"}, {"1": "PASS", "2": "PASS"}, {"build": "b9"},
                                                  inferred={"1"})
        self.assertEqual(verified, [b])
        self.assertIn("by inference", why[a])
        self.assertEqual(learning_store.records()[a]["status"], "provisional")

    def test_a_pass_followed_by_a_failing_step_does_not_verify(self):
        a, b = self.two_corrections()
        results = {"1": "PASS", "2": "FAIL", "3": "NOT RUN"}
        verified, why = learning_store.verify_run({a: "1"}, results, {"build": "b9"})
        self.assertEqual((verified, learning_store.records()[a]["status"]), ([], "provisional"))
        self.assertIn("step 2, the next step that ran, failed", why[a])
        # a later step that did not run is not the next one that ran; the last step has no next one
        verified, _ = learning_store.verify_run({a: "1", b: "2"}, {"1": "PASS", "2": "NOT BUILT", "3": "PASS"},
                                                {"build": "b9"})
        self.assertEqual(verified, [a])

    def test_a_genuine_pass_verifies_and_old_records_still_load(self):
        a, b = self.two_corrections()
        verified, _ = learning_store.verify_run({a: "1", b: "2"}, {"1": "PASS", "2": "PASS", "3": "PASS"},
                                                {"build": "b9"})
        self.assertEqual(verified, [a, b])
        # a record verified before this change (proof without any new field) loads and is shown as before
        old = {"id": "old1", "status": "verified", "proof": {"build": "b1", "step": "1", "step_result": "PASS"}}
        learning_store._append([old], None)
        self.assertEqual(learning_store.records()["old1"]["proof"]["step_result"], "PASS")

    def test_the_task_steps_settle_task_places_are_marked_inferred_and_the_run_report_carries_it(self):
        import playwright_runner
        import run_results
        results = [{"step": n, "keyword": f"K{n}", "status": "FAIL" if n == 3 else "NOT RUN", "message": "boom",
                    "at": "keyword"} for n in (1, 2, 3)]
        parts = [{"step": n, "task": "Flow", "keyword": "Flow" if n == 3 else None} for n in (1, 2, 3)]
        self.assertTrue(playwright_runner.settle_task(results, parts, "Flow", ["a", "b", "c"], "c"))
        self.assertEqual([bool(r.get("inferred")) for r in results], [True, True, False])
        report = {"steps": [{"step": n, "label": str(n)} for n in (1, 2, 3)],
                  "run_result": {"mode": "live", "result": "FAIL", "steps": results, "failure": None}}
        run_results.add_run_results(report)
        self.assertEqual([bool(s.get("run_inferred")) for s in report["steps"]], [True, True, False])

    def test_a_step_inside_a_task_whose_call_passed_is_proof(self):
        import run_results
        a, b = self.two_corrections()
        results = [{"step": 1, "status": "PASS", "message": "", "in": "Flow"},
                   {"step": 2, "status": "PASS", "message": "", "in": "Flow"},
                   {"step": 3, "status": "PASS", "message": ""}]          # the task's own call: it passed
        report = {"steps": [{"step": n, "label": str(n)} for n in (1, 2, 3)],
                  "run_result": {"mode": "live", "result": "PASS", "steps": results, "failure": None}}
        run_results.add_run_results(report)
        self.assertEqual([bool(s.get("run_inferred")) for s in report["steps"]], [False, False, False])
        inferred = {s["label"] for s in report["steps"] if s.get("run_inferred")}
        verified, _ = learning_store.verify_run({a: "1", b: "2"}, {"1": "PASS", "2": "PASS", "3": "PASS"},
                                                {"build": "b9"}, inferred=inferred)
        self.assertEqual(verified, [a, b])

    def test_an_undone_fix_is_rejected(self):
        supervisor.check("locate", self.out, build="b1", asker=self.claude)
        supervisor.undo(self.out, "1")
        (record,) = learning_store.records().values()
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(orchestrator.verify_learned(self.out, {"robot": {"mode": "live", "result": "PASS"}},
                                                     "b2", "generated_test"), [])

    def no_scope_undo(self, *more):
        """supervisor.py --out <test> --undo 1 run by a person: no QE_LEARNING_APP / QE_LEARNING_PROJECT set."""
        with mock.patch.dict(os.environ):
            os.environ.pop(learning_store.APP_ENV, None)
            os.environ.pop(learning_store.PROJECT_ENV, None)
            printed = io.StringIO()
            with mock.patch("sys.stdout", printed):
                self.assertEqual(supervisor.main(["--out", str(self.out), "--undo", "1", *more]), 0)
        return printed.getvalue()

    def build_report(self, app):
        """The test's report as a build of app started outside the portal saves it (orchestrator.run_test; its
        stages stopped at once: only what the build keeps of itself is written)."""
        case = Path(self._tmp.name) / "Edit_record.json"
        case.write_text(json.dumps({"objective": "o", "steps": [{"step": 1, "action": "Open the page"}]}),
                        encoding="utf-8")
        args = mock.MagicMock(start_at="expand", run="none", suite="generated_test", fresh=False, stop_after=None,
                              framework=app, framework_targets="robot")
        with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"}), \
                mock.patch.object(orchestrator, "run_stages", side_effect=orchestrator.StageError("stopped")), \
                mock.patch.object(orchestrator, "build_partial", lambda *a, **k: None), \
                mock.patch.object(orchestrator, "engine_test", lambda *a, **k: self.out / "suite.robot"), \
                mock.patch("sys.stdout", io.StringIO()):
            os.environ.pop(learning_store.PROJECT_ENV, None)
            orchestrator.run_test(case, self.out, lambda source: ([], Path(self._tmp.name) / "crawl"), args)

    def verified_fix(self, app=APP):
        """The supervisor's fix of step 1, written by a build of app (no project) and verified by its passing run."""
        with mock.patch.dict(os.environ, {learning_store.APP_ENV: app, learning_store.PROJECT_ENV: ""}):
            supervisor.check("locate", self.out, build="b1", asker=self.claude)
        (rid,) = [rid for rid, r in learning_store.records().items() if r.get("app") == app]
        self.assertEqual(learning_store.verify([rid], {"build": "b1"}, app=app, project=""), [rid])
        return rid

    def test_a_hand_run_undo_rejects_in_the_application_the_build_kept(self):
        """Review of NEW-322: the undo is run by a person with no QE_LEARNING_* set, so it looked in the no-scope
        record only and the undone fix stayed shown to the build's application. It now reads the scope the build kept
        in its report (build_common.learning_scope) and never touches another application's record."""
        import build_common
        mine = self.verified_fix()
        other = learning_store.record_fix("Edit_record", supervisor.fix_id(self.finding), "locate", {"step": "x"},
                                          "a", "b", app="Bank", project="")
        learning_store.verify([other], {"build": "b0"}, app="Bank", project="")
        self.assertNotEqual(mine, other)
        self.build_report(APP)
        self.assertEqual(build_common.kept_learning_scope(self.out), {"app": APP, "project": ""})
        printed = self.no_scope_undo()
        self.assertNotIn("no learned correction", printed)
        known = learning_store.records()
        self.assertEqual((known[mine]["status"], known[other]["status"]), ("rejected", "verified"))
        self.assertEqual(learning_store.app_records(APP, project=""), [], "no longer shown to its application")
        self.assertEqual([r["id"] for r in learning_store.app_records("Bank", project="")], [other],
                         "another application's record of the same test and fix is untouched")

    def test_an_undo_of_outputs_that_kept_no_scope_says_so_unless_the_application_is_named(self):
        mine = self.verified_fix()
        before = (Path(self._tmp.name) / "learning" / learning_store.FILE).read_text(encoding="utf-8")
        printed = self.no_scope_undo()
        self.assertIn("no learned correction of these fixes in application '(none)' of project '(none)': the "
                      "learning store is unchanged (the build of these outputs kept none: name it with --app)", printed)
        self.assertEqual((Path(self._tmp.name) / "learning" / learning_store.FILE).read_text(encoding="utf-8"),
                         before, "nothing changed")
        printed = self.no_scope_undo("--app", APP)
        self.assertNotIn("no learned correction", printed)
        self.assertEqual(learning_store.records()[mine]["status"], "rejected")

    def test_the_build_keeps_its_scope_through_the_helpers_its_stages_use(self):
        import build_common
        build = {"args": SimpleNamespace(framework=" Shop "), "logs": self.out, "out": self.out}
        with mock.patch.dict(os.environ, {learning_store.PROJECT_ENV: "alpha"}):
            env = build_common.usage_env(build, "locate")
            self.assertEqual(build_common.learning_scope(build), {"app": env[learning_store.APP_ENV],
                                                                  "project": env[learning_store.PROJECT_ENV]})
            self.assertEqual(build_common.learning_scope(build), {"app": "Shop", "project": "alpha"})
        self.assertIsNone(build_common.kept_learning_scope(self.out), "no report: none kept")

    def test_the_build_passes_the_test_name_to_its_stages(self):
        env = orchestrator.usage_env({"logs": self.out, "out": self.out, "build": "b"}, "locate")
        self.assertEqual(env[learning_store.TEST_ENV], "Edit_record")


class Meaning(unittest.TestCase):
    """ARC-54 (a): similar steps are found by meaning beside the words they share; an embedding model that is not
    there leaves the words alone, with one log line. The embedding call is faked (no model is asked)."""

    # Two steps that share no word and mean the same; one that shares a word and means another thing.
    AXES = {"Click Save in the Edit dialog": [1.0, 0.0], "Press the Submit button": [0.96, 0.28],
            "Open the Settings menu": [0.0, 1.0]}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "learning"
        mock.patch.dict(os.environ, {learning_store.DIR_ENV: str(self.dir), learning_store.APP_ENV: APP}).start()
        mock.patch.multiple(learning_store, LEARNING="on", HOLD_OUT_TEST=False, MEANING="on", MIN_SIMILARITY=0.25,
                            MIN_MEANING=0.7, MEANING_WEIGHT=0.5, MAX_EXAMPLES=3).start()
        mock.patch.dict(learning_store._embed_state, {"down_until": 0.0, "logged": False}).start()
        mock.patch("model_backend.embed_model", return_value="fake-embed").start()
        self.asked = []
        mock.patch.object(learning_store, "_post_embed", side_effect=self.fake_embed).start()
        for text in ("Click Save in the Edit dialog", "Open the Settings menu"):
            rid = learning_store.record_correction("t1", text, "locate", {"step": text}, "wrong", "right " + text)
            learning_store.verify([rid], {"build": "b"})

    def tearDown(self):
        mock.patch.stopall()
        self._tmp.cleanup()

    def fake_embed(self, texts):
        self.asked.append(list(texts))
        return [self.AXES[t] for t in texts]

    def test_a_step_with_the_same_meaning_and_no_shared_word_is_found(self):
        found = learning_store.examples("locate", "Press the Submit button")
        self.assertEqual([r["situation"]["step"] for r in found], ["Click Save in the Edit dialog"])
        with mock.patch.object(learning_store, "MEANING", "off"):
            self.assertEqual(learning_store.examples("locate", "Press the Submit button"), [], "words alone: none")

    def test_a_vector_is_computed_once_and_kept_beside_the_store(self):
        learning_store.examples("locate", "Press the Submit button")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(self.asked[0]), 3)
        self.assertTrue((self.dir / learning_store.VECTORS_FILE).is_file())
        learning_store.examples("locate", "Press the Submit button")
        self.assertEqual(len(self.asked), 1, "every vector came from the file")
        learning_store._vector_read.clear()      # a new process: read from the file again
        learning_store.examples("locate", "Press the Submit button")
        self.assertEqual(len(self.asked), 1)

    def test_meaning_and_words_are_combined(self):
        # A word-sharing step ranks by both scores: the one sharing words and meaning comes first.
        self.AXES["Click Save in the dialog"] = [0.99, 0.1]
        found = learning_store.examples("locate", "Click Save in the dialog")
        self.assertEqual(found[0]["situation"]["step"], "Click Save in the Edit dialog")

    def test_no_embedding_model_leaves_the_words_with_one_log_line(self):
        import io
        from contextlib import redirect_stderr
        with mock.patch.object(learning_store, "_post_embed", side_effect=OSError("connection refused")) as call:
            log = io.StringIO()
            with redirect_stderr(log):
                found = learning_store.examples("locate", "Click Save in the Edit dialog")
                again = learning_store.examples("locate", "Click Save in the dialog")
        self.assertEqual([r["situation"]["step"] for r in found], ["Click Save in the Edit dialog"], "word overlap")
        self.assertEqual(len(again), 1)
        self.assertEqual(call.call_count, 1, "a server that did not answer is not asked again at once")
        self.assertEqual(len([line for line in log.getvalue().splitlines() if "learning" in line]), 1)

    def test_a_secret_in_a_step_is_neither_sent_to_the_model_nor_kept_in_the_vector_file(self):
        secret = "Zq-Secret-91"
        text = f"Type {secret} into the code box"
        sent = []
        mock.patch.object(learning_store, "_post_embed",
                          side_effect=lambda texts: sent.append(list(texts)) or [[1.0, 0.0] for _ in texts]).start()
        with mock.patch.dict(secret_values.SECRETS, {"login.code": secret}):
            rid = learning_store.record_correction("t1", "x", "locate", {"step": text}, "wrong", "right")
            learning_store.verify([rid], {"build": "b"})
            learning_store.examples("locate", f"Enter {secret} in the code field")
        self.assertTrue(sent)
        self.assertNotIn(secret, json.dumps(sent))
        self.assertNotIn(secret, (self.dir / learning_store.VECTORS_FILE).read_text(encoding="utf-8"))

    def test_the_embedding_call_is_the_shared_one_under_the_local_breaker(self):
        import model_backend
        mock.patch.stopall()
        calls = []

        class Reply:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"embeddings": [[1.0, 0.0]]}

        def fake_post(url, json=None, timeout=None):
            calls.append((url, json))
            return Reply()

        with mock.patch("requests.post", fake_post), mock.patch.object(model_backend.BREAKER, "before") as before:
            self.assertEqual(learning_store._post_embed(["a"]), [[1.0, 0.0]])
        self.assertTrue(calls[0][0].endswith("/api/embed"))
        self.assertEqual(calls[0][1]["input"], ["a"])
        before.assert_called_once()

    def test_an_answer_that_is_not_vectors_is_no_embedding(self):
        mock.patch.object(learning_store, "_post_embed", return_value=[[]]).start()
        found = learning_store.examples("locate", "Press the Submit button")
        self.assertEqual(found, [])


NL = chr(10)


class RenameVerifiedInARealBuild(unittest.TestCase):
    """ARC-54 (review): a person's rename is verified through the build's own path (orchestrator.verify_learned with a
    report whose steps are numbered): the step comment is turned into the step's label, and the rename is in place
    when the published file carries the new name."""

    GENERATED = ("export class Home {" + NL + "  async saveForm() {" + NL + "    // Click the Save button" + NL +
                 "    await this.page.click(x);" + NL + "  }" + NL + "}" + NL)
    RELATIVE = "pages/methods/Home.ts"

    def setUp(self):
        FromTheSupervisor.setUp(self)
        self.root = Path(self._tmp.name) / "Apps" / "app"
        (self.root / "pages" / "methods").mkdir(parents=True)
        self.write("generated_test.parts.json", {"keywords": [], "steps": [
            {"step": 1, "ops": [{"op": "comment", "args": [{"text": "Click the Save button"}]}]}]})
        from publish_paths import framework_map
        edited = self.GENERATED.replace("saveForm", "submitForm")
        (self.root / self.RELATIVE).write_text(edited, encoding="utf-8")
        learning_store.record_hand_edits("Edit_record", self.RELATIVE, self.GENERATED, edited, comment="// ",
                                         declaration=framework_map("playwright-ts")["declaration"])
        (self.rid, self.record), = learning_store.records().items()

    tearDown = FromTheSupervisor.tearDown
    write = FromTheSupervisor.write

    def report(self, status="PASS"):
        return {"run_result": {"mode": "live", "result": status}, "steps": [{"step": 1, "label": "1", "run": status}]}

    def test_the_rename_is_verified_by_its_step_passing_and_then_shown_to_the_naming_stage(self):
        self.assertEqual(orchestrator.verify_learned(self.out, self.report(), "b2", "generated_test",
                                                     published=self.root), [self.rid])
        proof = learning_store.records()[self.rid]["proof"]
        self.assertEqual((proof["step"], proof["step_result"]), ("1", "PASS"))
        block = learning_store.prompt_block("plan", [{"description": "Click the Save button"}])
        self.assertIn("Submit Form", block)

    def test_a_step_that_failed_or_a_file_without_the_new_name_does_not_verify_it(self):
        self.assertEqual(orchestrator.verify_learned(self.out, self.report("FAIL"), "b2", "generated_test",
                                                     published=self.root), [])
        (self.root / self.RELATIVE).write_text(self.GENERATED, encoding="utf-8")       # the person undid the rename
        self.assertEqual(orchestrator.verify_learned(self.out, self.report(), "b2", "generated_test",
                                                     published=self.root), [])
        self.assertEqual(orchestrator.verify_learned(self.out, self.report(), "b2", "generated_test"), [])
        self.assertEqual(learning_store.records()[self.rid]["status"], "provisional")


if __name__ == "__main__":
    unittest.main()
