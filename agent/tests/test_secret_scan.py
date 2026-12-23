"""SEC-110: the pre-commit secret scanner."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import secret_scan

SECRET = "hunter2-value"
DIFF = ("diff --git a/app/config.py b/app/config.py\n--- a/app/config.py\n+++ b/app/config.py\n"
        "@@ -1,0 +5,2 @@\n+x = 1\n+password = '%s'\n")


class SecretScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.secrets.json").write_text(json.dumps({"user": "bob", "pw": SECRET, "n": {"k": "abc"}}))
        (self.root / ".env").write_text("TOKEN='envtoken99'\nSHORT=abc\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_scan(self, diff, environ=None):
        out = io.StringIO()
        return secret_scan.scan(diff, self.root, environ or {}, out), out.getvalue()

    def test_staged_secret_is_refused_without_printing_it(self):
        code, text = self.run_scan(DIFF % SECRET)
        self.assertEqual(code, 1)
        self.assertIn("app/config.py:6", text)
        self.assertNotIn(SECRET, text)

    def test_env_value_is_refused_too(self):
        code, text = self.run_scan(DIFF % "envtoken99")
        self.assertEqual(code, 1)
        self.assertNotIn("envtoken99", text)

    def test_clean_diff_and_short_values_pass(self):
        self.assertEqual(self.run_scan(DIFF % "nothing here")[0], 0)
        self.assertEqual(self.run_scan(DIFF % "abc bob")[0], 0)

    def test_removed_line_is_not_a_hit(self):
        self.assertEqual(self.run_scan("--- a/f\n+++ b/f\n@@ -1 +0,0 @@\n-pw = '%s'\n" % SECRET)[0], 0)

    def test_skip_variable_passes_with_a_warning(self):
        code, text = self.run_scan(DIFF % SECRET, {"SKIP_SECRET_SCAN": "1"})
        self.assertEqual(code, 0)
        self.assertIn("SKIP_SECRET_SCAN", text)
        self.assertNotIn(SECRET, text)


if __name__ == "__main__":
    unittest.main()
