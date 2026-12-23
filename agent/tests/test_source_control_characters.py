"""NEW-179: no test file and no source file holds a control character other than tab, line feed and carriage return
(the portal's pages have the same check, using the same rule: agent/tests/control_characters.py).

    python -m unittest agent.tests.test_source_control_characters
"""

import unittest
from pathlib import Path

from agent.tests import control_characters

AGENT = Path(__file__).resolve().parents[1]
FOLDERS = (AGENT / "tests", AGENT / "src", AGENT / "intelligence" / "tests", AGENT / "intelligence" / "qeip")


class SourceControlCharacters(unittest.TestCase):
    def test_no_test_or_source_file_holds_a_control_character(self):
        files = [f for folder in FOLDERS for f in folder.rglob("*.py") if "__pycache__" not in f.parts]
        self.assertGreater(len(files), 300, "the files were found")
        self.assertEqual(control_characters.find(files), [],
                         "a backslash escape lost its backslash (write \b in a raw string, not the control character)")

    def test_the_check_sees_a_lost_escape(self):
        self.assertTrue(control_characters.CONTROL.search("x" + chr(8)))
        self.assertIsNone(control_characters.CONTROL.search("x" + chr(92) + "b" + chr(10) + chr(9) + chr(13)))


if __name__ == "__main__":
    unittest.main()
