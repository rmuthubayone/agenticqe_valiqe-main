"""NEW-313: a number secret (a PIN) is hidden where it stands alone, never inside a longer number: a run's result
file kept its timestamps (a hidden PIN inside a time's fraction broke the run's combined log and report)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_AGENT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _path in (os.path.join(_AGENT, "src"), os.path.join(_AGENT, "intelligence")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import secret_values  # noqa: E402

PIN = "4821"


class NumberSecretStandsAlone(unittest.TestCase):
    def setUp(self):
        self.saved = dict(secret_values.SECRETS)

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved)

    def test_result_file_keeps_its_timestamps(self):
        xml = ('<status status="PASS" start="2026-12-05T17:54:51.482109" elapsed="1.0"/>\n'
               '<arg>Pin: 4821</arg><arg>\'4821\'</arg><msg>order 2500048210 placed</msg>\n')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "output.xml"
            path.write_text(xml, encoding="utf-8")
            secret_values.redact_files(temp, [PIN])
            text = path.read_text(encoding="utf-8")
        self.assertIn('start="2026-12-05T17:54:51.482109"', text)
        self.assertIn("order 2500048210 placed", text)
        self.assertNotIn(PIN + "<", text)
        self.assertNotIn("'" + PIN + "'", text)
        self.assertEqual(text.count("${secret:run.0}"), 2)

    def test_a_number_beside_letters_or_signs_is_still_hidden(self):
        found = secret_values._compile({"pin": PIN, "card": "4111111111111111", "password": "Zq9secret7"})
        text = secret_values.redact_text("pin=4821&card 4111111111111111; PIN4821x; pw Zq9secret7; x4821", found)
        self.assertNotIn(PIN, text)
        self.assertNotIn("4111111111111111", text)
        self.assertNotIn("Zq9secret7", text)

    def test_a_secret_with_letters_inside_a_word_is_still_hidden(self):
        found = secret_values._compile({"password": "Zq9secret"})
        self.assertNotIn("Zq9secret", secret_values.redact_text("abcZq9secretdef", found))

    def test_job_log_mask_uses_the_same_rule(self):
        from qeip.jobs import OutputMask
        mask = OutputMask([PIN])
        line = mask(b"17:54:51.482109 typed 4821 into Pin; order 2500048210\n")
        self.assertIn(b"17:54:51.482109", line)
        self.assertIn(b"2500048210", line)
        self.assertNotIn(b" 4821 ", line)


if __name__ == "__main__":
    unittest.main()
