"""
Scan merger (scan_merger.py): elements of several scans merged into one
pool. Two fields with one label, seen in different page states (an
"Opening order" field under each of two products, never shown
together in a crawl), stay two elements when their test ids differ, and
the selector they share (the label's role selector, unique in each scan)
is marked not unique, so each is located by its own test id.

    .venv\\Scripts\\python.exe -m unittest discover -s agent\\tests -p test_scan_merger.py -v
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import scan_merger  # noqa: E402
from qe_common import get_dom_selector  # noqa: E402


def field(test_id, label="Opening order (USD)", key="openingOrderUsdInput"):
    """A text field as the pruner writes it: no primary selector, the recorder's selector list."""
    return {"key": key, "tag": "input", "role": "textbox", "accessible_name": label,
            "attributes": {"data-testid": test_id} if test_id else {},
            "selectors": ([{"selector": f'[data-testid="{test_id}"]', "kind": "testid", "unique": True}]
                          if test_id else [])
                         + [{"selector": f'role=textbox[name="{label}"s]', "kind": "role-exact", "unique": True},
                            {"selector": f'internal:label="{label}"i', "kind": "getByLabel", "unique": True}]}


class MergeTests(unittest.TestCase):
    def test_fields_with_one_label_and_two_test_ids_stay_two_elements(self):
        merged, stats = scan_merger.merge_scans([
            (1, "1.pruned.json", [field("basic-order")]),
            (2, "2.pruned.json", [field("gold-order")]),
            (3, "3.pruned.json", [field("gold-order")])])
        self.assertEqual([e["key"] for e in merged], ["openingOrderUsdInput", "openingOrderUsdInput@2"])
        self.assertEqual(merged[1]["scans"], [2, 3], "the same field in two scans is still one element")
        self.assertEqual([get_dom_selector(e) for e in merged],
                         ['[data-testid="basic-order"]', '[data-testid="gold-order"]'],
                         "each is located by its own test id, not by the label both have")
        role = next(s for s in merged[0]["selectors"] if s["kind"] == "role-exact")
        self.assertEqual((role["unique"], role["shared_with"]), (False, ["openingOrderUsdInput@2"]))
        self.assertEqual(stats["selectors_unshared"], 4, "the role and label selectors of both")

    def test_one_field_keeps_its_role_selector(self):
        merged, stats = scan_merger.merge_scans([
            (1, "1.pruned.json", [field("gold-order")]),
            (2, "2.pruned.json", [field("gold-order")]),
            (3, "3.pruned.json", [field(None, label="Email", key="emailInput")])])
        self.assertEqual(len(merged), 2)
        self.assertEqual(get_dom_selector(merged[0]), 'role=textbox[name="Opening order (USD)"s]',
                         "nothing shares its selector: the best one stays")
        self.assertEqual(stats["selectors_unshared"], 0)


if __name__ == "__main__":
    unittest.main()
