"""One action on a page: finding the element, hovering, making it editable, performing it."""

import json
import re
import time
import secret_values
from crawl_common import _flatten, _name, log, UNUSABLE_SELECTOR_KINDS
from crawl_compare import collection_columns
from crawl_frames import FRAME_HOP
from crawl_secrets import resolve_secrets
from crawl_words import words_of


# ============================================================
# M2: one action -> settle -> rescan -> transition
# ============================================================

# Settling after an action (milliseconds). Overridable per call / config
# ("limits": {"action_timeout_ms", "quiet_ms", "network_wait_ms"}).
SETTLE_DEFAULTS = {
    "action_timeout_ms": 30000,  # whole settle, navigation included
    "quiet_ms": 500,             # DOM without element insertions / removals
    "network_wait_ms": 5000,     # waiting for the action's fetch / XHR calls
    "pre_action_wait_ms": 3000,  # a pre_action's target, once the session is saved
    "popup_wait_ms": 3000,       # first page open: how long popups may take to show
    "element_wait_ms": 5000,     # a crawl action's target to become visible / clickable
    "precheck_ms": 1000,         # the check that a target can be acted on (0: no check)
    "stable_wait_ms": 0,         # after a page open: scroll it once, then wait until it stops changing (0: no;
                                 # pages keeping their popups: 10000 unless set)
    "offline_wait_minutes": 30,  # no internet / server refusing (HTTP 429, 5xx): wait this long, then fail the page
                                 # (a 5xx while the start page answers is the page's own: PAGE_ERROR_ATTEMPTS)
    "frozen_ms": 15000,          # a page whose scripts do not answer this long is given up (0: no check)
    "scroll_rounds": 5,          # after a page open: scroll to its end while it grows (more rows load), at most
                                 # this many times (0: never; load_on_scroll)
    "scroll_wait_ms": 1000,      # how long one scroll to the end waits for the page to grow
}

# Network calls the page makes on its own (analytics beacons, long polls)
# can stay open; after network_wait_ms the settle carries on without them.
_NETWORK_TYPES = ("xhr", "fetch")

# After a navigation the scan needs the DOM, not every image: wait for
# DOMContentLoaded, then the page's own requests and a quiet DOM (settle).
NAVIGATION_READY = "domcontentloaded"

# Waits until the DOM has had no element inserted or removed for quietMs,
# or until maxMs. Text-only changes (tickers, clocks) and attribute
# changes (animations, carousels) do not count: they never "settle".
_QUIET_SCRIPT = """
async ({ quietMs, maxMs }) => {
  const start = performance.now();
  let last = start;
  let mutations = 0;
  const observer = new MutationObserver((records) => {
    for (const r of records) {
      const nodes = [...r.addedNodes, ...r.removedNodes];
      if (nodes.some((n) => n.nodeType === 1)) { last = performance.now(); mutations++; return; }
    }
  });
  observer.observe(document, { childList: true, subtree: true });
  return await new Promise((resolve) => {
    const tick = () => {
      const now = performance.now();
      if (now - last >= quietMs || now - start >= maxMs) {
        observer.disconnect();
        resolve({ quiet: now - last >= quietMs, waited_ms: Math.round(now - start), mutations });
      } else {
        setTimeout(tick, 50);
      }
    };
    setTimeout(tick, 50);
  });
}
"""

_INPUT_REF_RE = re.compile(r"\$\{(\w+)\}")


def _option(options, name):
    return (options or {}).get(name, SETTLE_DEFAULTS[name])


def _with_inputs(value, inputs):
    """'${search}' -> inputs['search']; unknown names are left as they are."""

    if not isinstance(value, str):
        return value

    return _INPUT_REF_RE.sub(lambda m: str((inputs or {}).get(m.group(1), m.group(0))), value)


# ------------------------------------------------------------
# Targets
# ------------------------------------------------------------

