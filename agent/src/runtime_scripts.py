"""
Runtime scripts: what every generated test's runtime does in the page, whatever its framework - the page scripts a
click as a user, a popup closed on top of the element and a page settling run (JavaScript), and the settings they
are built with. Each runtime takes them from here (the Robot runtime keywords, robot_runtime.py; the script
runtimes' support files, script_publisher.py), so all runtimes act alike.

The settings are the platform's to change (its agent settings, the generated suite's group): written to
QE_AGENT_OVERRIDES under this file's name, or under "robot_generator.py", where they were set before.
"""

from qe_common import overrides_for

# Browser session defaults (overridable with --variable).
DEFAULT_TIMEOUT = "30s"
DEFAULT_BROWSER_CHANNEL = "chromium"

# Where the element's centre is and what is on top of it there: itself,
# a neighbour inside its own box (up to 3 levels up: a rotating
# placeholder over a search field, a label over a styled button) or
# something else (a popup, a banner). The crawler clicks the same way.
# Something else on its centre but not on all of it (a chat bubble over a
# wide button's end): "part", with a spot of the element that shows -
# where a user clicks it.
SPOT_SCRIPT = (
    # Scrolled at once: a page that scrolls smoothly would still be moving
    # when the spot is measured, and the click would land elsewhere.
    '(el) => { el.scrollIntoView({block: "center", inline: "center", behavior: "instant"}); '
    "const r = el.getBoundingClientRect(); let x = r.left + r.width / 2, y = r.top + r.height / 2; "
    'const top = document.elementFromPoint(x, y); let cover = "other"; '
    'if (top && (top === el || el.contains(top))) { cover = "self"; } '
    # Its own label on top (a styled checkbox): a click there acts on it.
    'else if (top && top.closest("label") && (top.closest("label").control === el '
    '|| top.closest("label").contains(el))) { cover = "neighbour"; } '
    'else if (top && !top.closest("a, button, input, select, textarea, [role=button], [role=link], [role=tab], '
    '[role=menuitem]")) { const c = top.getBoundingClientRect(); '
    "const inside = c.left >= r.left - 4 && c.right <= r.right + 4 && c.top >= r.top - 4 && c.bottom <= r.bottom + 4; "
    "let box = el.parentElement; "
    "for (let i = 0; inside && i < 3 && box && box !== document.body; i++, box = box.parentElement) "
    '{ if (box.contains(top)) { cover = "neighbour"; break; } } } '
    'if (cover === "other") { for (const fy of [0.5, 0.3, 0.7]) { for (const fx of [0.3, 0.7, 0.15, 0.85, 0.5]) { '
    "const px = r.left + r.width * fx, py = r.top + r.height * fy; "
    "if (px < 0 || py < 0 || px >= innerWidth || py >= innerHeight) continue; "
    "const hit = document.elementFromPoint(px, py); "
    'if (hit && (hit === el || el.contains(hit))) { cover = "part"; x = px; y = py; break; } } '
    'if (cover === "part") break; } } '
    "return {cover: cover, x: x, y: y}; }"
)

# While something else is on top (a dialog closing, a page loading),
# Click As User looks again: this many times, this long apart.
COVER_CHECKS = 20
COVER_PAUSE = "0.5s"

# After a click the page settles as the crawler lets it (crawler.settle):
# the fetch / XHR calls the click started are answered (at most
# SETTLE_NETWORK_MS: analytics calls may stay open), then no element is
# added or removed for SETTLE_QUIET_MS; SETTLE_MAX_MS in all. A click
# that opens another page waits for it to load. A size chosen while the
# page still updates for it no longer loses the next click (Add to Bag).
SETTLE_QUIET_MS = 500
SETTLE_NETWORK_MS = 5000
SETTLE_MAX_MS = 10000

# Comments in a generated test: one line per step, "# Step N: <its
# words>" (an added check that could not be built says "not automated" on
# that line; a step whose element was not found fails in one line). The
# build's notes of a step - why it is not automated, warnings, evidence,
# suggestions, near misses, unverified pre-actions - are the step's "notes"
# in the test model and the build's report, never the test's lines (owner
# rule RUL-11), whatever this setting says ("full" is read for older
# settings only and changes nothing).
TEST_COMMENTS = "steps"

