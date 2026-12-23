"""
GAP-79: Readiness warns when the selfheal the portal uses is older than the portal needs, or states no version.

Run (agent/intelligence/tests):
    python -m unittest test_selfheal_version
"""

import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the portal on the path)
from qeip import readiness
from qeip.frameworks import selfheal_loading

loading = selfheal_loading()


class Paths:
    def resolve(self, text):
        return Path(text)


class Settings:
    def __init__(self, **values):
        self.values = values

    def get(self, key):
        return self.values.get(key)


def make(folder, init_text=None, version_file=None, editor=True):
    (folder / "selfheal").mkdir(parents=True, exist_ok=True)
    if editor:                                  # the editor service VALIQE writes locators with (NEW-83)
        (folder / "selfheal" / "editors").mkdir(parents=True, exist_ok=True)
        (folder / "selfheal" / "editors" / "locator_store.py").write_text("", encoding="utf-8")
    (folder / "selfheal" / "__init__.py").write_text(init_text if init_text is not None else "", encoding="utf-8")
    if version_file is not None:
        (folder / "VERSION").write_text(version_file, encoding="utf-8")


class SelfhealVersionTests(unittest.TestCase):
    def check(self, folder, enabled=True):
        settings = Settings(**{"selfheal.enabled": enabled, "selfheal.folder": str(folder)})
        return readiness.Readiness(Paths(), None, None, None, settings)._selfheal()

    def test_version_is_read_from_the_package_or_a_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(Path(tmp), '__version__ = "1.2.3"\n')
            self.assertEqual(loading.version_of(tmp), "1.2.3")
            (Path(tmp) / "VERSION").write_text("2.0.0\n", encoding="utf-8")
            self.assertEqual(loading.version_of(tmp), "2.0.0")

    def test_current_version_is_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(Path(tmp), f'__version__ = "{loading.MIN_VERSION}"\n')
            self.assertEqual(self.check(tmp)["status"], "OK")

    def test_older_version_warns_in_plain_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(Path(tmp), '__version__ = "0.0.9"\n')
            got = self.check(tmp)
            self.assertEqual(got["status"], "WARN")
            self.assertIn("older than", got["detail"])

    def test_missing_version_and_missing_folder_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(Path(tmp), "# no version here\n")
            self.assertIn("no version", self.check(tmp)["detail"])

    def test_missing_self_healing_fails_in_plain_words_whether_or_not_the_tick_is_on(self):
        """NEW-83: self-healing is required on the server."""
        with tempfile.TemporaryDirectory() as tmp:
            for enabled in (True, False):
                got = self.check(Path(tmp) / "nowhere", enabled=enabled)
                self.assertEqual(got["status"], "FAIL")
                self.assertTrue(got["detail"].startswith("Self-healing is not installed on this server"), got["detail"])
                self.assertIn("docs/DEPLOYMENT.md", got["detail"])

    def test_a_self_healing_without_the_editor_service_is_too_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(Path(tmp), '__version__ = "0.1.0"\n', editor=False)
            got = self.check(tmp)
            self.assertEqual(got["status"], "FAIL")
            self.assertIn("too old", got["detail"])

    def test_ten_is_newer_than_nine(self):
        self.assertGreater(loading.version_tuple("0.10.0"), loading.version_tuple("0.9.0"))


if __name__ == "__main__":
    unittest.main()