def element_selector(element):
    """
    The selector to act on a scanned element with: the first unique,
    non-positional selector in the scanner's ranked list, else the first
    unique one, else a role + name selector, else the CSS path.
    """

    flat = _flatten(element)
    selectors = [s for s in flat.get("selectors") or [] if isinstance(s, dict) and s.get("selector")]

    for selector in selectors:
        if selector.get("unique") is True and selector.get("kind") not in UNUSABLE_SELECTOR_KINDS:
            return selector["selector"]

    for selector in selectors:
        if selector.get("unique") is True:
            return selector["selector"]

    by_role = flat.get("getByRole") or {}
    if by_role.get("role") and by_role.get("name"):
        return f"role={by_role['role']}[name={json.dumps(by_role['name'])}s]"

    return flat.get("cssPath")


# role=link[name=/Read Today's News/i]: the scan's role selector with a name
# pattern. Playwright misreads an apostrophe in the pattern once ">> nth=0"
# follows (.first), so it is run as get_by_role with a compiled pattern.
_ROLE_PATTERN_RE = re.compile(r"^role=([\w-]+)\[name=/(.*)/([a-z]*)\]$", flags=re.DOTALL)


def _selector_locator(page, selector):
    """page.locator(selector).first; a role selector with a name pattern through get_by_role."""

    match = _ROLE_PATTERN_RE.match(selector)
    if match:
        role, pattern, flags = match.groups()
        try:
            # "\/" kept: Python reads it as "/", Playwright needs it escaped.
            name = re.compile(pattern, flags=re.IGNORECASE if "i" in flags else 0)
        except re.error:
            name = None
        if name is not None:
            return page.get_by_role(role, name=name).first
    return page.locator(selector).first


FALLBACK_WAIT_S = 5.0    # a target with fallbacks: how long its selector or a fallback may take to show


def _healed_locator(page, selector, fallbacks, wait_s=FALLBACK_WAIT_S):
    """
    The selector's locator when it finds an element; else the first
    fallback finding exactly one (a recorded step whose element's name
    changed: "Sign In" for "Sign In Create Account"). Polled up to wait_s,
    then the selector's (the action then fails as before).
    """

    def count(candidate):
        try:
            return page.locator(candidate).count()
        except Exception:
            return 0

    deadline = time.monotonic() + wait_s
    while True:
        if count(selector):
            return _selector_locator(page, selector)
        fallback = next((f for f in fallbacks if count(f) == 1), None)
        if fallback is not None:
            log(f"  {selector!r} finds nothing: its fallback {fallback!r} is used")
            return _selector_locator(page, fallback)
        if time.monotonic() >= deadline:
            return _selector_locator(page, selector)
        time.sleep(0.25)


def locator_for(page, target):
    """
    A Playwright locator for an action target:
        {"css": selector}                Playwright selector string
                                         ("fallbacks": [selectors] when it finds nothing)
        {"role": r, "name": n}           get_by_role (exact with "exact": true)
        {"text": t}                      get_by_text
        {"element": scanned element}     its best selector (element_selector)
    The first match is used. "frame": iframe selector (or element.frame)
    looks inside that iframe.
    """

    if not isinstance(target, dict):
        raise ValueError(f"action target must be an object, got {target!r}")

    frame = target.get("frame") or (target.get("element") or {}).get("frame")
    for hop in str(frame).split(FRAME_HOP) if frame else ():
        page = page.frame_locator(hop.strip())     # a frame path: each iframe inside the one before

    if "css" in target:
        if target.get("fallbacks"):
            return _healed_locator(page, target["css"], target["fallbacks"])
        return _selector_locator(page, target["css"])

    if "role" in target:
        return page.get_by_role(target["role"], name=target.get("name"),
                                exact=bool(target.get("exact"))).first

    if "text" in target:
        return page.get_by_text(target["text"], exact=bool(target.get("exact"))).first

    if "element" in target:
        selector = element_selector(target["element"])
        if not selector:
            raise ValueError("scanned element has no usable selector")
        return _selector_locator(page, selector)

    raise ValueError(f"unknown action target {target!r}")