# Values set in the QE platform (QE_AGENT_OVERRIDES), if any, replace the
# constants above before anything is built from them (CLICK_AS_USER, the support files).
_SET = overrides_for(("robot_generator.py", "runtime_scripts.py"), {"DEFAULT_TIMEOUT": DEFAULT_TIMEOUT,
    "DEFAULT_BROWSER_CHANNEL": DEFAULT_BROWSER_CHANNEL, "COVER_CHECKS": COVER_CHECKS,
    "COVER_PAUSE": COVER_PAUSE, "TEST_COMMENTS": TEST_COMMENTS})
DEFAULT_TIMEOUT = _SET["DEFAULT_TIMEOUT"]
DEFAULT_BROWSER_CHANNEL = _SET["DEFAULT_BROWSER_CHANNEL"]
COVER_CHECKS = _SET["COVER_CHECKS"]
COVER_PAUSE = _SET["COVER_PAUSE"]
TEST_COMMENTS = _SET["TEST_COMMENTS"]

# The page's fetch / XHR calls, counted from here on: returns a mark
# (installed once per page; the calls are the page's own, unchanged).
MARK_SCRIPT = (
    "() => { let n = window.__qeNet; if (!n) { n = window.__qeNet = {seq: 0, live: new Set()}; "
    "const track = () => { const id = ++n.seq; n.live.add(id); return () => n.live.delete(id); }; "
    "const f = window.fetch; if (f) { window.fetch = function () { const done = track(); "
    "return f.apply(this, arguments).finally(done); }; } "
    "const send = XMLHttpRequest.prototype.send; XMLHttpRequest.prototype.send = function () { "
    'const done = track(); this.addEventListener("loadend", done, {once: true}); '
    "return send.apply(this, arguments); }; } return n.seq; }"
)


def settle_script(quiet_ms=None, network_ms=None, max_ms=None):
    """Resolves once the calls started after the mark are answered and the DOM is quiet (mark null: DOM only)."""

    quiet_ms = SETTLE_QUIET_MS if quiet_ms is None else quiet_ms
    network_ms = SETTLE_NETWORK_MS if network_ms is None else network_ms
    max_ms = SETTLE_MAX_MS if max_ms is None else max_ms
    return (
        "(mark) => new Promise((resolve) => { const n = window.__qeNet; const start = Date.now(); let last = start; "
        "const seen = new MutationObserver((records) => { "
        "if (records.some((r) => r.addedNodes.length || r.removedNodes.length)) last = Date.now(); }); "
        "seen.observe(document.documentElement, {childList: true, subtree: true}); "
        "const tick = () => { const now = Date.now(); "
        "const busy = !!n && mark !== null && Array.from(n.live).some((id) => id > mark) "
        f"&& now - start < {int(network_ms)}; "
        f"if ((!busy && now - last >= {int(quiet_ms)}) || now - start >= {int(max_ms)}) "
        "{ seen.disconnect(); resolve(now - start); } else { setTimeout(tick, 50); } }; setTimeout(tick, 100); })"
    )


# A popup on top of the element (a cookie banner over a bag's button):
# going up from what is on top, the first box that does not hold the
# element and holds a control named like one the crawl closed popups with
# (crawl reports "popups_closed") gets that control clicked. Returns its
# name, or "" (nothing on top, or nothing known to close it). A popup the
# element is in (a step inside the popup) is never closed.
UNCOVER_SCRIPT = (
    '(el, names) => { const norm = (s) => (s || "").toLowerCase().split(/[ ]+/).join(" ").trim(); '
    "const r = el.getBoundingClientRect(); "
    "let box = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); "
    "for (; box && box !== document.body && box !== document.documentElement; box = box.parentElement) { "
    'if (box === el || box.contains(el) || el.contains(box)) return ""; '
    'for (const c of box.querySelectorAll("button, a, [role=button], input[type=button], input[type=submit]")) { '
    'const name = norm(c.getAttribute("aria-label") || c.innerText || c.value); '
    "if (name && names.includes(name) && c.getClientRects().length) { c.click(); return name; } } } "
    'return ""; }'
)
