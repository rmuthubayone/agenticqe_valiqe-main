"""
The link map (Application map > Links > Map, ui/js/views/linkmap.js) in a real browser: beyond the flow
test in test_ui_flows.py (pages shown, search, the panel), what a keyboard, a screen reader, a trackpad and
a long session need:

- UX-12: the page list is the keyboard's way to every page (arrow keys, Enter opens its links, Esc gives the
  focus back); search results are read out; the map's description points at that list;
- UX-13: full page keeps Tab inside the map view and Esc works wherever the focus is in it;
- UX-14: zoom, position and the picked page survive Pages <-> Links and Map <-> Table, the picked page is in
  the address, and a page's detail has "Show on the map";
- UX-15: a plain wheel scrolls the page (with a hint) until the map is clicked; a pinch zooms at a natural rate;
- UX-16: the page type colours are distinct and at least 3:1 on the map in light and dark; the legend's page
  types are buttons that highlight a type;
- UX-17: a hover draws only its highlight, never the whole map again;
- BUG-37: no frame while the map is idle, hidden or gone; a wheel stops a fly-to; the tooltip follows a zoom;
  no link drawn to a hidden page; a cancelled touch keeps the picked page; sharp again on another pixel
  density; the map cannot be moved away; "This view as HTML" holds a picture of the map;
- UX-03: the application map's notes ask nobody to type a command;
- NEW-199: coloured by test coverage, the bands replace the page types at the top of the legend, each a button with
  its count of screens that shows only them; colours far apart and at least 3:1 in light and dark; never colour
  alone (a hollow dot for no test, the band named in the tooltip);
- NEW-200: a snapshot a test run saved of a crawled page is no dot of its own: the page's dot shows it and its test
  reaches the page's screen.

A throwaway server (temp repository, port 0) and the screens' Content-Security-Policy as served; readiness is
html[data-ready="1"]. Skipped when Playwright (with Chromium) is not installed.

Run (agent/intelligence/tests):
    python -m unittest test_ui_linkmap -v
"""

import json
import re
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo
from test_ui_flows import add_link_map_pages

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
READY_TIMEOUT_MS = 15000
FLY_MS = 900                 # a fly-to takes 520 ms

# counts kept by the page: frames run, lines drawn into the map's layer (a canvas off the page) and the layer
# filled afresh (a whole map drawn)
COUNTERS = """
window.__raf = 0; window.__lines = 0; window.__layer = 0;
const raf = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = (cb) => raf((t) => { window.__raf++; cb(t); });
const P = CanvasRenderingContext2D.prototype, lineTo = P.lineTo, fillRect = P.fillRect;
P.lineTo = function (...a) { if (!this.canvas.isConnected) window.__lines++; return lineTo.apply(this, a); };
P.fillRect = function (...a) { if (!this.canvas.isConnected && this.canvas.width > 400) window.__layer++; return fillRect.apply(this, a); };
localStorage.setItem('qeip.app', 'demo');
"""

# the screen points of the dots of one colour on the map (a dot's middle each), read from the canvas
DOTS = """(color) => {
  const c = document.querySelector('#page canvas.lm-main'), x = c.getContext('2d');
  const probe = document.createElement('canvas').getContext('2d'); probe.fillStyle = color; probe.fillRect(0, 0, 1, 1);
  const [r, g, b] = probe.getImageData(0, 0, 1, 1).data, d = c.width / c.clientWidth;
  const px = x.getImageData(0, 0, c.width, c.height).data, cells = new Map();
  for (let i = 0; i < px.length; i += 4) {
    if (Math.abs(px[i] - r) + Math.abs(px[i + 1] - g) + Math.abs(px[i + 2] - b) > 12) continue;
    const X = (i / 4) % c.width, Y = Math.floor(i / 4 / c.width), key = `${Math.floor(X / (24 * d))},${Math.floor(Y / (24 * d))}`;
    const v = cells.get(key) || [0, 0, 0]; v[0] += X; v[1] += Y; v[2]++; cells.set(key, v);
  }
  return [...cells.values()].filter((v) => v[2] > 6).map((v) => [v[0] / v[2] / d, v[1] / v[2] / d]);
}"""


def contrast(a, b):
    def lum(rgb):
        def f(c):
            c /= 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b_ = rgb
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b_)
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


_pw = None
_browser = None


def setUpModule():
    global _pw, _browser
    if sync_playwright is None:
        return
    _pw = sync_playwright().start()
    _browser = _pw.chromium.launch()