# Where a control's centre is, and what is on top of it there: the control
# itself, a neighbour inside its own box (up to 3 levels up: a placeholder
# text over a search field, a label over a styled button), or something
# else (a popup, a sticky header).
_SPOT_SCRIPT = """
el => {
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const top = document.elementFromPoint(x, y);
  if (!top) return {x, y, cover: "other"};
  if (top === el || el.contains(top)) return {x, y, cover: "self"};
  // A placeholder / label is no control of its own (a slide on top of
  // another slide is: its button would get the click) ...
  if (top.closest("a, button, input, select, textarea, [role=button], [role=link], [role=tab], [role=menuitem]")) {
    return {x, y, cover: "other"};
  }
  // ... and lies within the control's own box; a banner does not.
  const c = top.getBoundingClientRect(), slack = 4;
  if (c.left < r.left - slack || c.right > r.right + slack || c.top < r.top - slack || c.bottom > r.bottom + slack) {
    return {x, y, cover: "other"};
  }
  let box = el.parentElement;
  for (let i = 0; i < 3 && box && box !== document.body; i++, box = box.parentElement) {
    if (box.contains(top)) return {x, y, cover: "neighbour"};
  }
  return {x, y, cover: "other"};
}
"""


def covered_by_neighbour(locator, timeout_ms=1000):
    """
    The control's centre {x, y} when a neighbour inside its own box sits
    on top of it (a rotating placeholder over a search field), else None.
    """

    try:
        locator.scroll_into_view_if_needed(timeout=timeout_ms)
        spot = locator.evaluate(_SPOT_SCRIPT)
    except Exception:
        return None
    return spot if spot and spot.get("cover") == "neighbour" else None


def _click_covered_spot(page, locator, timeout_ms):
    """
    A click a neighbour on top intercepts goes to the control's spot, as
    a user's click does (the neighbour is part of the control: the page's
    own handler opens it). False when the control is not covered that way.
    """

    spot = covered_by_neighbour(locator, min(1000, timeout_ms))
    if spot is None:
        return False
    page.mouse.click(spot["x"], spot["y"])
    return True


_MARK_IGNORED = """([paths, selectors]) => paths.map((path) => {
  try {
    const el = path && document.querySelector(path);
    return !!el && selectors.some((s) => { try { return !!el.closest(s); } catch (e) { return false; } });
  } catch (e) { return false; }
})"""


def mark_ignored(page, scan, selectors):
    """
    Marks the scan's elements inside a config ignore_selectors match
    ("ignoredInState": true): they are left out of the state id and of
    what an action changed. Returns the scan.
    """

    if not selectors:
        return scan
    entries = [entry for entry in scan.get("elements", [])
               if not (entry.get("element") or {}).get("frame") and (entry.get("element") or {}).get("cssPath")]
    try:
        flags = page.evaluate(_MARK_IGNORED, [[entry["element"]["cssPath"] for entry in entries], list(selectors)])
    except Exception:
        return scan
    for entry, flag in zip(entries, flags):
        if flag:
            entry["element"]["ignoredInState"] = True
    return scan


# ------------------------------------------------------------
# Text pass: plain text the page scan leaves out
# ------------------------------------------------------------
#
# The scanner (page_scanner.py) records controls, headings, dialogs and
# alerts, never plain text: a price, "1 item in your cart", an order
# total. After each scan the crawler adds short visible texts outside
# those elements (config "text_pass", default on), described by the
# scanner's own profile code in the page (__recProfile.describe) and built
# into entries by its scan builder, so they have the recorder shape and
# selectors. They are marked "textPass": they are no state (left out of
# the state id and of what an action changed: a price may change), the
# crawler never acts on them, and the locator uses them only for Read,
# Verify and Wait steps.
#
# NEW-125: every kind of text gets its place, so no one table uses up the
# room (kept_texts): messages first - a text in an alert, a status or a
# live region, or in an element whose class / id / test id has one of
# crawl_words.json's "message_words" (a banner, a notice) - then the other
# texts (the first of each kind before the second of any, as the crawler
# orders its actions; texts with a digit first), with a repeated table or list
# (crawl_compare.collection_columns, the crawler's repeated-collection
# rule) counted once per column: at most text_pass_max of these. The
# collections' other items are kept after them while the page has room
# (text_pass_described in all, the most the page script describes). The
# page script first lists the texts it found with their tag paths, and the
# same rule chooses which of them it describes (NEW-144: a grid of plain
# divs, rows no tr / li marks, is counted once per column there too). The
# settings a scan was made with are in its meta ("textPassSettings"), so
# a saved page made with settings that recorded less is refreshed
# (recorded_less).

