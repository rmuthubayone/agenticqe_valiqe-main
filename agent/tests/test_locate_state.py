"""NEW-51: locate_steps holds the element checks' module state only while it runs; what was there is put back."""
import os
import sys
import threading
import unittest
import unittest.mock

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent as la  # noqa: E402


def snapshot():
    return (dict(la.SCAN_PAGES), dict(la.SCAN_URLS), dict(la.SCAN_STATES), list(la.PLACE_ELEMENTS),
            set(la.FILLED_FORMS))


class LocateStepsLeavesNoState(unittest.TestCase):
    def setUp(self):
        la.PLACE_ELEMENTS[:] = [{"key": "before"}]
        la.SCAN_PAGES[7] = "https://site.test/before"
        la.FILLED_FORMS.add("before-form")
        self.addCleanup(la.PLACE_ELEMENTS.clear)
        self.addCleanup(la.SCAN_PAGES.clear)
        self.addCleanup(la.FILLED_FORMS.clear)

    def test_the_state_is_as_before_after_the_call(self):
        before = snapshot()
        seen = []

        def spy(*a, **k):
            seen.append(list(la.PLACE_ELEMENTS))
            return []

        with unittest.mock.patch("locator_run._locate_steps", side_effect=spy):
            la.locate_steps(None, [], [{"key": "mine"}], [{"scan": 1, "url": "https://site.test/a"}])
        self.assertEqual(seen, [[{"key": "mine"}]], "inside, the call's own elements")
        self.assertEqual(snapshot(), before)

    def test_the_state_is_put_back_when_the_steps_fail(self):
        before = snapshot()
        with unittest.mock.patch("locator_run._locate_steps", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                la.locate_steps(None, [], [{"key": "mine"}], [{"scan": 1, "url": "https://site.test/a"}])
        self.assertEqual(snapshot(), before)

    def test_another_thread_waits_for_the_lock_while_steps_are_located(self):
        inside, release, order = threading.Event(), threading.Event(), []

        def slow(*a, **k):
            inside.set()
            release.wait(5)
            order.append("located")
            return []

        def other():
            with la.evidence_context([], [{"key": "other"}]):
                order.append("other")

        with unittest.mock.patch("locator_run._locate_steps", side_effect=slow):
            worker = threading.Thread(target=lambda: la.locate_steps(None, [], [{"key": "mine"}]))
            worker.start()
            inside.wait(5)
            rival = threading.Thread(target=other)
            rival.start()
            rival.join(0.3)
            self.assertEqual(order, [], "the other test's check waits")
            release.set()
            worker.join(5)
            rival.join(5)
        self.assertEqual(order, ["located", "other"])


if __name__ == "__main__":
    unittest.main()
