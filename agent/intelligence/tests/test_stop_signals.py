"""
A service stop ends the server cleanly (BUG-127): SIGTERM (and SIGBREAK on Windows) run the same shutdown as Ctrl+C.

Run (agent/intelligence/tests):
    python -m unittest test_stop_signals -v
"""

import signal
import threading
import unittest

import helpers  # noqa: F401
import run_platform


class FakeServer:
    def __init__(self):
        self.stopped = threading.Event()

    def shutdown(self):
        self.stopped.set()


class StopSignalTests(unittest.TestCase):
    def setUp(self):
        self.saved = {n: signal.getsignal(getattr(signal, n)) for n in ("SIGTERM", "SIGBREAK", "SIGHUP")
                      if hasattr(signal, n)}

    def tearDown(self):
        for name, handler in self.saved.items():
            signal.signal(getattr(signal, name), handler)

    def test_sigterm_shuts_the_server_down_from_another_thread(self):
        server = FakeServer()
        handled = run_platform.install_stop_handlers(server)
        self.assertIn("SIGTERM", handled)
        signal.raise_signal(signal.SIGTERM)
        self.assertTrue(server.stopped.wait(5), "serve_forever would return and main would clean up")
        signal.raise_signal(signal.SIGTERM)          # a second one while stopping does nothing harmful

    def test_a_console_close_on_windows_is_handled_too(self):
        if not hasattr(signal, "SIGBREAK"):
            self.skipTest("no SIGBREAK on this system")
        server = FakeServer()
        self.assertIn("SIGBREAK", run_platform.install_stop_handlers(server))
        signal.raise_signal(signal.SIGBREAK)
        self.assertTrue(server.stopped.wait(5))

    def test_nothing_is_installed_outside_the_main_thread(self):
        out = []
        t = threading.Thread(target=lambda: out.append(run_platform.install_stop_handlers(FakeServer())))
        t.start()
        t.join()
        self.assertEqual(out, [[]])


if __name__ == "__main__":
    unittest.main()
