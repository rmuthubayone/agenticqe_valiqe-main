"""
Secrets never reach Claude (review finding SEC-69): model_backend.claude_generate, the one way every agent asks
Claude, sends the prompt through secret_values.mask_prompt and puts the values back in the answer. One misuse
test per way a secret gets into a prompt: a test step's data (plan, locator), a data record's secret column, a known
credential, a run's QE_SECRET_* value, a "password: value" line (triage) and a quoted value in a step's words.
NEW-169: the one rule (secret_values.known_values) - a step's value is secret because the step types it into a
password-type field (its element), never because the step's words sound secret.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_TESTS = str(Path(__file__).resolve().parent)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

from test_model_backend import ConfigFile, FakeCli, claude_reply  # noqa: E402

import model_backend  # noqa: E402
import secret_values  # noqa: E402


class SentToClaude(ConfigFile):

    CONFIG = {"claude": {"command": sys.executable, "timeout_s": 30}}

    def setUp(self):
        super().setUp()
        self.addCleanup(secret_values.SECRETS.clear)
        self.addCleanup(secret_values.PROMPT_VALUES.clear)

    def ask(self, prompt, answer=None, activity="plan"):
        cli = FakeCli(claude_reply(answer or {"ok": True}))
        result = model_backend.claude_generate(prompt, {"type": "object"}, activity, run=cli)
        return cli.calls[0][1]["input"], result

    def test_a_plans_step_data(self):
        steps = {"steps": [{"step": 2, "description": "Enter the password", "data": "Hunter-22x",
                            "element": {"key": "accessInput", "type": "password", "text": "Password"}},
                           {"step": 3, "description": "Enter the city", "data": "Oslo"}]}
        sent, result = self.ask("PLAN THESE\n" + json.dumps(steps, indent=4),
                                answer={"steps": [{"step": 2, "data": "[SECRET_1]"}]})
        self.assertNotIn("Hunter-22x", sent)
        self.assertIn("Oslo", sent, "other data is sent as it was")
        self.assertIn("Enter the password", sent, "the step's words are kept")
        self.assertEqual(json.loads(result["response"])["steps"][0]["data"], "Hunter-22x",
                         "the answer that repeats the value gets the real one back")

    def test_a_quoted_value_in_a_steps_words(self):
        # the step types it into a password-type field: secret though no data field or column holds it (NEW-169)
        steps = [{"description": 'Type the PIN "48213" in "PIN" and press Enter', "capability": "Enter PIN",
                  "element": {"key": "pinInput", "attributes": {"type": "password"}, "accessible_name": "PIN"}}]
        sent, _ = self.ask("LOCATE\n" + json.dumps(steps), activity="locator")
        self.assertNotIn("48213", sent)
        self.assertIn('\\"PIN\\"', sent, "the quoted name of the field is no typed value")
        # once a stage found the step types into that field, a later plain-text prompt hides it too
        secret_values.remember_step_secrets(steps[0], steps[0]["element"])
        sent, _ = self.ask("Step 4: type the PIN '48213' in the box", activity="locator")
        self.assertNotIn("48213", sent)

    def test_a_step_whose_field_is_not_known_yet(self):
        # SEC-69 kept: a prompt built before any stage tied the step to its field (the route's own chooser) still
        # hides a password written in the step - its data and a quoted value in its words, and a plain line about one
        steps = {"steps": [{"step": 2, "description": "Enter the password", "data": "Hunter-22x"},
                           {"step": 3, "description": 'Type the PIN "48213" and press Enter'},
                           {"step": 4, "description": "Enter the city", "data": "Oslo"}]}
        sent, _ = self.ask("ROUTE\n" + json.dumps(steps, indent=4), activity="locator")
        self.assertNotIn("Hunter-22x", sent)
        self.assertNotIn("48213", sent)
        self.assertIn("Oslo", sent)
        sent, _ = self.ask("Step 5: type the PIN '73519' in the box", activity="locator")
        self.assertNotIn("73519", sent)

    def test_a_secret_sounding_word_is_no_secret(self):
        # NEW-169: no value is picked by a step's words - a checked notice that names a passcode is sent as written
        steps = [{"description": 'Verify "Passcode sent" is shown', "capability": "Check passcode notice",
                  "expected_value": "Passcode sent", "element": {"key": "notice", "type": ""}},
                 {"description": "Check the password is shown as dots"}]
        sent, _ = self.ask("CHECK\n" + json.dumps(steps), activity="locator")
        self.assertIn("Passcode sent", sent)
        self.assertIn("shown as dots", sent)

    def test_a_secret_column_of_test_data(self):
        sent, _ = self.ask('DATA\n{"Card Number": "4111111111111111", "API_KEY": "k-12345", "City": "Oslo"}')
        self.assertNotIn("4111111111111111", sent)
        self.assertNotIn("k-12345", sent)
        self.assertIn("Oslo", sent)

    def test_a_known_credential_and_a_runs_secret(self):
        secret_values.remember("shop.password", "S3cret-Value")
        with mock.patch.dict(os.environ, {"QE_SECRET_PASSWORD": "env-pass-99"}):
            sent, _ = self.ask("The page showed S3cret-Value and env-pass-99 in its header")
        self.assertNotIn("S3cret-Value", sent)
        self.assertNotIn("env-pass-99", sent)

    def test_a_password_said_in_a_log_line(self):
        sent, _ = self.ask("login failed: password=topsecret9 for user ann; api_key: abc-777", activity="triage")
        self.assertNotIn("topsecret9", sent)
        self.assertNotIn("abc-777", sent)
        self.assertIn("ann", sent)

    def test_a_restored_value_is_masked_in_a_later_prompt_under_a_neutral_key(self):
        steps = {"steps": [{"step": 2, "description": "Enter the password", "data": "Hunter-22x",
                            "element": {"key": "accessInput", "type": "password"}}]}
        self.ask("PLAN THESE\n" + json.dumps(steps, indent=4), answer={"steps": [{"step": 2, "data": "[SECRET_1]"}]})
        sent, _ = self.ask("DATA\n" + json.dumps({"note": "Hunter-22x", "City": "Oslo"}, indent=4))
        self.assertNotIn("Hunter-22x", sent)
        self.assertIn("Oslo", sent)

    def test_a_value_inside_a_longer_word_is_left(self):
        secret_values.remember_prompt_value("pass1")
        sent, _ = self.ask("bypass1x stays; pass1 goes")
        self.assertIn("bypass1x", sent)
        self.assertNotIn(" pass1 ", sent)


if __name__ == "__main__":
    unittest.main()
