"""A screen's timers and document listeners are given back (ARC-63): in each file under ui/js/views, every
setInterval is matched by a clearInterval, and every document or window listener added inside a function (not at
the top of the module, once) by a removeEventListener. A source-text guard; a screen that adds more than it removes
leaks one on each visit. Per-route counting in a browser is not done here."""
import re
import unittest
from pathlib import Path

VIEWS = Path(__file__).resolve().parents[1] / "ui" / "js" / "views"
# once per page load, at module level, not per visit
ONCE = re.compile(r"^(document|window)\.addEventListener", re.M)
ADD = re.compile(r"(?:document|window)\.addEventListener\(")
REMOVE = re.compile(r"(?:document|window)\.removeEventListener\(")


class ScreenCleanups(unittest.TestCase):
    def test_every_timer_and_listener_a_screen_adds_is_removed(self):
        problems = []
        for path in sorted(VIEWS.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            adds = len(ADD.findall(text)) - len(ONCE.findall(text))
            if adds > len(REMOVE.findall(text)):
                problems.append(f"{path.name}: {adds} document/window listeners added, {len(REMOVE.findall(text))} removed")
            if text.count("setInterval(") > text.count("clearInterval("):
                problems.append(f"{path.name}: setInterval without clearInterval")
        self.assertEqual(problems, [])

    def test_the_jobs_screen_refreshes_through_the_shared_poll(self):
        """ARC-73 (part): the jobs list uses live.js refreshLive, not a timer of its own."""
        text = (VIEWS / "jobs.js").read_text(encoding="utf-8")
        self.assertIn("refreshLive(", text)
        self.assertNotIn("setInterval(", text)


if __name__ == "__main__":
    unittest.main()
