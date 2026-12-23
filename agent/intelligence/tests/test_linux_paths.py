"""
ARC-77: the places that looked for Windows programs and folders work on Linux too (os.name and PATH decide).

Run (agent/intelligence/tests):
    python -m unittest test_linux_paths
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the portal on the path)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e" / "robot"))

import tab_scanner  # noqa: E402
import ExecutionReport  # noqa: E402
from e2e import config  # noqa: E402
from qeip import sap_spy  # noqa: E402


def on(module, name):
    """The module's own os as on that system (the real os.name cannot change: pathlib follows it)."""
    return mock.patch.object(module, "os", types.SimpleNamespace(name=name, environ=os.environ))


class LinuxPathTests(unittest.TestCase):
    def test_browser_found_on_the_path_on_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "chromium-browser"
            fake.write_text("")
            with on(tab_scanner, "posix"), mock.patch.object(
                    tab_scanner.shutil, "which", lambda n: str(fake) if n == "chromium-browser" else None):
                self.assertIn(fake, tab_scanner.browser_candidates())

    def test_windows_program_folders_are_not_looked_in_on_linux(self):
        with on(tab_scanner, "posix"), mock.patch.dict(os.environ, {"PROGRAMFILES": "C:/nope"}), \
                mock.patch.object(tab_scanner.shutil, "which", lambda n: None), \
                mock.patch.object(Path, "exists", lambda self: True):
            self.assertFalse([p for p in tab_scanner.browser_candidates() if "nope" in str(p)])

    def test_pdf_browser_falls_back_to_chromium(self):
        with on(ExecutionReport, "posix"), mock.patch.object(
                ExecutionReport.shutil, "which", lambda n: "/usr/bin/chromium" if n == "chromium" else None):
            self.assertEqual(ExecutionReport.pdf_browser(), "/usr/bin/chromium")
        with on(ExecutionReport, "posix"), mock.patch.object(ExecutionReport.shutil, "which", lambda n: None):
            self.assertIsNone(ExecutionReport.pdf_browser())

    def test_framework_venv_python_follows_the_platform(self):
        with on(config, "posix"):
            self.assertEqual(config.venv_python("/r").as_posix(), "/r/.venv/bin/python")
        with on(config, "nt"):
            self.assertEqual(config.venv_python("/r").as_posix(), "/r/.venv/Scripts/python.exe")

    def test_sap_logon_check_says_unknown_off_windows(self):
        with on(sap_spy, "posix"):
            self.assertIsNone(sap_spy._saplogon_running())


if __name__ == "__main__":
    unittest.main()