def tearDownModule():
    if _browser:
        _browser.close()
    if _pw:
        _pw.stop()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class LinkMapTests(unittest.TestCase):
    """Six pages: test_ui_flows' five and one a test run captured (reached from the cart, linking home); and a
    snapshot a test run saved of the cart (no dot of its own: NEW-200)."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        _, crawl, _ = make_repo(cls.paths)
        add_link_map_pages(crawl)
        summary = json.loads((crawl / "page_summary.json").read_text(encoding="utf-8"))
        summary["receipt"] = {"links_to": ["home", "help"], "actions": {"ok": 1},
                              "captured": {"test": "buy", "step": 3}, "reached_from": ["cart"]}
        summary["captured-buy-2"] = {"links_to": ["home"], "captured": {"test": "buy", "step": "2"}}
        helpers.write(crawl / "captured-buy-2" / "crawl_report.json", {
            "page": "captured-buy-2", "finished": True, "page_type": "cart", "entry_url": "https://demo.example.com/cart",
            "captured": {"test": "buy", "step": "2"}})
        helpers.write(crawl / "page_summary.json", summary)
        cls.p = Platform(cls.paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def setUp(self):
        self.context = _browser.new_context(viewport={"width": 1280, "height": 860})
        self.context.add_init_script(COUNTERS)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"script error: {e}"))
        self.loads = 0

    def tearDown(self):
        self.context.close()

    # ---------------- helpers ----------------

    def open(self, route):
        self.loads += 1
        self.page.goto(f"{self.base}?visit={self.loads}{route}")
        self.page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)

    def open_map(self, route="#/disc/map?links=map"):
        self.open(route)
        expect(self.canvas).to_be_visible()
        expect(self.page.locator("#page .lm-map")).to_have_attribute("data-zoom", re.compile(r"\d"))
        self.page.wait_for_timeout(300)

    @property
    def canvas(self):
        return self.page.locator("#page canvas.lm-main")

    @property
    def panel(self):
        return self.page.locator("#page aside.lm-panel")

    def view(self):
        """The map's zoom (against "everything") and its centre across the map (0 to 1 each way)."""
        d = self.page.evaluate("() => ({...document.querySelector('#page .lm-map').dataset})")
        return float(d["zoom"]), tuple(float(v) for v in d["centre"].split(","))

    def pick(self, text):
        search = self.page.get_by_label("Find a page")
        search.fill(text)
        search.press("ArrowDown")
        search.press("Enter")

    def counter(self, name):
        return self.page.evaluate(f"window.{name}")

    def no_script_errors(self):
        self.assertEqual(self.errors, [], "no script error on the page")

    # ---------------- UX-12 keyboard and screen reader ----------------

    def test_page_list_is_the_keyboard_way_to_every_page(self):
        page = self.page
        self.open_map()
        expect(self.canvas).to_have_attribute("aria-label", re.compile(r"The page list after the map has every page"))
        summary = page.locator("#page .lm-list > summary")
        expect(summary).to_contain_text("Pages as a list")
        helpers.focus_when_ready(summary)
        page.keyboard.press("Enter")                          # opens the list
        listbox = page.locator("#page .lm-listbox")
        options = listbox.get_by_role("option")
        expect(options).to_have_count(6, timeout=3000)
        page.keyboard.press("Tab")                            # the list is the next Tab stop
        self.assertTrue(page.evaluate("document.activeElement.classList.contains('lm-listbox')"))
        first = options.nth(0).get_attribute("id")
        expect(listbox).to_have_attribute("aria-activedescendant", first)
        page.keyboard.press("ArrowDown")
        second = options.nth(1)
        expect(listbox).to_have_attribute("aria-activedescendant", second.get_attribute("id"))
        expect(second).to_have_attribute("aria-selected", "true")
        name = second.locator("span").nth(1).inner_text()
        page.keyboard.press("Enter")                          # its links beside the map, the focus on its name
        expect(self.panel.locator("h2")).to_have_text(name)
        self.assertTrue(page.evaluate("document.activeElement.matches('#page aside.lm-panel h2')"))
        page.keyboard.press("Escape")                         # closed: the focus back in the list
        expect(self.panel).to_be_hidden()
        self.assertTrue(page.evaluate("document.activeElement.classList.contains('lm-listbox')"))
        helpers.focus_when_ready(listbox)
        page.keyboard.press("c")                              # type-ahead
        cart = listbox.get_by_role("option", name=re.compile("^cart"))
        expect(cart).to_have_attribute("aria-selected", "true")
        self.no_script_errors()

    def test_search_results_are_read_out(self):
        page = self.page
        self.open_map()
        status = page.locator("#page [role=status]")
        search = page.get_by_label("Find a page")
        search.fill("shoe")
        expect(status).to_have_text("1 page found: shoes first. Down arrow to choose, Enter to open.")
        search.fill("zzz")
        expect(status).to_have_text("No page matches")
        self.no_script_errors()

    # ---------------- UX-13 full page ----------------

    def test_full_page_keeps_the_focus_and_escape_works_anywhere_in_it(self):
        page = self.page
        self.open_map()
        page.get_by_role("button", name="Full page").click()
        full = page.locator("#page .lm-full")
        expect(full).to_have_count(1)
        inert = page.evaluate("""() => ['#nav', 'header.top', '#skipLink', '#tray', '#toasts']
            .map((s) => !!document.querySelector(s).closest('[inert]'))""")
        self.assertEqual(inert, [True, True, True, True, False], "menu, top bar, skip link, jobs out of reach; messages read out")
        for _ in range(30):                                   # Tab goes round the map view's controls only
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate("!!document.activeElement.closest('#page .lm-full')"), "Tab stays in the map view")
        for _ in range(3):
            page.keyboard.press("Shift+Tab")
            self.assertTrue(page.evaluate("!!document.activeElement.closest('#page .lm-full')"))

        self.pick("shoe")                                     # Esc from a legend button: the panel closes first
        expect(self.panel).to_be_visible()
        helpers.focus_when_ready(page.locator("#page .lm-legend .lm-type").first)
        page.keyboard.press("Escape")
        expect(self.panel).to_be_hidden()
        expect(full).to_have_count(1)
        helpers.focus_when_ready(page.locator("#page .lm-legend .lm-type").first)
        page.keyboard.press("Escape")                         # then full page
        expect(full).to_have_count(0)
        self.assertTrue(page.evaluate("document.activeElement.textContent === 'Full page'"), "focus on Full page")
        self.assertFalse(page.evaluate("!!document.querySelector('[inert]')"), "nothing left out of reach")

        self.pick("hat")                                      # not full page: Esc with the focus on a checkbox
        expect(self.panel).to_be_visible()
        helpers.focus_when_ready(page.get_by_label("Header and footer links"))
        page.keyboard.press("Escape")
        expect(self.panel).to_be_hidden()
        self.no_script_errors()

    # ---------------- UX-14 the view kept, the address ----------------

    def test_view_and_picked_page_kept_across_views_and_in_the_address(self):
        page = self.page
        self.open_map()
        helpers.focus_when_ready(self.canvas)
        page.keyboard.press("-")
        self.pick("shoe")
        page.wait_for_timeout(FLY_MS)
        expect(self.panel.locator("h2")).to_have_text("shoes")
        self.assertIn("page=shoes", page.url, "the picked page is in the address")
        before = self.view()

        page.locator("#page [data-view=pages]").click()       # Pages and back
        self.assertNotIn("page=", page.url)
        page.locator("#page [data-view=nav]").click()
        expect(self.panel.locator("h2")).to_have_text("shoes")
        page.wait_for_timeout(300)
        self.assertEqual(self.view(), before, "zoom and position kept")
        self.assertIn("page=shoes", page.url)

        page.locator("#page [data-links-as=table]").click()   # Table and back
        expect(page.locator("#page [data-lrows] table")).to_be_visible()
        self.assertIn("links=table", page.url)
        page.locator("#page [data-links-as=map]").click()
        expect(self.panel.locator("h2")).to_have_text("shoes")
        page.wait_for_timeout(300)
        self.assertEqual(self.view(), before)

        self.open("#" + page.url.split("#", 1)[1])            # the address alone opens the map on the page
        expect(self.panel.locator("h2")).to_have_text("shoes")

        self.open("#/disc/map/hats")                          # a page's detail: Show on the map
        show = page.get_by_role("link", name="Show on the map")
        expect(show).to_have_attribute("href", "#/disc/map?links=map&page=hats")
        show.click()
        page.wait_for_selector('html[data-ready="1"]', state="attached")
        expect(self.panel.locator("h2")).to_have_text("hats")
        self.assertIn("page=hats", page.url)
        self.no_script_errors()

    def test_the_address_carries_the_zoom_and_reopens_the_map_at_it(self):
        """FEA-06: the map's address names the picked page and the zoom (against everything): a shared link reopens
        the map on that page at that zoom."""
        page = self.page
        self.open_map()
        self.assertNotIn("zoom=", page.url, "everything in view: no zoom to share")
        self.pick("shoe")
        page.wait_for_timeout(FLY_MS)
        page.locator("#page .lm-zoom button").first.click()
        page.locator("#page .lm-zoom button").first.click()
        page.wait_for_timeout(FLY_MS)
        zoom = self.view()[0]
        self.assertGreater(zoom, 1.5)
        match = re.search(r"[?&]zoom=([0-9.]+)", page.url)
        self.assertIsNotNone(match, page.url)
        self.assertAlmostEqual(float(match.group(1)), zoom, delta=0.02)
        self.assertIn("page=shoes", page.url)
        self.open("#" + page.url.split("#", 1)[1])            # the address alone: the page, at that zoom
        expect(self.panel.locator("h2")).to_have_text("shoes")
        page.wait_for_timeout(FLY_MS)
        self.assertAlmostEqual(self.view()[0], float(match.group(1)), delta=0.05)
        self.no_script_errors()

    # ---------------- UX-15 wheel and pinch ----------------

    def test_plain_wheel_scrolls_the_page_until_the_map_is_clicked(self):
        page = self.page
        page.set_viewport_size({"width": 1280, "height": 600})
        self.open_map()
        helpers.focus_when_ready(page.get_by_label("Find a page"))               # the map not active
        self.canvas.scroll_into_view_if_needed()
        box = self.canvas.bounding_box()
        page.mouse.move(box["x"] + 30, box["y"] + box["height"] - 140)
        zoom, y0 = self.view()[0], page.evaluate("document.scrollingElement.scrollTop + document.querySelector('#page').scrollTop")
        page.mouse.wheel(0, 120)
        page.wait_for_timeout(250)
        self.assertEqual(self.view()[0], zoom, "a plain wheel does not zoom")
        expect(page.locator("#page .lm-hint")).to_have_class(re.compile(r"\bon\b"))
        expect(page.locator("#page .lm-hint")).to_have_text(re.compile(r"Hold (Ctrl|⌘) and scroll to zoom, or click the map first"))
        moved = page.evaluate("document.scrollingElement.scrollTop + document.querySelector('#page').scrollTop")
        self.assertGreater(moved, y0, "the page scrolled")

        box = self.canvas.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        zoom = self.view()[0]
        page.keyboard.down("Control")                         # a pinch: many small Ctrl + wheel steps
        for _ in range(10):
            page.mouse.wheel(0, -5)
        page.keyboard.up("Control")
        page.wait_for_timeout(250)
        rate = self.view()[0] / zoom
        self.assertTrue(1.3 < rate < 3, f"ten pinch steps zoom in by a natural amount, not {rate:.2f}x")

        helpers.focus_when_ready(self.canvas)                                   # the map clicked or focused: the wheel zooms
        zoom = self.view()[0]
        page.mouse.wheel(0, 200)
        page.wait_for_timeout(250)
        self.assertLess(self.view()[0], zoom)
        self.no_script_errors()

    # ---------------- UX-16 colours and legend ----------------

    def test_type_colours_distinct_and_3_to_1_in_light_and_dark(self):
        page = self.page
        read = """() => { const cs = getComputedStyle(document.querySelector('#page .lm-map')), p = document.createElement('canvas').getContext('2d');
            const rgb = (v) => { p.clearRect(0, 0, 1, 1); p.fillStyle = v; p.fillRect(0, 0, 1, 1); return [...p.getImageData(0, 0, 1, 1).data].slice(0, 3); };
            return { bg: rgb(cs.getPropertyValue('--lm-bg').trim()),
                     hues: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => rgb(cs.getPropertyValue('--lm-' + i).trim())),
                     other: rgb(cs.getPropertyValue('--lm-other').trim()) }; }"""
        for scheme, theme in (("light", None), ("dark", None), ("light", "dark"), ("dark", "light")):
            page.emulate_media(color_scheme=scheme)
            self.open_map()
            if theme:
                page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
                page.wait_for_timeout(100)
            c = page.evaluate(read)
            for i, hue in enumerate(c["hues"] + [c["other"]]):
                self.assertGreaterEqual(contrast(hue, c["bg"]), 3.0, f"{scheme}/{theme}: colour {i + 1} at least 3:1")
            self.assertEqual(len({tuple(h) for h in c["hues"] + [c["other"]]}), 9, "nine different colours")
        self.no_script_errors()

    def test_legend_page_types_are_buttons_that_highlight_a_type(self):
        page = self.page
        self.open_map()
        product = page.locator("#page .lm-legend .lm-type", has_text="Product page")
        expect(product).to_have_text("Product page · 2")      # a type is named, never told by colour alone
        product.click()
        expect(product).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#page [role=status]")).to_have_text("Highlighted: Product page. 2 pages in the page list.")
        expect(page.locator("#page .lm-list > summary")).to_contain_text("Pages of the highlighted types as a list (2")
        page.get_by_role("button", name="Show every page type").click()
        expect(product).to_have_attribute("aria-pressed", "false")
        self.no_script_errors()

    def test_one_page_type_zooms_in_and_the_level_chips_are_buttons(self):
        """FEA-01: a legend entry shows only its type and zooms to it, a way back shows all, a chip zooms to its level."""
        page = self.page
        self.open_map()
        zoom_all = self.view()[0]
        product = page.locator("#page .lm-legend .lm-type", has_text="Product page")
        product.click()
        page.wait_for_timeout(FLY_MS)
        self.assertGreater(self.view()[0], zoom_all * 1.2, "zoomed in on the one page type")
        page.get_by_role("button", name="Show every page type").click()
        page.wait_for_timeout(FLY_MS)
        self.assertAlmostEqual(self.view()[0], zoom_all, places=2)
        chip = page.locator("#page .lm-level button", has_text="Page names")
        chip.click()
        page.wait_for_timeout(FLY_MS)
        expect(chip).to_have_class("on")
        zoomed_in = self.view()[0]
        page.locator("#page .lm-level button", has_text="Page types").click()
        page.wait_for_timeout(FLY_MS)
        self.assertLess(self.view()[0], zoomed_in, "the page types chip zooms out")
        self.no_script_errors()

    # ---------------- UX-17 hover draws only its highlight ----------------

    def test_hover_draws_only_the_highlight(self):
        page = self.page
        self.open_map()
        box = self.canvas.bounding_box()
        page.evaluate("window.__layer = 0; window.__raf = 0")
        for i in range(40):                                   # across the map: dots hovered and left
            page.mouse.move(box["x"] + 40 + i * (box["width"] - 80) / 40, box["y"] + box["height"] / 2 + (i % 7) * 9)
        page.wait_for_timeout(200)
        self.assertEqual(self.counter("__layer"), 0, "no hover drew the whole map again")
        helpers.focus_when_ready(self.canvas)
        page.keyboard.press("+")                              # a zoom does
        page.wait_for_timeout(200)
        self.assertGreaterEqual(self.counter("__layer"), 1)
        self.no_script_errors()

    def test_a_drag_moves_the_drawn_map_and_draws_it_afresh_at_the_end(self):
        page = self.page
        self.open_map()
        self.canvas.scroll_into_view_if_needed()              # the middle of the map must be inside the window to be dragged
        box = self.canvas.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        _, before = self.view()
        page.mouse.move(x, y)
        page.mouse.down()
        page.evaluate("window.__layer = 0")
        for i in range(1, 21):                                # a quick drag: 20 moves
            page.mouse.move(x + i * 6, y + i * 3)
            page.wait_for_timeout(16)
        drawn = self.counter("__layer")
        self.assertLessEqual(drawn, 2, f"a drag's moves do not draw the whole map each ({drawn} of 20)")
        page.mouse.up()
        page.wait_for_timeout(250)
        self.assertGreater(self.counter("__layer"), drawn, "drawn afresh once the drag ends")
        self.assertNotEqual(self.view()[1], before, "the map moved")
        self.no_script_errors()

    # ---------------- BUG-37 ----------------

    def test_no_frame_while_idle_hidden_or_gone(self):
        page = self.page
        self.open_map()
        page.wait_for_timeout(400)
        start = self.counter("__raf")
        page.wait_for_timeout(600)
        self.assertEqual(self.counter("__raf"), start, "idle: no frame")
        page.locator("#page [data-view=pages]").click()       # hidden
        page.wait_for_timeout(300)
        start = self.counter("__raf")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")      # a theme change while hidden
        page.wait_for_timeout(500)
        self.assertLessEqual(self.counter("__raf") - start, 1, "hidden: at most the one frame that found it hidden")
        page.locator("#page [data-view=nav]").click()
        expect(self.canvas).to_be_visible()
        page.get_by_role("button", name="Full page").click()
        page.evaluate("location.hash = '#/disc/crawl'")        # gone, left in full page
        page.wait_for_selector('html[data-ready="1"]', state="attached")
        page.wait_for_timeout(300)
        start = self.counter("__raf")
        page.wait_for_timeout(500)
        self.assertEqual(self.counter("__raf"), start, "gone: no frame")
        self.assertFalse(page.evaluate("document.body.classList.contains('lm-noscroll') || !!document.querySelector('[inert]')"),
                         "leaving in full page gives the screen back")
        self.no_script_errors()

    def test_a_wheel_stops_a_fly_to(self):
        page = self.page
        self.open_map()
        helpers.focus_when_ready(self.canvas)
        for _ in range(3):
            page.keyboard.press("-")
        page.wait_for_timeout(200)
        out = self.view()[0]
        self.pick("shoe")                                     # the fly-to, untouched
        page.wait_for_timeout(FLY_MS)
        flown = self.view()[0]
        self.assertGreater(flown, out)
        page.get_by_role("button", name="Show everything").click()
        page.wait_for_timeout(FLY_MS)
        helpers.focus_when_ready(self.canvas)
        for _ in range(3):
            page.keyboard.press("-")
        box = self.canvas.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        self.pick("shoe")                                     # the same fly-to, a zoom-out on its way
        page.keyboard.down("Control")
        page.mouse.wheel(0, 400)
        page.keyboard.up("Control")
        page.wait_for_timeout(FLY_MS)
        self.assertLess(self.view()[0], flown * 0.8, "the wheel was not undone by the fly-to")
        self.no_script_errors()

    def test_tooltip_follows_a_zoom(self):
        page = self.page
        self.open_map()
        box = self.canvas.bounding_box()
        mid = (box["width"] / 2, box["height"] / 2)
        colors = page.evaluate("""() => { const cs = getComputedStyle(document.querySelector('#page .lm-map'));
            return [1, 2, 3, 4, 5, 6].map((i) => cs.getPropertyValue('--lm-' + i).trim()); }""")
        dots = [d for c in colors for d in page.evaluate(DOTS, c)]
        dots = [d for d in dots if page.evaluate("([x, y]) => document.elementFromPoint(x, y) === document.querySelector('#page canvas.lm-main')",
                                                 [box["x"] + d[0], box["y"] + d[1]])]       # not under the overview or the buttons
        self.assertTrue(dots, "dots found on the map")
        x, y = max(dots, key=lambda d: (d[0] - mid[0]) ** 2 + (d[1] - mid[1]) ** 2)
        self.assertGreater(((x - mid[0]) ** 2 + (y - mid[1]) ** 2) ** .5, 60, "a dot away from the middle")
        tip = page.locator("#page .lm-tip")
        page.mouse.move(box["x"] + x, box["y"] + y)
        expect(tip).to_be_visible()
        name = tip.locator("b").inner_text()
        helpers.focus_when_ready(self.canvas)
        page.keyboard.press("+")                              # the map zooms about its middle: the dot moves away
        page.wait_for_timeout(250)
        if tip.is_visible():
            self.assertNotEqual(tip.locator("b").inner_text(), name, "the tooltip names the page now under the mouse")
        self.no_script_errors()

    def test_links_of_hidden_run_pages_are_not_drawn(self):
        page = self.page
        self.open_map()
        g = page.evaluate("async () => (await fetch('/api/appmap/demo/linkmap')).json()")
        captured = {i for i, v in enumerate(g["nodes"]) if v.get("c")}
        self.assertTrue(captured, "the fixture has a page a test run captured")
        site, run = set(g["site"]), {(g["run"][j], g["run"][j + 1]) for j in range(0, len(g["run"]), 2)}
        edges = [(g["links"][j], g["links"][j + 1]) for j in range(0, len(g["links"]), 2)]
        page_edges = [(a, b) for a, b in edges if a != b and b not in site]
        solid = [(a, b) for a, b in page_edges if (a, b) not in run]
        hidden = [(a, b) for a, b in solid if a not in captured and b not in captured]
        self.assertLess(len(hidden), len(solid), "a link of the captured page that is no run link")
        levels = page.locator("#page .lm-level button.on")
        helpers.focus_when_ready(self.canvas)
        for _ in range(10):                                   # zoomed in: each link drawn
            if levels.inner_text() != "Page types":
                break
            page.keyboard.press("+")
            page.wait_for_timeout(80)
        runs = page.get_by_label("Test-run snapshots")
        page.evaluate("window.__lines = 0")
        runs.uncheck()
        page.wait_for_timeout(250)
        self.assertEqual(self.counter("__lines"), len(hidden), "hidden: no link to or from the run's pages")
        page.evaluate("window.__lines = 0")
        runs.check()
        page.wait_for_timeout(250)
        self.assertEqual(self.counter("__lines"), len(solid) + len(run), "shown: every link, the run's dashed")
        self.no_script_errors()

    def test_a_cancelled_touch_keeps_the_picked_page(self):
        page = self.page
        self.open_map()
        self.pick("shoe")
        expect(self.panel).to_be_visible()
        page.evaluate("""() => { const c = document.querySelector('#page canvas.lm-main');
            const o = { pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: 20, clientY: 20, bubbles: true };
            c.dispatchEvent(new PointerEvent('pointerdown', o)); c.dispatchEvent(new PointerEvent('pointercancel', o)); }""")
        page.wait_for_timeout(150)
        expect(self.panel.locator("h2")).to_have_text("shoes")
        self.no_script_errors()

    def test_sharp_again_on_another_pixel_density(self):
        page = self.page
        self.open_map()
        cdp = self.context.new_cdp_session(page)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 860, "deviceScaleFactor": 2, "mobile": False})
        helpers.focus_when_ready(self.canvas)                                   # the next frame drawn (a zoom) sees the new density
        page.keyboard.press("+")
        page.wait_for_timeout(400)
        w, cw = page.evaluate("[document.querySelector('#page canvas.lm-main').width, document.querySelector('#page canvas.lm-main').clientWidth]")
        self.assertEqual(w, round(cw * 2), "the canvas has two pixels a CSS pixel")
        self.no_script_errors()

    def test_the_map_cannot_be_moved_away(self):
        page = self.page
        self.open_map()
        helpers.focus_when_ready(self.canvas)
        for key in ("ArrowLeft", "ArrowUp"):
            for _ in range(80):
                page.keyboard.press(key)
        page.wait_for_timeout(200)
        x, y = self.view()[1]
        self.assertTrue(-.5 <= x <= 1.5 and -.5 <= y <= 1.5, f"the middle of the view stays near the map ({x}, {y})")
        box = self.canvas.bounding_box()
        page.mouse.move(box["x"] + 50, box["y"] + 50)
        page.mouse.down()
        for i in range(1, 30):
            page.mouse.move(box["x"] + 50 + i * 40, box["y"] + 50 + i * 30)
        page.mouse.up()
        page.wait_for_timeout(200)
        x, y = self.view()[1]
        self.assertTrue(-.5 <= x <= 1.5 and -.5 <= y <= 1.5, f"dragged: still near the map ({x}, {y})")
        self.no_script_errors()

    def test_view_as_html_holds_a_picture_of_the_map(self):
        page = self.page
        self.open_map()
        page.locator("#exportBtn").click()
        with page.expect_download() as dl:
            page.locator("[data-export=html]").click()
        with open(dl.value.path(), encoding="utf-8") as f:
            html = f.read()
        self.assertRegex(html, r'<img class="lm-snap" alt="The link map as shown" src="data:image/png;base64,')
        self.no_script_errors()

    # ---------------- FEA-02 test coverage on the map ----------------

    COV_COLOURS = """() => { const cs = getComputedStyle(document.querySelector('#page .lm-map')), p = document.createElement('canvas').getContext('2d');
        const rgb = (v) => { p.clearRect(0, 0, 1, 1); p.fillStyle = v; p.fillRect(0, 0, 1, 1); return [...p.getImageData(0, 0, 1, 1).data].slice(0, 3); };
        return { bg: rgb(cs.getPropertyValue('--lm-bg').trim()), none: cs.getPropertyValue('--lm-cov-0').trim(), one: cs.getPropertyValue('--lm-cov-1').trim(),
                 bands: [0, 1, 2, 3].map((i) => rgb(cs.getPropertyValue('--lm-cov-' + i).trim())) }; }"""

    def test_coverage_colours_far_apart_and_3_to_1_in_light_and_dark(self):
        """NEW-199: the four bands are hues far apart (the old ones were close blues), in both themes."""
        page = self.page
        for scheme, theme in (("light", None), ("dark", None), ("light", "dark"), ("dark", "light")):
            page.emulate_media(color_scheme=scheme)
            self.open_map()
            if theme:
                page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
                page.wait_for_timeout(100)
            c = page.evaluate(self.COV_COLOURS)
            for i, band in enumerate(c["bands"]):
                self.assertGreaterEqual(contrast(band, c["bg"]), 3.0, f"{scheme}/{theme}: coverage colour {i} at least 3:1")
            for i, one in enumerate(c["bands"]):
                for j in range(i + 1, 4):
                    apart = sum((x - y) ** 2 for x, y in zip(one, c["bands"][j])) ** .5
                    self.assertGreaterEqual(apart, 100, f"{scheme}/{theme}: coverage colours {i} and {j} far apart")
        self.no_script_errors()

    def test_coverage_legend_takes_the_page_types_place_and_a_band_shows_only_its_screens(self):
        """FEA-02 / NEW-199: coloured by coverage, the bands (each with its count of screens) replace the page types at
        the top of the legend, under "Tests reach N of M screens"; a band shows only its screens; a screen no test
        reaches is a hollow dot; the tooltip names the band."""
        page = self.page
        self.open_map()
        g = page.evaluate("async () => (await fetch('/api/appmap/demo/linkmap')).json()")
        none = sum(1 for s in g["screens"] if not s["k"])
        self.assertTrue(0 < none < len(g["screens"]), "the fixture has screens a test reaches and screens none does")
        c = page.evaluate(self.COV_COLOURS)
        self.assertEqual((page.evaluate(DOTS, c["none"]), page.evaluate(DOTS, c["one"])), ([], []),
                         "coloured by page type: no dot in a coverage colour")
        legend, types = page.locator("#page .lm-cov"), page.locator("#page .lm-legend .lm-type").first
        expect(legend).to_be_hidden()
        expect(types).to_be_visible()
        page.get_by_label("Colour by test coverage").check()
        page.wait_for_timeout(250)
        expect(legend).to_be_visible()
        expect(types).to_be_hidden()
        self.assertTrue(page.evaluate("() => document.querySelector('#page .lm-legend').firstElementChild.matches('.lm-cov')"),
                        "the coverage legend at the top")
        expect(legend).to_contain_text(f"Tests reach {g['coverage']['touched']} of {len(g['screens'])} screens")
        no_test = legend.get_by_role("button", name=re.compile("^No test"))
        expect(no_test).to_have_text(f"No test · {none} screen{'' if none == 1 else 's'}")   # named, not told by colour alone
        rings = page.evaluate(DOTS, c["none"])
        self.assertTrue(rings, "the screens no test reaches in their colour")
        self.assertTrue(page.evaluate(DOTS, c["one"]), "a screen one test reaches in its own")
        hollow = page.evaluate("""([x, y]) => { const c = document.querySelector('#page canvas.lm-main'), d = c.width / c.clientWidth;
            return [...c.getContext('2d').getImageData(Math.round(x * d), Math.round(y * d), 1, 1).data].slice(0, 3); }""", rings[0])
        self.assertLess(sum(abs(a - b) for a, b in zip(hollow, c["bg"])), 12, "a screen no test reaches: a hollow dot")
        box = self.canvas.bounding_box()
        x, y = page.evaluate(DOTS, c["one"])[0]
        page.mouse.move(box["x"] + x, box["y"] + y)
        expect(page.locator("#page .lm-tip")).to_contain_text("Tests that reach this screen: 1 (1 test)")
        page.mouse.move(box["x"] + 2, box["y"] + box["height"] - 2)
        no_test.click()
        expect(no_test).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#page [role=status]")).to_have_text(f"{none} screen{'' if none == 1 else 's'} shown: No test.")
        page.wait_for_timeout(250)
        self.assertEqual(page.evaluate(DOTS, c["one"]), [], "only the screens no test reaches are left")
        self.assertTrue(page.evaluate(DOTS, c["none"]))
        no_test.click()
        page.wait_for_timeout(250)
        self.assertTrue(page.evaluate(DOTS, c["one"]), "every screen back")
        page.get_by_label("Colour by test coverage").uncheck()
        expect(types).to_be_visible()
        self.no_script_errors()

    def test_a_test_runs_snapshot_shows_on_its_pages_dot_and_its_test_reaches_the_screen(self):
        """NEW-200: the cart's snapshot is no dot: the cart's panel lists it and counts its test; coverage counts
        screens (the receipt, which no crawled page matches, is one of its own)."""
        page = self.page
        self.open_map()
        g = page.evaluate("async () => (await fetch('/api/appmap/demo/linkmap')).json()")
        by = {v["f"]: v for v in g["nodes"]}
        self.assertNotIn("captured-buy-2", by, "a snapshot of a crawled page: no dot of its own")
        self.assertEqual((by["cart"].get("k"), by["cart"].get("r")), (1, [{"test": "buy", "step": "2"}]))
        self.assertEqual((g["coverage"]["screens"], g["coverage"]["touched"]), (6, 3), "home, the cart and the receipt")
        self.pick("cart")
        expect(self.panel).to_contain_text("Tests that reach this screen: 1 (1 test)")
        expect(self.panel).to_contain_text("1 test-run snapshot")
        expect(self.panel).to_contain_text('Test "buy", step 2')
        page.get_by_label("Colour by test coverage").check()
        expect(page.locator("#page .lm-cov")).to_contain_text("Tests reach 3 of 6 screens")
        self.no_script_errors()

    def test_level_chips_hide_the_map_under_them_in_light_and_dark(self):
        """Seen on a screenshot: in dark the chosen level chip's soft tint let a dot and links show through it."""
        page = self.page
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            self.open_map()
            # the colour under any tint: an opaque one hides the map
            solid = page.evaluate("""() => [...document.querySelectorAll('#page .lm-level button')].map((s) => {
                const x = document.createElement('canvas').getContext('2d');
                x.fillStyle = getComputedStyle(s).backgroundColor; x.fillRect(0, 0, 1, 1);
                return x.getImageData(0, 0, 1, 1).data[3] === 255; })""")
            self.assertEqual(solid, [True, True, True], f"{scheme}: every level chip opaque")
        self.no_script_errors()


