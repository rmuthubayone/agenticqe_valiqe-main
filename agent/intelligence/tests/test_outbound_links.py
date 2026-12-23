"""
GAP-18: the project's links to its defect tracker and test-management tool are settings that hold an address only;
an address that is not http or https is refused, and the portal reads them for every member at /api/links.
"""

import unittest

import helpers
from qeip import schema
from qeip.config import SETTINGS_FIELDS, is_project_setting
from qeip.permissions import rule_for


class OutboundLinkSettingTests(unittest.TestCase):
    def fields(self):
        return {f["key"]: f for f in SETTINGS_FIELDS if f["key"].startswith("links.")}

    def test_three_project_settings_that_keep_an_address_only(self):
        fields = self.fields()
        self.assertEqual(set(fields), {"links.defect_create", "links.defect_view", "links.test_view"})
        for key, spec in fields.items():
            self.assertTrue(is_project_setting(key), "each project sets its own")
            self.assertEqual(spec["type"], "str")
            self.assertEqual(schema.validate(spec, "")[1], None, "unset is allowed")
            self.assertEqual(schema.validate(spec, "https://t.example.com/browse/{key}")[1], None)
            self.assertEqual(schema.validate(spec, "HTTPS://t.example.com/browse/{key}")[1], None, "as the page's check")
            for bad in ("javascript:alert(1)", "ftp://x/", "data:text/html,x", "//t.example.com", "https://a b"):
                self.assertIsNotNone(schema.validate(spec, bad)[1], bad)

    def test_the_route_is_for_members_and_reads_the_project_values(self):
        self.assertEqual(rule_for("GET", "/api/links"), "member")
        with helpers.temp_repo() as paths:
            from qeip.api import Platform
            p = Platform(paths, start_threads=False)
            try:
                p.settings.save({"links.test_view": "https://tm.example.com/t/{key}"})
                from qeip.web import Router
                from qeip.api import register_routes
                router = Router()
                register_routes(router, p)
                handler = next(h for m, _, h, pattern in router.routes if pattern == "/api/links" and m == "GET")
                self.assertEqual(handler(None), {"defect_create": "", "defect_view": "", "test_view": "https://tm.example.com/t/{key}"})
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
