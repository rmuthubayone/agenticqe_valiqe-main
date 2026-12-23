"""
The one secret rule (review finding SEC-91): secret_values.is_secret_field with secret_words.json's words decides
which data fields are secret for every generator, runtime, report and model prompt. Each way a field's secrecy is
decided is checked against it: the Robot generator and its data record, the TypeScript / JavaScript execution
report, the Python runtime, the supervisor's prompts, the portal and the Scenario Builder.
"""

import contextlib
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AGENT = Path(__file__).resolve().parent.parent
_SRC = str(AGENT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import secret_values  # noqa: E402

SUPPORT = AGENT / "src" / "script_support"
SECRETS = ["Password", "user_password", "loginPassword", "Client Secret", "AccessToken", "API Key", "api-key",
           "API_KEY", "apikey", "PIN", "PinCode", "CVV", "cvc", "Security Code", "CardNumber", "pwd", "Passcode",
           "OTP", "OTPCode", "one time otp", "SSN", "Social Security Number", "Password1", "Passwords"]
PLAIN = ["Passenger Name", "Passport Number", "Bypass Code", "Username", "Spinner", "Pinned", "Compass", "Tokyo",
         "SHIPPING_METHOD", "EMAIL", "Holder Name", "Expiry", "Click the Gift Card tile", ""]


def node_rule(names):
    """{name: isSecret(name)} of the JavaScript execution report (node), None without node."""
    script = ("const r = require(process.argv[1]); const names = JSON.parse(process.argv[2]);"
              "console.log(JSON.stringify(names.map((n) => r.isSecret(n))));")
    try:
        out = subprocess.run(["node", "-e", script, str(SUPPORT / "js" / "executionReport.js"), json.dumps(names)],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode:
        raise AssertionError(out.stderr)
    return dict(zip(names, json.loads(out.stdout)))


def literal_words(path, form):
    """The SECRET_WORDS list a runtime source file keeps (its one line)."""
    found = re.search(form, path.read_text(encoding="utf-8"), re.M)
    assert found, path
    return json.loads(found.group(1))


class TheRule(unittest.TestCase):

    def test_whole_words_any_spelling(self):
        for name in SECRETS:
            self.assertTrue(secret_values.is_secret_field(name), name)
        for name in PLAIN:
            self.assertFalse(secret_values.is_secret_field(name), name)

    def test_a_config_adds_its_own_words(self):
        self.assertFalse(secret_values.is_secret_field("Mother Maiden Name"))
        try:
            secret_values.load_config({"words": {"secret_fields": ["maiden name"]}})
            self.assertTrue(secret_values.is_secret_field("MotherMaidenName"))
            self.assertIn("maiden name", secret_values.secret_words())
        finally:
            secret_values.ADDED_WORDS.clear()
        self.assertFalse(secret_values.is_secret_field("Mother Maiden Name"))


class EveryWayIn(unittest.TestCase):
    """Each place that decides a field is secret gives the shared rule's answer."""

    def test_runtime_copies_keep_the_same_words(self):
        words = secret_values.secret_words()
        self.assertEqual(literal_words(SUPPORT / "ts" / "executionReport.ts", r"^const SECRET_WORDS = (\[.*\]);$"), words)
        self.assertEqual(literal_words(SUPPORT / "js" / "executionReport.js", r"^const SECRET_WORDS = (\[.*\]);$"), words)
        self.assertEqual(literal_words(SUPPORT / "web_common.py", r"^SECRET_WORDS = (\[.*\])$"), words)

    def test_the_published_runtime_carries_the_projects_words(self):
        import script_language
        try:
            secret_values.add_secret_words(["maiden name"])
            for framework, path, form in (("playwright-ts", "support/executionReport.ts", r"^const SECRET_WORDS = (\[.*\]);$"),
                                          ("playwright-js", "support/executionReport.js", r"^const SECRET_WORDS = (\[.*\]);$"),
                                          ("playwright-py", "web_common.py", r"^SECRET_WORDS = (\[.*\])$")):
                amap = script_language.load_map(framework) if hasattr(script_language, "load_map") else None
                if amap is None:
                    amap = json.loads((AGENT / "src" / "framework_maps" / f"{framework}.json").read_text(encoding="utf-8"))
                files = script_language.runtime_files(amap)
                found = re.search(form, files[path], re.M)
                self.assertIsNotNone(found, framework)
                self.assertIn("maiden name", json.loads(found.group(1)), framework)
                self.assertIn("SETTLE_SCRIPT", files[[f for f in files if "basePage" in f or f == "support.py"][0]])
        finally:
            secret_values.ADDED_WORDS.clear()

    def test_python_generators_and_prompts(self):
        import publish_engine
        import supervisor
        for name in SECRETS + PLAIN:
            expected = secret_values.is_secret_field(name)
            self.assertEqual(publish_engine.secret_column(name), expected, name)
            # a data column the supervisor hides by the same rule (NEW-142: columns, never a step's words)
            self.assertEqual("column value" in supervisor.secret_values([], {name: "column value"}), expected, name)

    def test_python_runtime(self):
        sys.path.insert(0, str(SUPPORT))
        try:
            web_common = importlib.import_module("web_common")
        finally:
            sys.path.remove(str(SUPPORT))
        for name in SECRETS + PLAIN:
            self.assertEqual(web_common.is_secret(name), secret_values.is_secret_field(name), name)

    def test_javascript_report(self):
        found = node_rule(SECRETS + PLAIN)
        if found is None:
            self.skipTest("node is not installed")
        for name in SECRETS + PLAIN:
            self.assertEqual(found[name], secret_values.is_secret_field(name), name)

    def test_portal_and_scenario_builder(self):
        sys.path.insert(0, str(AGENT / "intelligence"))
        try:
            from qeip import schema
            from e2e import secret_columns
        finally:
            sys.path.remove(str(AGENT / "intelligence"))
        for name in SECRETS + PLAIN:
            expected = secret_values.is_secret_field(name)
            self.assertEqual(bool(schema.SECRET_KEY.search(name)), expected, name)
            self.assertEqual(secret_columns.is_secret(name), expected, name)
        self.assertEqual(secret_columns.SECRET_WORDS.pattern, secret_values.secret_pattern())

    def test_triage_messages(self):
        """The triage agent masks "<secret word>: value" by the shared rule (it kept its own list)."""
        sys.path.insert(0, str(AGENT / "intelligence"))
        try:
            from qeip import triage_agent
        finally:
            sys.path.remove(str(AGENT / "intelligence"))
        for text, value in (("logon failed: password=hunter22 for user x", "hunter22"), ("OTP: 482913 expired", "482913"),
                            ("cvv = '7741' refused", "7741"), ("Client Secret is cs-991 for app", "cs-991"),
                            ("api key: ak_1234", "ak_1234"), ("CardNumber=4111111111111111", "4111111111111111")):
            masked = triage_agent.mask(text)
            self.assertNotIn(value, masked, text)
            self.assertIn("***", masked, text)
        for text in ("status: 200 for user: ann", "Order is 4711", "Passport Number: X1234"):
            self.assertEqual(triage_agent.mask(text), text)

    def test_replay_settings(self):
        """A replay's recorded settings hide every secret-named variable by the shared rule (it kept its own list)."""
        import replay_builds
        env = {"QE_SECRET_PASSWORD": "v1", "ANTHROPIC_API_KEY": "v2", "QE_OTP_SEED": "v3", "QE_CARD_NUMBER": "v4",
               "CLAUDE_ACCESS_TOKEN": "v5", "OLLAMA_KEY": "v6", "QE_TIMEOUT_MS": "500", "OLLAMA_HOST": "loopback"}
        named = replay_builds.settings_of(False, None, None, {}, env=env)["environment"]
        for name in ("QE_SECRET_PASSWORD", "ANTHROPIC_API_KEY", "QE_OTP_SEED", "QE_CARD_NUMBER", "CLAUDE_ACCESS_TOKEN",
                     "OLLAMA_KEY"):
            self.assertEqual(named[name], "(set)", name)
        self.assertEqual((named["QE_TIMEOUT_MS"], named["OLLAMA_HOST"]), ("500", "loopback"))


class Misuse(unittest.TestCase):
    """Fields the older rules missed are hidden through each way in."""

    def test_an_api_key_column_is_read_with_logging_off_and_kept_as_a_digest(self):
        import publish_engine as pe
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        folder = Path(tempfile.mkdtemp())
        try:
            model = json.loads(json.dumps(sign_in_model("a")).replace('"PASSWORD"', '"API_KEY"'))
            (folder / "generated" / "a").mkdir(parents=True)
            (folder / "generated" / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            pe.publish("shop", "Shop", folder / "generated", folder / "Apps", "generated_test", ["robot"])
            test = (folder / "Apps" / "shop" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")
            self.assertLess(test.index("Set Log Level    NONE"), test.index("Get Data    Api Key"))
            self.assertLess(test.index("Get Data    Api Key"), test.index("Set Log Level    ${log_level}"))
            record = json.loads((folder / "Apps" / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
            # NEW-320: the value is left out of the data file, so the record keeps no value and no digest of it
            self.assertEqual(record["Data/a.xlsx"]["written"]["Api Key"], "")
            self.assertTrue(model["data"]["API_KEY"])
            self.assertNotIn(model["data"]["API_KEY"], json.dumps(record))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_card_codes_are_digests_in_the_data_record(self):
        import publish_engine as pe
        kept = pe.recorded_values({"CVV": "123", "Card Number": "4111111111111111", "OTP": "654321", "City": "Oslo"})
        for column in ("CVV", "Card Number", "OTP"):
            self.assertTrue(kept[column].startswith(pe.SECRET_DIGEST), column)
        self.assertEqual(kept["City"], "Oslo")

    def test_the_javascript_report_masks_an_otp(self):
        script = ("const r = require(process.argv[1]); console.log(JSON.stringify([r.mask('OTP', '654321'),"
                  " r.mask('Passenger', 'Ann Lee')]));")
        try:
            out = subprocess.run(["node", "-e", script, str(SUPPORT / "js" / "executionReport.js")],
                                 capture_output=True, text=True, timeout=60)
        except OSError:
            self.skipTest("node is not installed")
        self.assertEqual(out.returncode, 0, out.stderr)
        otp, passenger = json.loads(out.stdout)
        self.assertEqual(otp[1], True)
        self.assertNotIn("654321", otp[0])
        self.assertEqual(passenger, ["Ann Lee", False], "'pass' inside a word is not a secret")

    def test_the_python_runtime_masks_a_secret_column_in_what_it_prints(self):
        folder = Path(tempfile.mkdtemp())
        try:
            app = folder / "Apps" / "shop" / "playwright-py"
            app.mkdir(parents=True)
            (folder / "Apps" / "shop" / "Data").mkdir()
            (folder / "Apps" / "shop" / "Data" / "t.json").write_text(
                json.dumps({"Data": [{"API Key": "k-998877", "City": "Oslo"}]}), encoding="utf-8")
            shutil.copy(SUPPORT / "web_common.py", app / "web_common.py")
            probe = ("import web_common as w\n"
                     "row = w.data('t')\n"
                     "try:\n"
                     "    w.should_be(lambda: row['API Key'], 'other', 'Key')\n"
                     "except AssertionError as error:\n"
                     "    print(error)\n"
                     "print(w.masked('header k-998877 and Oslo'))\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("QE_")}
            env.update(QE_TIMEOUT_MS="50", QE_SECRET_TOKEN="env-secret-55", PYTHONIOENCODING="utf-8")
            probe += "print(w.masked('sent env-secret-55'))\n"
            out = subprocess.run([sys.executable, "-c", probe], cwd=app, capture_output=True, text=True, env=env,
                                 timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn("k-998877", out.stdout)
            self.assertNotIn("env-secret-55", out.stdout)
            self.assertIn("Oslo", out.stdout)
            self.assertIn("********", out.stdout)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class OneValueRule(unittest.TestCase):
    """NEW-169 / NEW-180: one rule for which values are secret (secret_values.known_values) - secrets files, secret
    columns, and what a step types into a password-type field, also when written in the step's words - read by
    every model prompt, the supervisor and the learning store; a value is hidden where it stands whole, judged on
    its own first and last characters. Never a value picked because a step's words sound secret."""

    TYPED = {"step": 3, "description": 'Enter "Zq!7-ab" in the "Access" field', "action_type": "INPUT",
             "element": {"key": "accessInput", "tag": "input", "type": "password", "text": "Access"}}
    NOTICE = {"step": 4, "description": 'Verify "Passcode sent" is shown', "expected_value": "Passcode sent",
              "capability": "Check the passcode notice", "element": {"key": "notice", "tag": "div", "type": ""}}

    def setUp(self):
        saved = (dict(secret_values.SECRETS), set(secret_values.PROMPT_VALUES))
        secret_values.SECRETS.clear()
        secret_values.PROMPT_VALUES.clear()
        self.addCleanup(lambda: (secret_values.SECRETS.clear(), secret_values.SECRETS.update(saved[0]),
                                 secret_values.PROMPT_VALUES.clear(), secret_values.PROMPT_VALUES.update(saved[1])))
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in [k for k in os.environ if k.startswith("QE_SECRET_")]:
            os.environ.pop(name)

    def test_a_secret_written_in_a_step_typed_into_a_password_field_is_hidden_every_way_in(self):
        import learning_store
        import supervisor
        # the model prompt
        sent, hidden = secret_values.mask_prompt("STEPS\n" + json.dumps([self.TYPED, self.NOTICE]))
        self.assertNotIn("Zq!7-ab", sent)
        self.assertIn("Passcode sent", sent)
        self.assertIn('\\"Access\\"', sent, "the quoted name of the field is shown")
        self.assertEqual(set(hidden.values()), {"Zq!7-ab"})
        # the supervisor's prompt
        secrets = supervisor.secret_values([self.TYPED, self.NOTICE])
        self.assertEqual(secrets, {"Zq!7-ab"})
        self.assertEqual(supervisor.redact("step 3 typed Zq!7-ab; step 4 saw Passcode sent", secrets),
                         "step 3 typed <secret>; step 4 saw Passcode sent")
        # the learning store: a record holding the step is hidden by the same rule, no caller's values needed
        record = learning_store.hidden({"situation": {"step": self.TYPED["description"], "was": self.TYPED},
                                        "answer": "typed Zq!7-ab"})
        self.assertNotIn("Zq!7-ab", json.dumps(record))

    def test_a_secret_sounding_word_that_is_no_secret_is_shown_every_way_in(self):
        import learning_store
        import supervisor
        words = [{"description": "Enter the passcode Ready-42 in the reference box", "data": "Ready-42",
                  "element": {"key": "ref", "type": "text"}}, self.NOTICE]
        sent, _ = secret_values.mask_prompt("STEPS\n" + json.dumps(words))
        self.assertIn("Ready-42", sent)
        self.assertIn("Passcode sent", sent)
        self.assertEqual(supervisor.secret_values(words), set())
        record = learning_store.hidden({"situation": {"step": words[0]}, "answer": "Passcode sent"})
        self.assertIn("Passcode sent", json.dumps(record))
        self.assertIn("Ready-42", json.dumps(record))

    def test_a_step_bound_to_a_password_field_hides_its_value_in_a_later_plain_prompt(self):
        import stages_identify
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            paths = {"bound": folder / "bound.json", "merged": folder / "merged.json",
                     "expanded": folder / "expanded.json"}
            paths["merged"].write_text(json.dumps({"elements": [
                {"key": "accessInput", "tag": "input", "attributes": {"type": "password"},
                 "occurrences": [{"scan": 1, "key": "k7"}]}]}), encoding="utf-8")
            paths["expanded"].write_text(json.dumps({"steps": [
                {"step": 3, "description": 'Enter "Zq!7-ab" in the access field'}]}), encoding="utf-8")
            context = {"report": {"crawl_bindings": [{"step": 3, "scan": "s1", "key": "k7"}]}, "paths": paths,
                       "scans": ["s1"]}
            with contextlib.redirect_stdout(io.StringIO()):
                stages_identify.bind_crawled_elements(context)
        sent, _ = secret_values.mask_prompt("Plan: step 3 types Zq!7-ab into the access field")
        self.assertNotIn("Zq!7-ab", sent)

    def test_a_whole_value_is_judged_on_its_own_ends(self):
        import supervisor
        # NEW-180: a punctuation end needs no boundary; a letter or digit end must not run on into a longer word
        self.assertEqual(secret_values.mask_whole("p@ss!x, p@ss! and xp@ss!", {"p@ss!"}),
                         "<secret>x, <secret> and xp@ss!")
        self.assertEqual(secret_values.mask_whole("Pass12 Pass1 aPass1", {"Pass1"}), "Pass12 <secret> aPass1")
        self.assertEqual(supervisor.redact("a!tok9 and !tok9z", {"!tok9"}), "a<secret> and !tok9z")
        secret_values.remember_prompt_value("p@ss!")
        sent, _ = secret_values.mask_prompt("value p@ss!x was shown")
        self.assertNotIn("p@ss!", sent)


if __name__ == "__main__":
    unittest.main()
