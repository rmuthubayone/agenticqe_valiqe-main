"""
Element visibility: whether a person can see and use a scanned element,
for the element catalog (which leaves the unwanted ones out) and the
crawler (which does not act on them).

    guess(element, width, height, acted)   the class from what a scan recorded:
                                           the element, its largest size over the
                                           page's states and the crawler's results
                                           of acting on it
    measure(page, scan)                    facts the live page gives about each
                                           scanned element (computed style, clipping,
                                           off-page, on top at its centre, in the
                                           layout): {element key: facts}
    classify(element, facts)               the class from measured facts (None: not
                                           measured; use guess)
    most_visible(classes)                  of an element's classes over a page's
                                           states, the one a person sees most of

Classes:
    visible        a normal element
    small          drawn, under SMALL_PX, but a real control or text (carousel
                   dots, an icon close button, a superscript)
    not displayed  0 px in every state: in the page but not shown, such as a
                   link of a menu that was not opened
    on focus       an in-page anchor shown only when tabbed to (a skip link)
    screen reader  text for screen readers only: clipped to a pixel or a live
                   region (role status / alert, aria-live)
    helper         a site script's element no person uses: tiny, no visible
                   text, outside the page layout (straight in <body>) or named
                   like a code token (ftr-tmp-input)

HIDDEN: the classes a person never sees; the catalog leaves them out and the
crawler does not act on them. A small element the crawler acted on with an
effect (a new state, a followed link) is real, unless it is plainly a helper
(no text, straight in <body> or named like a code token).

The crawler measures each state as it records it (scans/<n>.visibility.json,
VISIBILITY_FILE) and does not act on HIDDEN elements; crawls made before that
have no measurements, and guess() reads their scans.

Usage:
    from element_visibility import guess, HIDDEN
    if guess(scan_entry["element"], 8, 6, set()) in HIDDEN: ...
    facts = measure(page, scan)          # a Playwright page in the scan's state
    cls = classify(element, facts[key]) or guess(element, w, h)
"""

import re


# ============================================================
# Configuration
# ============================================================

SMALL_PX = 10          # under this wide or high: a helper, screen-reader text or a small control
PIXEL_PX = 2           # at most this wide and high: clipped to a pixel (screen-reader only)

VISIBLE, SMALL, NOT_DISPLAYED, ON_FOCUS = "visible", "small", "not displayed", "on focus"
SCREEN_READER, HELPER = "screen reader", "helper"
HIDDEN = frozenset({SCREEN_READER, HELPER})
# Most seen first: an element in several states of a page takes the first of its classes here.
RANK = (VISIBLE, SMALL, ON_FOCUS, NOT_DISPLAYED, SCREEN_READER, HELPER)
VISIBILITY_FILE = "{n}.visibility.json"     # next to scans/<n>.scan.json

# Crawler results showing the element does something: the action reached a state, or the link was followed.
EFFECT_STATUSES = frozenset({"ok", "link"})


# ============================================================
# Element facts
# ============================================================

CONTROL_TAGS = frozenset({"a", "button", "input", "select", "textarea", "summary"})
CONTROL_ROLES = frozenset({
    "button", "link", "checkbox", "combobox", "listbox", "menuitem", "menuitemcheckbox",
    "menuitemradio", "option", "radio", "searchbox", "slider", "spinbutton", "switch", "tab",
    "textbox", "treeitem",
})
LIVE_ROLES = frozenset({"status", "alert", "log", "marquee", "timer"})
ICON_CHARS = re.compile("[-]")                        # an icon font's glyphs
CODE_TOKEN = re.compile(r"^[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+$")    # ftr-tmp-input, js_price_min


def _text(element):
    return " ".join(ICON_CHARS.sub("", str(element.get("text") or "")).split())


def _name(element):
    return " ".join(ICON_CHARS.sub("", str(element.get("accessibleName") or "")).split())


def is_control(element):
    return element.get("role") in CONTROL_ROLES or str(element.get("tag") or "").lower() in CONTROL_TAGS


def is_icon_control(element):
    """A control drawn as an icon font glyph (a close button's x)."""
    raw = f"{element.get('accessibleName') or ''}{element.get('text') or ''}"
    return is_control(element) and bool(ICON_CHARS.search(raw))


def is_in_page_anchor(element):
    href = str(element.get("href") or (element.get("attributes") or {}).get("href") or "")
    return str(element.get("tag") or "").lower() == "a" and href.startswith("#") and len(href) > 1


def is_live_region(element):
    return element.get("role") in LIVE_ROLES or "aria-live" in (element.get("attributes") or {})


# ============================================================
# Classification
# ============================================================