TEXT_PASS_MAX = 80
TEXT_PASS_MAX_LENGTH = 80
TEXT_PASS_DESCRIBED = 3         # times text_pass_max: the most texts described and kept in all
TEXT_PASS_VERSION = 3           # the text pass's rule: 2 gives every kind of text its place (NEW-125), 3 in the
                                # page script's choice too (NEW-144)

_TEXT_PASS_FIND = r"""(options) => {
  const P = self.__recProfile, F = self.__agentScanFile;
  if (!P || !F) return '[]';
  const scanned = 'a,button,input,select,textarea,option,label,summary,h1,h2,h3,h4,h5,h6,' +
    '[role=button],[role=link],[role=heading],[role=option],[role=tab],[role=menuitem],[role=checkbox],' +
    '[role=radio],[role=switch],[role=combobox],[role=textbox],[role=searchbox],script,style,noscript,template,svg';
  const own = (el) => [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const shown = (el) => {
    if (!el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity) !== 0;
  };
  const words = (options.messageWords || []).map((w) => String(w).toLowerCase()).filter(Boolean);
  const row = (el) => !!el.closest('tr,li,[role=row],[role=listitem]');
  const message = (el) => {
    if (row(el)) return false;
    for (let n = el, up = 0; n && n.nodeType === 1 && up < 3; n = n.parentElement, up++) {
      const role = (n.getAttribute('role') || '').toLowerCase();
      if (role === 'alert' || role === 'status' || n.hasAttribute('aria-live')) return true;
      const names = [n.id, n.getAttribute('class'), n.getAttribute('data-testid')].join(' ').toLowerCase();
      if (words.some((w) => names.includes(w))) return true;
    }
    return false;
  };
  const found = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('body *')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      if (el.closest(scanned)) continue;
      const text = own(el);
      const whole = (el.innerText || '').replace(/\s+/g, ' ').trim();
      if (!text || whole.length > options.maxLength || !shown(el)) continue;
      found.push({ el, digit: /\d/.test(whole), rank: message(el) ? 0 : row(el) ? 2 : 1 });
    }
  };
  walk(document);
  // Each text's tag path (tag, classes, place among its kind), the shape the repeated-collection rule reads.
  const steps = new Map();
  const step = (n) => {
    if (!steps.has(n)) {
      let k = 1;
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === n.tagName) k++;
      const classes = [...n.classList].filter((c) => /^[\w-]+$/.test(c)).map((c) => '.' + c).join('');
      steps.set(n, n.tagName.toLowerCase() + classes + ':nth-of-type(' + k + ')');
    }
    return steps.get(n);
  };
  const seen = new Map();
  const listed = found.map((f) => {
    const kind = [], path = [];
    for (let n = f.el; n && n.nodeType === 1 && n !== document.body; n = n.parentElement) {
      kind.push(n.tagName);
      path.unshift(step(n));
    }
    const key = kind.join('<');
    const turn = seen.get(key) || 0;
    seen.set(key, turn + 1);
    return { path: path.join(' > '), rank: f.rank, turn, digit: f.digit };
  });
  self.__textPassFound = found.map((f) => f.el);
  return JSON.stringify(listed);
}"""

# The texts _TEXT_PASS_FIND listed that the crawler chose (chosen_texts), described:
# [args, [[index, message]], ms per element].
_TEXT_PASS_SCRIPT = r"""([args, chosen, perElementMs]) => {
  const P = self.__recProfile, F = self.__agentScanFile, found = self.__textPassFound || [];
  delete self.__textPassFound;
  if (!P || !F) return '[]';
  const profiles = [];
  for (const [i, message] of chosen) {
    if (!found[i]) continue;
    try {
      const profile = P.describe(found[i], perElementMs);
      if (message) profile.textMessage = true;
      profiles.push(profile);
    } catch (e) { /* gone meanwhile */ }
  }
  const result = { url: location.href, title: document.title, elements: profiles, found: profiles.length, truncated: false, ms: 0 };
  return JSON.stringify(F.buildScan({ result, ...args }).scan.elements);
}"""


