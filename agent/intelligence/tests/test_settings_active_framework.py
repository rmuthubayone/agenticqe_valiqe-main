"""
FW-C: the active framework is set in Administration > Frameworks (with a check that it exists), never typed in
Platform settings: the field is shown read-only with that line, and a settings save that changes it is refused.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_settings_active_framework -v
"""

import unittest

import helpers
from test_access_control import Portal


class ActiveFrameworkSettingTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.portal = Portal(self.paths)
        helpers.choose_framework(self.portal.p)
        self.active = self.portal.p.settings.get("frameworks.active")

    def tearDown(self):
        self.portal.close()
        self._repo.__exit__(None, None, None)

    def test_the_field_is_read_only_and_says_where_it_is_set(self):
        status, got, _ = self.portal.call("/api/settings")
        field = next(f for f in got["fields"] if f["key"] == "frameworks.active")
        self.assertTrue(field["readonly"])
        self.assertIn("set in Administration › Frameworks", field["help"])
        other = next(f for f in got["fields"] if f["key"] == "frameworks.scan_depth")
        self.assertFalse(other.get("readonly"))

    def test_a_save_that_changes_it_is_refused_with_that_message(self):
        status, got, _ = self.portal.call("/api/settings", "PUT", {"changes": {"frameworks.active": "typed-by-hand"}})
        self.assertEqual(status, 400, got)
        self.assertIn("set in Administration › Frameworks", str(got))
        self.assertEqual(self.portal.p.settings.get("frameworks.active"), self.active)
        status, got, _ = self.portal.call("/api/settings", "PUT", {"changes": {"frameworks.active": None}})
        self.assertEqual(status, 400, got)
        self.assertEqual(self.portal.p.settings.get("frameworks.active"), self.active)

    def test_a_save_that_leaves_it_as_it_is_goes_through_with_the_other_settings(self):
        status, got, _ = self.portal.call("/api/settings", "PUT", {"changes": {"frameworks.active": self.active,
                                                                           "frameworks.scan_depth": 3}})
        self.assertEqual(status, 200, got)
        self.assertEqual(self.portal.p.settings.get("frameworks.scan_depth"), 3)

    def test_the_activate_button_still_sets_it(self):
        row = self.portal.p.frameworks.list()[0]
        status, got, _ = self.portal.call(f"/api/frameworks/{row['name']}/activate", "POST", {})
        self.assertEqual(status, 200, got)
        self.assertEqual(self.portal.p.settings.get("frameworks.active"), row["name"])


if __name__ == "__main__":
    unittest.main()
