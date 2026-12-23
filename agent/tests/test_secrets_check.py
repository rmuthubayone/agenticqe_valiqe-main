"""GAP-101: the pre-crawl check that every credentials file, ${secret:...} and ${env:...} a config names exists."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import secrets_check  # noqa: E402


class SecretsCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def config(self, data):
        path = self.dir / "app.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def check(self, data, environ=None):
        return secrets_check.check_config(self.config(data), environ=environ or {}, env_file=self.dir / "none.env")

    def test_a_named_but_missing_credentials_file_is_reported(self):
        problems = self.check({"credentials_file": "x.secrets.json"})
        self.assertEqual(len(problems), 1)
        self.assertIn("x.secrets.json not found", problems[0])

    def test_a_secret_not_in_the_file_and_an_unset_variable_are_reported_by_name_only(self):
        (self.dir / "x.secrets.json").write_text(json.dumps({"user": "SECRET-VALUE"}), encoding="utf-8")
        problems = self.check({"credentials_file": "x.secrets.json",
                               "actions": [{"value": "${secret:user}"}, {"value": "${secret:password}"},
                                           {"value": "${env:MISSING_ONE}"}]})
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("${secret:password}" in p for p in problems))
        self.assertTrue(any("MISSING_ONE" in p for p in problems))
        self.assertFalse(any("SECRET-VALUE" in p for p in problems))

    def test_a_secret_with_no_credentials_file_named_is_reported(self):
        self.assertEqual(len(self.check({"a": ["${secret:user}"]})), 1)

    def test_all_present_is_clean_and_an_env_file_counts(self):
        (self.dir / "x.secrets.json").write_text(json.dumps({"registered": {"email": "e"}}), encoding="utf-8")
        (self.dir / "my.env").write_text("# c\nFROM_FILE=1\nexport OTHER=2\n", encoding="utf-8")
        path = self.config({"credentials_file": "x.secrets.json",
                            "a": "${secret:registered.email} ${env:FROM_FILE} ${env:OTHER} ${env:IN_ENV}"})
        self.assertEqual(secrets_check.check_config(path, environ={"IN_ENV": "v"}, env_file=self.dir / "my.env"), [])

    def test_a_list_at_the_top_level_is_a_plain_message(self):
        path = self.dir / "list.json"
        path.write_text("[1, 2]", encoding="utf-8")
        problems = secrets_check.check_config(path, environ={}, env_file=self.dir / "none.env")
        self.assertEqual(len(problems), 1)
        self.assertIn("not a crawl configuration", problems[0])

    def test_a_variable_set_but_empty_is_missing(self):
        self.assertEqual(len(self.check({"a": "${env:EMPTY_ONE}"}, environ={"EMPTY_ONE": ""})), 1)
        (self.dir / "e.env").write_text("EMPTY_TWO=\nEMPTY_THREE=''\nFILLED=x\n", encoding="utf-8")
        path = self.config({"a": "${env:EMPTY_TWO} ${env:EMPTY_THREE} ${env:FILLED}"})
        self.assertEqual(len(secrets_check.check_config(path, environ={}, env_file=self.dir / "e.env")), 2)

    def test_the_samples_are_tracked_with_fake_values(self):
        root = Path(__file__).resolve().parents[1]
        samples = sorted((root / "crawl_configs").glob("*.secrets.example.json"))
        self.assertTrue(samples, "a sample secrets file ships")
        for path in samples:
            sample = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("example.com", sample["user"], path.name)
        self.assertTrue((root / ".env.example").exists())


if __name__ == "__main__":
    unittest.main()