def add_text_pass(page, scan, config, app="app", page_name=None):
    """
    The scan with the page's short plain texts added (see above). Keys are
    kept unique within the scan. Returns the scan.
    """

    if config.get("text_pass", True) is False or not scan.get("elements"):
        return scan
    options = text_pass_options(config)
    args = {"app": app, "page": page_name, "build": "crawler"}
    try:
        found = json.loads(page.evaluate(_TEXT_PASS_FIND, options))
        chosen = [[i, found[i]["rank"] == 0] for i in chosen_texts(found, options)]
        entries = json.loads(page.evaluate(_TEXT_PASS_SCRIPT, [args, chosen, options.get("perElementMs", 50)]))
    except Exception:
        return scan
    return add_text_entries(scan, entries, options)


def _ranks(flats, alone):
    """
    Each text's rank by the repeated-collection rule (collection_columns): an item of a repeated collection is 1
    when it is the first of its column, else 2 (counted once per column); any other text has its rank `alone`
    (0: a message, 1: another text, 2: a row's the rule does not tell).
    """

    columns = collection_columns(flats)
    firsts, ranks = set(), []
    for i, rank in enumerate(alone):
        if i in columns:
            ranks.append(2 if columns[i] in firsts else 1)
            firsts.add(columns[i])
        else:
            ranks.append(rank)
    return ranks, columns


def chosen_texts(found, options):
    """
    Which of the texts the page script found (_TEXT_PASS_FIND: their tag paths, ranks, turns) it describes, at
    most options["described"]: messages, then the other texts, then the rows' - a repeated collection of any
    element (a table, a list, a grid of plain divs) counted once per column (_ranks) - in each the first text of
    each kind before the second of any, texts with a digit first (NEW-144).
    """

    ranks, _ = _ranks([{"role": "", "cssPath": f.get("path")} for f in found], [f.get("rank", 1) for f in found])
    order = sorted(range(len(found)), key=lambda i: (ranks[i], found[i].get("turn", 0), not found[i].get("digit"), i))
    return order[:options.get("described") or options["max"]]


def text_pass_options(config):
    """The text pass's options from an application's config (see above): its limits and its message words."""

    limit = int(config.get("text_pass_max", TEXT_PASS_MAX))
    words = words_of(config)        # the word lists (crawl_words.json and the config's "words"), not a setting
    return {"max": limit, "maxLength": int(config.get("text_pass_max_length", TEXT_PASS_MAX_LENGTH)),
            "described": max(limit, int(config.get("text_pass_described", limit * TEXT_PASS_DESCRIBED))),
            "messageWords": list(words.get("message_words") or []), "perElementMs": 50}


def text_pass_settings(options):
    """What a scan's text pass recorded with these options (its meta's "textPassSettings"; see recorded_less)."""

    return {"version": TEXT_PASS_VERSION, "max": options["max"], "maxLength": options["maxLength"],
            "described": options.get("described", options["max"])}


def recorded_less(saved, fresh):
    """
    NEW-125: whether the scan `saved` was made with text pass settings
    that record less than those of the scan `fresh` - an older rule, a
    lower limit, or none recorded (a scan made before settings were kept,
    or with the text pass off) while `fresh` has them. A saved page this
    is true of is refreshed with the fresh scan.
    """

    now = ((fresh or {}).get("meta") or {}).get("textPassSettings")
    if not isinstance(now, dict):
        return False
    before = ((saved or {}).get("meta") or {}).get("textPassSettings")
    if not isinstance(before, dict):
        return True
    return any(int(before.get(key) or 0) < int(now.get(key) or 0)
               for key in ("version", "max", "maxLength", "described"))


def kept_texts(entries, options):
    """
    The text pass's entries kept (see above), in the page script's order:
    messages, then the other texts with each repeated collection counted
    once per column (its first item there) - at most options["max"] of
    these - then the collections' other items, at most options["described"]
    in all. A message that is an item of a collection counts as one.
    """

    flats = [_flatten(entry) for entry in entries]
    ranks, columns = _ranks(flats, [0 if flat.get("textMessage") else 1 for flat in flats])
    order = sorted(range(len(entries)), key=lambda i: ranks[i])
    counted = [i for i in order if ranks[i] < 2][:options["max"]]
    taken = {columns[i] for i in counted if i in columns}
    room = max(0, options.get("described", options["max"]) - len(counted))
    kept = set(counted) | set([i for i in order if ranks[i] == 2 and columns[i] in taken][:room])
    return [entry for i, entry in enumerate(entries) if i in kept]