def guess(element, width, height, acted=()):
    """
    The class of a scanned element from the scan alone: element (the scan's
    "element"), width / height (its largest over the page's states; None when
    no state measured it) and acted (the crawler's statuses acting on it).
    """
    if width is None or height is None:
        return VISIBLE
    if not (width and height):
        return ON_FOCUS if is_in_page_anchor(element) else NOT_DISPLAYED
    if width >= SMALL_PX and height >= SMALL_PX:
        return VISIBLE
    if (width <= PIXEL_PX and height <= PIXEL_PX) or is_live_region(element):
        return SCREEN_READER
    text, name = _text(element), _name(element)
    outside_layout = (element.get("parent") or {}).get("tag") == "body"
    if not text and (outside_layout or CODE_TOKEN.match(name)):
        # A helper even when acting on it changed something (typing into it can).
        return HELPER
    if set(acted) & EFFECT_STATUSES:
        return SMALL
    if is_icon_control(element) or (is_control(element) and name) or text:
        return SMALL
    return HELPER


def most_visible(classes):
    found = [c for c in classes if c in RANK]
    return min(found, key=RANK.index) if found else None


# ============================================================
# Measuring the live page
# ============================================================

# For each [key, cssPath]: the element's facts, or null when the path finds nothing
# (in a frame or a shadow root, or gone). Style facts look at the element and its
# ancestors: a hidden or transparent container hides what is in it.
MEASURE_JS = r"""
(items) => {
  const out = {};
  const docW = Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0);
  const docH = Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const sx = window.scrollX, sy = window.scrollY, vw = window.innerWidth, vh = window.innerHeight;
  for (const [key, path] of items) {
    let el = null;
    try { el = path ? document.querySelector(path) : null; } catch (e) { el = null; }
    if (!el) { out[key] = null; continue; }
    const r = el.getBoundingClientRect();
    const own = getComputedStyle(el);
    let hidden = own.display === "none" || own.visibility === "hidden" || own.visibility === "collapse";
    let transparent = false;
    // What is left of its box inside the containers that clip their content (a closed menu of
    // 0 height, a carousel's slides beyond its window): nothing left is not displayed.
    let vl = r.left, vt = r.top, vr = r.right, vb = r.bottom;
    for (let a = el; a && a.nodeType === 1; a = a.parentElement) {
      const st = a === el ? own : getComputedStyle(a);
      if (st.display === "none") hidden = true;
      if (Number(st.opacity) === 0) transparent = true;
      if (a !== el && (st.overflowX !== "visible" || st.overflowY !== "visible")) {
        const c = a.getBoundingClientRect();
        if (st.overflowX !== "visible") { vl = Math.max(vl, c.left); vr = Math.min(vr, c.right); }
        if (st.overflowY !== "visible") { vt = Math.max(vt, c.top); vb = Math.min(vb, c.bottom); }
      }
    }
    const clippedOut = r.width > 0 && r.height > 0 && (vr - vl <= 0 || vb - vt <= 0);
    const clip = own.clip || "", clipPath = own.clipPath || "";
    const clipped = /rect\(\s*0(px)?[\s,]+0(px)?[\s,]+0(px)?[\s,]+0(px)?\s*\)/.test(clip)
      || /inset\(\s*(50%|100%)/.test(clipPath)
      || (r.width <= 2 && r.height <= 2 && r.width > 0 && own.overflow === "hidden");
    const left = r.left + sx, top = r.top + sy;
    const offPage = r.width > 0 && r.height > 0
      && (left + r.width <= 0 || top + r.height <= 0 || left >= docW || top >= docH);
    let onTop = null;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (r.width > 0 && r.height > 0 && cx >= 0 && cy >= 0 && cx < vw && cy < vh) {
      const hit = document.elementFromPoint(cx, cy);
      onTop = !!hit && (hit === el || el.contains(hit) || hit.contains(el));
    }
    out[key] = {
      w: Math.round(r.width), h: Math.round(r.height), hidden, transparent, clipped, clipped_out: clippedOut,
      off_page: offPage,
      on_top: onTop, in_layout: el.offsetParent !== null || own.position === "fixed",
      in_body: el.parentElement === document.body,
    };
  }
  return out;
}
"""


def measure(page, scan):
    """{element key: facts} of a scan's elements on the live page (a key with None:
    its css path found nothing). {} when the page cannot be measured."""
    items = [[e.get("key"), (e.get("element") or {}).get("cssPath")]
             for e in scan.get("elements") or [] if isinstance(e, dict) and e.get("key")]
    if not items:
        return {}
    try:
        return page.evaluate(MEASURE_JS, items) or {}
    except Exception:
        return {}


def classify(element, facts):
    """The class of an element from its measured facts (measure); None when it was not measured."""
    if not isinstance(facts, dict):
        return None
    w, h = facts.get("w") or 0, facts.get("h") or 0
    words = bool(_text(element) or _name(element))
    if facts.get("hidden") or facts.get("transparent") or facts.get("clipped_out") or not (w and h):
        # Hidden by style, no box or clipped out by its container: shown by something the crawl
        # did not do (opening a menu, tabbing to it, sliding a carousel); a transparent native
        # input under a drawn checkbox is the same.
        return ON_FOCUS if is_in_page_anchor(element) else NOT_DISPLAYED
    if facts.get("clipped"):
        return SCREEN_READER if words else HELPER
    if facts.get("off_page"):
        if is_in_page_anchor(element):
            return ON_FOCUS
        return SCREEN_READER if words else HELPER
    return guess(dict(element, parent={"tag": "body"}) if facts.get("in_body") else element, w, h)