class NotesTests(unittest.TestCase):
    def test_application_map_asks_nobody_to_type_a_command(self):
        """UX-03: the note of a crawl without link counts gives a plain instruction and a button, no command."""
        text = (UI / "js" / "views" / "appmap.js").read_text(encoding="utf-8")
        for word in ("python", ".py", "--page-summary", "venv"):
            self.assertNotIn(word, text)
        self.assertIn('href="#/disc/crawl">Go to Crawl jobs</a>', text)

    def test_picture_download_uses_the_shared_helpers(self):
        """FEA-07: a PNG of the current view sits beside the other downloads and reuses the canvas picture
        function of the HTML export and the shared file saver."""
        tools = (UI / "js" / "views" / "maptools.js").read_text(encoding="utf-8")
        linkmap = (UI / "js" / "views" / "linkmap.js").read_text(encoding="utf-8")
        self.assertIn('data-md="picture"', tools)
        self.assertIn('from "./linkmap.js"', tools)
        self.assertIn('canvasPng(c, getComputedStyle(c.closest(".lm-map")', tools)   # the map's own background, as shown
        self.assertIn("link-map-${app}.png", tools)
        self.assertEqual(tools.count("createObjectURL"), 0, "saving goes through list.js saveFile")
        self.assertEqual(linkmap.count("function canvasPng"), 1, "one picture-making place")
        self.assertNotIn("c.toDataURL", linkmap.split("export function linkMap")[1])
        self.assertIn("canvasPng(c)", linkmap)


if __name__ == "__main__":
    unittest.main()