def add_text_entries(scan, entries, options=None):
    """
    The text pass's entries (_TEXT_PASS_SCRIPT) added to the scan, keys
    kept unique: those kept_texts keeps when the options are given, with
    the settings they were made with in the scan's meta. Returns the scan.
    """

    if options:
        entries = kept_texts(entries, options)
    keys = {entry.get("key") for entry in scan["elements"]}
    for entry in entries:
        key, n = entry.get("key") or "text", 2
        while key in keys:
            key, n = f"{entry.get('key') or 'text'}{n}", n + 1
        keys.add(key)
        entry["key"] = key
        entry.setdefault("element", {})["textPass"] = True
        entry["element"]["ignoredInState"] = True
        entry["element"].pop("textMessage", None)
        scan["elements"].append(entry)
    scan.setdefault("meta", {})["textPass"] = len(entries)
    if options:
        scan["meta"]["textPassSettings"] = text_pass_settings(options)
    return scan


def _ignored_keys(*scans):
    return {entry.get("key") for scan in scans for entry in (scan or {}).get("elements", [])
            if (entry.get("element") or {}).get("ignoredInState")}


def describe_action(action, inputs=None):
    """The action as recorded in a transition (no scanned profile, just ids)."""

    target = action.get("target") or {}
    described = {"type": action.get("type")}

    if "element" in target:
        element = target["element"]
        described["element_key"] = element.get("key")
        described["selector"] = element_selector(element)
        described["name"] = _name(element)
        if element.get("frame"):
            described["frame"] = element["frame"]
    elif target:
        described["target"] = target

    if "value" in action:
        described["value"] = _with_inputs(action["value"], inputs)
    if action.get("generated"):
        described["generated"] = action["generated"]   # not test data: made from the field's kind
    if "key" in action:
        described["key"] = action["key"]

    return described


# A control shown only while its menu is hovered (a sub-menu item): the
# nearest visible ancestor of it is hovered first, as a user does.
REVEAL_HOVER_LEVELS = 6
REVEAL_HOVER_WAIT_MS = 400

_MARK_HOVER_ANCESTORS = """(el, levels) => {
  const marked = [];
  let node = el.parentElement;
  for (let i = 0; node && i < levels; i++, node = node.parentElement) {
    if (node === document.body || node === document.documentElement) break;
    const box = node.getBoundingClientRect();
    if (box.width > 0 && box.height > 0 && getComputedStyle(node).visibility !== 'hidden') {
      node.setAttribute('data-crawler-hover', String(i));
      marked.push(String(i));
    }
  }
  return marked;
}"""

_UNMARK_HOVER_ANCESTORS = "() => document.querySelectorAll('[data-crawler-hover]').forEach(n => n.removeAttribute('data-crawler-hover'))"


def reveal_by_hover(page, locator, timeout_ms=1000):
    """
    Hovers the target's visible ancestors, nearest first, until the target
    shows (a menu item that appears on hover). True when it shows.
    """

    try:
        if locator.count() == 0 or locator.is_visible():
            return False
        handle = locator.element_handle(timeout=timeout_ms)
        marked = handle.evaluate(_MARK_HOVER_ANCESTORS, REVEAL_HOVER_LEVELS)
    except Exception:
        return False
    try:
        for mark in marked:
            try:
                page.locator(f'[data-crawler-hover="{mark}"]').first.hover(timeout=timeout_ms)
                page.wait_for_timeout(REVEAL_HOVER_WAIT_MS)
                if locator.is_visible():
                    return True
            except Exception:
                continue
        return False
    finally:
        try:
            page.evaluate(_UNMARK_HOVER_ANCESTORS)
        except Exception:
            pass


EDITABLE_WAIT_MS = 3000      # a read-only field clicked: how long it may take to become editable


