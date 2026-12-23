"""The crawl option allow_write_requests (SEC-49) is in the settings list and the edit form and saves back.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_crawl_config_write_option -v
"""
import unittest

import helpers
from qeip.api import Platform


class WriteOption(unittest.TestCase):
    def test_listed_defaults_off_and_round_trips(self):
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                p.apps.create("shop", "https://shop.example.com/")
                def row():
                    return next((s for s in p.crawl_config.view("shop")["settings"] if s["key"] == "allow_write_requests"), None)
                r = row()
                self.assertIsNotNone(r, "the settings list carries it")
                self.assertEqual((r["value"], r["label"], r["group"]),
                                 (False, "Allow write calls while exploring", "Changes made while exploring"))
                form = {f["key"]: f for f in p.apps.config_form("shop")["fields"]}
                self.assertEqual(form["allow_write_requests"]["type"], "bool")
                p.apps.save_config("shop", {"allow_write_requests": True})
                self.assertIs(p.apps.raw_config("shop")["allow_write_requests"], True)
                self.assertIs(row()["value"], True)
                self.assertTrue(p.apps.config_form("shop")["values"]["allow_write_requests"])
                p.apps.save_config("shop", {"allow_write_requests": False})
                self.assertIs(row()["value"], False)
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
