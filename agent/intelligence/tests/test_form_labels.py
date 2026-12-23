"""Settings and Rules fields are tied to their names (UX-35): in a real browser, the shared form builder's controls
each have an accessible name, a key/value row's controls too, also one added later. Skipped without Playwright."""
import functools
import http.server
import threading
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "ui"

PAGE = """<!doctype html><title>t</title><div id="root"></div><script type="module">
import { renderForm } from "/js/forms.js";
window.form = renderForm(document.getElementById("root"), [
  {key: "a", label: "Retry count", type: "int"},
  {key: "b", label: "Mode", type: "enum", choices: ["x", "y"]},
  {key: "c", label: "Paths", type: "list"},
  {key: "d", label: "Headers", type: "map"},
  {key: "e", label: "Verbose", type: "bool"},
], {a: 1, b: "x", c: ["p"], d: {k: "v"}, e: true});
window.ready = true;
</script>"""


class FormLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            cls.pw = sync_playwright().start()
            cls.browser = cls.pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"Playwright with Chromium is not available: {exc}")
        (UI / "_form_labels.html").write_text(PAGE, encoding="utf-8")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(UI))
        handler.log_message = lambda *a, **k: None
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            (UI / "_form_labels.html").unlink(missing_ok=True)
        if hasattr(cls, "browser"):
            cls.browser.close()
            cls.pw.stop()

    def test_every_control_has_a_name_that_says_what_it_is_for(self):
        page = self.browser.new_page()
        page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/_form_labels.html")
        page.wait_for_function("window.ready === true")
        names = lambda: page.evaluate("""() => [...document.querySelectorAll('input,select,textarea')].map(c => {
            const ids = (c.getAttribute('aria-labelledby') || '').split(' ').filter(Boolean);
            return c.getAttribute('aria-label') || ids.map(i => document.getElementById(i).textContent).join(' ') || ''; })""")
        self.assertEqual(names(), ["Retry count", "Mode", "Paths", "Headers: name", "Headers: value", "Verbose"])
        page.click("[data-key=d] [data-add]")                       # a row added later is named too
        page.wait_for_timeout(200)
        self.assertEqual(names()[3:7], ["Headers: name", "Headers: value", "Headers: name", "Headers: value"])
        self.assertNotIn("", names())
        page.close()

    def test_a_form_rendered_again_keeps_one_label_observer(self):
        """NEW-32: rendering the same root twice disconnects the first observer; one removed from the page ends too."""
        page = self.browser.new_page()
        page.add_init_script("""(() => { const Real = window.MutationObserver; window.live = new Set();
            window.MutationObserver = class extends Real {
              observe(...a) { window.live.add(this); return super.observe(...a); }
              disconnect() { window.live.delete(this); return super.disconnect(); } }; })();""")
        page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/_form_labels.html")
        page.wait_for_function("window.ready === true")
        before = page.evaluate("window.live.size")
        page.evaluate("""async () => { const { renderForm } = await import("/js/forms.js");
            const root = document.getElementById("root");
            for (let i = 0; i < 3; i++) renderForm(root, [{key: "a", label: "Retry count", type: "int"}], {a: 1}); }""")
        self.assertEqual(page.evaluate("window.live.size"), before, "a form rendered again adds no observer")
        page.evaluate("""() => { const root = document.getElementById("root"); const keep = root.parentNode;
            keep.removeChild(root); const input = root.querySelector("input"); root.appendChild(document.createElement("p")); }""")
        page.wait_for_timeout(200)
        self.assertEqual(page.evaluate("[...window.live].length"), before - 1, "a form whose root left the page disconnects")
        page.close()


if __name__ == "__main__":
    unittest.main()