def make_editable(page, locator, timeout_ms):
    """
    A field that is shown but read-only until clicked (a header search box
    under a rotating placeholder) clicked first, as a user does - at its
    centre with the mouse when something is drawn over it - then waited
    for until it takes input. A field that takes input already, or is not shown, is
    left as it is (fill then waits for it or fails as before).
    """

    try:
        if not locator.is_visible() or locator.is_editable():
            return
    except Exception:
        return
    try:
        locator.click(timeout=min(timeout_ms, EDITABLE_WAIT_MS))
    except Exception:
        # Something drawn over it (a rotating "Search: Safety Toe" text): the
        # mouse at the field's centre, where a user's click lands.
        try:
            box = locator.bounding_box()
            if not box:
                return
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        except Exception:
            return
    deadline = time.monotonic() + EDITABLE_WAIT_MS / 1000
    while time.monotonic() < deadline:
        try:
            if locator.is_editable():
                return
        except Exception:
            return
        page.wait_for_timeout(100)


def perform(page, action, inputs=None, timeout_ms=None):
    """
    Performs one action:
        {"type": "click" | "hover" | "check" | "uncheck", "target": ...}
        {"type": "fill", "target": ..., "value": "text or ${input}", "submit": true (Enter after)}
        {"type": "select", "target": ..., "value": "option value or label"}
        {"type": "select_other", "target": ...}   first option not selected now
        {"type": "press", "key": "Enter", "target": ... (optional)}
        {"type": "goto", "url": "..."}            open a URL (journeys, login steps)
    A value may name a secret: ${secret:name} (the credentials file) or
    ${env:NAME} (an environment variable), read only here.
    """

    kind = action.get("type")
    timeout = timeout_ms or SETTLE_DEFAULTS["action_timeout_ms"]
    value = resolve_secrets(_with_inputs(action.get("value"), inputs))

    if kind == "goto":
        page.goto(resolve_secrets(action["url"]), wait_until=NAVIGATION_READY, timeout=timeout * 2)
        return

    if kind == "press" and not action.get("target"):
        page.keyboard.press(action["key"])
        return

    locator = locator_for(page, action.get("target"))
    if kind in ("click", "hover", "check", "uncheck", "fill", "select", "select_other"):
        reveal_by_hover(page, locator)   # only when it is there but hidden

    if kind == "click":
        if not (action.get("spot") and _click_covered_spot(page, locator, timeout)):
            try:
                locator.click(timeout=timeout)
            except Exception as error:
                # A neighbour in the control's own box on top (a rotating
                # placeholder): click its spot, as a user does.
                if "intercepts pointer events" not in str(error) or not _click_covered_spot(page, locator, timeout):
                    raise
    elif kind == "hover":
        locator.hover(timeout=timeout)
    elif kind == "fill":
        make_editable(page, locator, timeout)
        try:       # NEW-22: a value typed into a password field is masked like a listed secret from now on
            secret_values.remember_typed(value, locator.get_attribute("type", timeout=timeout))
        except Exception:
            pass
        locator.fill("" if value is None else str(value), timeout=timeout)
        if action.get("submit"):
            # To the focused field: a search box may be re-rendered as
            # the user types (suggestions), so the element itself may be gone.
            page.keyboard.press("Enter")
    elif kind == "select_other":
        # The first enabled option that is not selected now (a crawler
        # does not know the option values in advance).
        options = locator.evaluate(
            "el => [...el.options].filter(o => !o.disabled && !o.selected && o.value !== '').map(o => o.value)"
        )
        if not options:
            raise ValueError("no other option to select")
        locator.select_option(value=options[0], timeout=timeout)
    elif kind == "press":
        locator.press(action["key"], timeout=timeout)
    elif kind == "select":
        try:
            locator.select_option(value=str(value), timeout=timeout)
        except Exception:
            locator.select_option(label=str(value), timeout=timeout)
    elif kind == "check":
        locator.check(timeout=timeout)
    elif kind == "uncheck":
        locator.uncheck(timeout=timeout)
    else:
        raise ValueError(f"unknown action type {kind!r}")


def _action_label(action, inputs=None):
    """A short readable name for an action in progress lines."""

    described = describe_action(action, inputs)
    name = described.get("name") or described.get("selector") or json.dumps(described.get("target"))
    text = f"{described.get('type')} '{str(name)[:50]}'"
    if described.get("value") is not None:
        text += f" = '{str(described['value'])[:30]}'"
    return text
