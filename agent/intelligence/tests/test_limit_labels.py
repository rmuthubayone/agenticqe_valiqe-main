"""Every limit the crawler can report as the reason it stopped has a plain-words name on the Coverage screen
(ui/js/views/completeness.js LIMITS): a limit without one would show as its setting name."""

import re
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2]


def reported_limits():
    """The limit names the crawler writes into a page report's limits_hit and the 'why' of actions it did not try."""
    found = set()
    for name in ("crawl_page.py", "crawl_history.py"):
        text = (AGENT / "src" / name).read_text(encoding="utf-8")
        found |= set(re.findall(r'limits_hit\.append\(f?"([a-z_]+)(?: in state|")', text))
        found |= set(re.findall(r'"why":\s*"([a-z_]+)"', text))
        found |= set(re.findall(r'acting, stop = False, "([a-z_]+)"', text))
    return found


class LimitLabels(unittest.TestCase):
    def test_every_reported_limit_has_a_label(self):
        js = (AGENT / "intelligence" / "ui" / "js" / "views" / "completeness.js").read_text(encoding="utf-8")
        table = re.search(r"const LIMITS = \{(.*?)\};", js, re.S).group(1)
        labelled = set(re.findall(r"([a-z_]+):\s*\"", table))
        limits = reported_limits()
        self.assertTrue({"max_minutes_per_page", "max_states_per_page", "max_actions_per_state",
                         "value_variants_share"} <= limits, f"the source test finds the limits: {sorted(limits)}")
        self.assertEqual(sorted(limits - labelled), [], "limits the crawler reports that the screen does not name")
        self.assertIn("Share of the states for typed values", table)

    def test_a_limit_of_one_state_is_named_in_plain_words(self):
        """NEW-232: the crawler reports "<limit> in state N" for a state: the screen names the limit and the state."""
        js = (AGENT / "intelligence" / "ui" / "js" / "views" / "completeness.js").read_text(encoding="utf-8")
        self.assertRegex(js, r"const limitName = \(k\) => \{")
        self.assertIn(r"in state (\d+)$", js)
        self.assertIn("(state ${m[2]})", js)
        found = set()
        for name in ("crawl_page.py", "crawl_history.py"):
            found |= set(re.findall(r'limits_hit\.append\(f"([a-z_]+) in state', (AGENT / "src" / name).read_text(encoding="utf-8")))
        self.assertIn("max_actions_per_state", found, "the crawler does report a limit with its state")


if __name__ == "__main__":
    unittest.main()
