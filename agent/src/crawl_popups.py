"""Popups and overlays: finding, closing and saving them as pages of their own."""

import json
import re
import time
from pathlib import Path
from crawl_store import REPORT, SCANS, STATES, TRANSITIONS, CrawlStore, PageFiles, scan_name, shot_ref
from page_names import word_lists
from crawl_common import _now_iso, _report_view
from crawl_words import call_words
from crawl_frames import state_id
from crawl_secrets import redact
from crawl_run_state import clean_page_scans, SCAN_JSON
from crawl_watch import ActivityWatch, settle


# ------------------------------------------------------------
# Popups on page open (cookie banners, newsletter / promo / region
# popups): found by structure, closed by their accept / close control
# ------------------------------------------------------------

# General web vocabulary, crawl_words.json "popup": consent (a popup about cookies / consent), accept (consent
# controls, clicked only on a consent popup), close (close a popup without doing anything else), avoid (never
# clicked to close a popup). A config's "words": {"popup": {...}} adds its own; "popup_words" replaces a list.
POPUP_WORDS = call_words(None)["popup"]     # crawl_words.json's; a call's config: _popup_words(config)

MAX_POPUPS = 6   # popups closed on one page open, at most

_POPUP_SCRIPT = r"""
(args) => {
  const words = args.words, skip = new Set(args.skip || []);
  const vw = innerWidth, vh = innerHeight, screen = vw * vh;
  const ignored = (window.__crawlerIgnoredPopups = window.__crawlerIgnoredPopups || new WeakSet());
  const clean = (t) => (t || "").toLowerCase().replace(/\s+/g, " ").trim();
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom <= 0 || r.right <= 0 || r.top >= vh || r.left >= vw) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && parseFloat(s.opacity) > 0.05;
  };
  const onScreen = (el) => {
    const r = el.getBoundingClientRect();
    return Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) *
           Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
  };
  const has = (text, list) => list.some((w) => {
    if (w.length <= 2) return text === w;                       // "x", "ok", the multiplication sign
    return text === w || text.startsWith(w + " ") || (" " + text + " ").includes(" " + w + " ");
  });
  // A close control is one whose whole label is a close word ("Close", "Cancel", the X): "Cancel order",
  // "Close account", "Skip verification" act on something and are never taken for one (SEC-85).
  const isClose = (text) => words.close.includes(text);
  const iconOnly = (text) => !/[\p{L}\p{N}]/u.test(text) && text.length <= 2;   // empty, or a glyph like the X
  const labelOf = (el) => clean(el.getAttribute("aria-label") ||
    (el.querySelector("h1, h2, h3, h4, [role=heading]") || {}).textContent || el.id ||
    (typeof el.className === "string" ? el.className : "") || el.textContent).slice(0, 60);

  // A popup is about cookies / consent when what names it says so - its aria label (or the element that
  // labels it), its heading, its id or class - or, with no heading, its opening words: not any text in it
  // (a sign-in or data-sharing dialog with a cookie footer is not a consent banner, SEC-85).
  const aboutConsent = (el) => {
    const by = el.getAttribute("aria-labelledby");
    const named = by ? by.split(/\s+/).map((id) => (document.getElementById(id) || {}).textContent || "").join(" ") : "";
    const heading = el.querySelector("h1, h2, h3, h4, h5, h6, [role=heading], legend");
    let lead = heading ? heading.textContent : "";
    if (!heading) {     // its first words outside a control: the sentence the popup opens with
      const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let node = walk.nextNode(); node; node = walk.nextNode()) {
        const parent = node.parentElement;
        if (node.textContent.trim().length < 3 || !parent ||
            parent.closest("button, a, select, script, style, [role=button]")) continue;
        lead = parent.textContent.slice(0, 300);
        break;
      }
    }
    const names = clean([el.getAttribute("aria-label"), named, lead, el.id,
                         typeof el.className === "string" ? el.className : ""].join(" "));
    return words.consent.some((w) => names.includes(w));
  };

  // Popups: dialogs, and fixed layers that cover 30% of the screen or are
  // about cookies. Overlays: fixed layers covering 30% with nothing to
  // click (loading veils), waited for rather than closed.
  const popups = [], overlays = [];
  for (const el of document.body.querySelectorAll("*")) {
    if (ignored.has(el) || popups.some((p) => p.contains(el)) || overlays.some((p) => p.contains(el))) continue;
    const role = (el.getAttribute("role") || "").toLowerCase();
    const dialog = role === "dialog" || role === "alertdialog" || el.getAttribute("aria-modal") === "true" ||
                   (el.tagName === "DIALOG" && el.open);
    const style = getComputedStyle(el);
    if (!dialog && style.position !== "fixed") continue;
    if (!shown(el) || style.pointerEvents === "none") continue;
    if (el.querySelector("main, [role=main]")) continue;          // the page itself, not a popup
    const consent = aboutConsent(el);
    const large = onScreen(el) >= 0.3 * screen;
    if (!dialog && !consent && !large) continue;                   // a sticky header, a chat bubble
    if (skip.has(labelOf(el))) continue;
    if (el.querySelector("button, a, input, select, textarea, [role=button], [tabindex], [onclick]")) popups.push(el);
    else if (large || dialog) overlays.push(el);
  }
  if (args.detect) return popups.concat(overlays).map(labelOf);
  // The popups the marked element (a step's target) is in.
  if (args.holding) return popups.filter((p) => p.querySelector("[data-crawler-target]")).map(labelOf);

  // The one on top first: the centre of its own box hits it.
  const onTop = (el) => {
    const r = el.getBoundingClientRect();
    const x = Math.min(Math.max((r.left + r.right) / 2, 1), vw - 1);
    const y = Math.min(Math.max((r.top + r.bottom) / 2, 1), vh - 1);
    const hit = document.elementFromPoint(x, y);
    return hit && el.contains(hit) ? 1 : 0;
  };
  // Which of these elements (CSS paths) are in the popup in front - on
  // top, then the largest: what a user can work with while it is open.
  if (args.inside) {
    // modal: only a popup that blocks the page (aria-modal, an open <dialog>,
    // or 30% of the screen) - not a mini-cart flyout or a chat bubble.
    const front_of = args.modal ? popups.filter((p) => p.getAttribute("aria-modal") === "true" ||
        (p.tagName === "DIALOG" && p.open && p.matches(":modal")) || onScreen(p) >= 0.3 * screen) : popups;
    if (!front_of.length) return null;
    const front = front_of.slice().sort((a, b) => (onTop(b) - onTop(a)) || (onScreen(b) - onScreen(a)))[0];
    return args.inside.map((css) => {
      try { const el = document.querySelector(css); return !!el && front.contains(el); } catch (e) { return false; }
    });
  }
  // A loading veil goes first: what is under it cannot be closed yet.
  if (overlays.length) {
    if (!args.ignoreOverlays) return { overlay: labelOf(overlays[0]) };
    overlays.forEach((o) => ignored.add(o));
  }
  if (!popups.length) return null;
  popups.sort((a, b) => onTop(b) - onTop(a));
  const popup = popups[0];
  const consent = aboutConsent(popup);

  let best = null;
  const controls = popup.querySelectorAll(
    "button, a, [role=button], input[type=button], input[type=submit], [aria-label], [title], [data-dismiss], " +
    "[data-bs-dismiss], [data-action], [class*=close], [id*=close]");
  for (const el of controls) {
    if (!shown(el)) continue;
    const own = clean(el.getAttribute("aria-label") || el.getAttribute("title") || el.value ||
                      (el.innerText || "").slice(0, 80));
    const marks = clean([el.getAttribute("data-action"), el.getAttribute("data-dismiss") !== null ? "close" : "",
                         el.getAttribute("data-bs-dismiss") !== null ? "close" : "", el.id,
                         typeof el.className === "string" ? el.className : ""].join(" "));
    if (own.length > 40 || has(own, words.avoid) || has(own, words.deny)) continue;
    let score = 0;
    if (has(own, words.accept)) {
      if (!consent) continue;                                     // OK / Accept on any other dialog may confirm it
      score = 5;
    } else if (isClose(own)) score = 4;
    // close / dismiss in its class or id counts only for an icon-only control (an X): a "close-account"
    // button with words of its own is not a close control.
    else if (iconOnly(own) && /(^|[\s_-])(close|dismiss)/.test(marks)) score = 3;
    if (!score) continue;
    if (el.tagName === "A" && /^(https?:|\/)/.test(el.getAttribute("href") || "") && score < 4) continue;  // a link away
    if (!best || score > best.score) best = { el, score, text: own || marks.slice(0, 40) };
  }

  // Where a click outside the box lands on the popup's own backdrop.
  let backdrop = null;
  for (const [x, y] of [[6, 6], [vw - 6, 6], [6, vh - 6], [vw - 6, vh - 6], [6, vh / 2]]) {
    const hit = document.elementFromPoint(x, y);
    if (hit && (hit === popup || (popup.contains(hit) && !hit.querySelector("button, a, input")
                                  && onScreen(hit) >= 0.3 * screen))) { backdrop = { x, y }; break; }
  }

  ignored.add(popup);   // tried once per page open: a popup that does not close is left alone
  const token = String(Date.now()) + Math.random().toString(36).slice(2, 8);
  popup.setAttribute("data-crawler-popup", token);
  if (best) best.el.setAttribute("data-crawler-close", token);
  return { popup: labelOf(popup), control: best ? best.text : null, consent, token, backdrop };
}
"""


def _popup_words(config):
    words = {**word_lists(config)["popup"], **((config or {}).get("popup_words") or {})}
    words = {key: [str(w).lower() for w in value] for key, value in words.items()}
    words["deny"] = [str(w).lower() for w in (config or {}).get("deny_actions") or []]
    return words


def detect_popups(page, config=None):
    """Labels of the popups and overlays on the page now (nothing is clicked)."""

    try:
        return page.evaluate(_POPUP_SCRIPT, {"words": _popup_words(config), "detect": True})
    except Exception:
        return []


def popup_focus(page, scan, config=None, modal=False):
    """
    Keys of the scan's elements inside the popup in front (on top, then
    the largest), or None when no popup is open: while it is open a user
    can only work with those. modal: only a popup that blocks the page
    counts (aria-modal, an open modal <dialog>, 30% of the screen).
    """

    entries = [(entry.get("key"), entry["element"].get("cssPath")) for entry in scan.get("elements", [])
               if entry["element"].get("cssPath") and not entry["element"].get("frame")]
    try:
        inside = page.evaluate(_POPUP_SCRIPT, {"words": _popup_words(config), "inside": [css for _, css in entries],
                                               "modal": modal})
    except Exception:
        return None
    if inside is None:
        return None
    return {key for (key, _), flag in zip(entries, inside) if flag}


def _unmark_popup(page, token):
    """The marks _POPUP_SCRIPT put on a popup and its close control, taken off."""

    try:
        page.evaluate("t => document.querySelectorAll(`[data-crawler-popup='${t}'], [data-crawler-close='${t}']`)"
                      ".forEach(el => { el.removeAttribute('data-crawler-popup');"
                      " el.removeAttribute('data-crawler-close'); })", token)
    except Exception:
        pass


def dismiss_popups(page, config=None, wait_ms=0, timeout_ms=5000, skip=(), before_close=None):
    """
    Closes the popups and overlays covering the page:
      popup    a dialog (role dialog / aria-modal / <dialog>), or a fixed
               layer that covers 30% of the screen or is about cookies:
               its accept (cookies) or close control is clicked - found by
               text, aria-label, title, close classes, never one in
               POPUP_WORDS["avoid"] or deny_actions; without one, Escape,
               then a click on its backdrop
      overlay  a fixed layer covering 30% with nothing to click (a loading
               veil): waited for (up to timeout_ms), then left alone
    Popups / overlays showing within wait_ms are waited for; those whose
    label is in `skip` are left alone. before_close(label): called once
    per popup, unmarked, before it is closed - the page as it shows the
    popup (PageCrawl._capture_popup saves it). Returns [{"popup",
    "control"}] in the order closed.
    """

    args = {"words": _popup_words(config), "skip": list(skip)}
    closed = []
    offered = set()     # the popups before_close has seen
    started = time.monotonic()
    deadline = started + wait_ms / 1000                       # popups that show late
    veil_deadline = started + max(wait_ms, timeout_ms) / 1000  # loading veils, on every open
    attempts = 0
    while len(closed) < MAX_POPUPS and attempts < 2 * MAX_POPUPS:
        now = time.monotonic()
        try:
            found = page.evaluate(_POPUP_SCRIPT, {**args, "ignoreOverlays": now >= veil_deadline})
        except Exception:
            break   # the page navigated: the next open handles it
        if not found or "overlay" in found:
            if (now >= veil_deadline) if found else (now >= deadline):
                break
            page.wait_for_timeout(300)
            continue
        token = found["token"]
        if before_close is not None and found["popup"] not in offered:
            offered.add(found["popup"])
            # Not tried yet (the script notes each popup it returns as tried once per open), and unmarked
            # in what is saved: the next round finds it, marks it again and closes it.
            try:
                page.evaluate("t => { const el = document.querySelector(`[data-crawler-popup='${t}']`);"
                              " if (el && window.__crawlerIgnoredPopups) window.__crawlerIgnoredPopups.delete(el); }",
                              token)
            except Exception:
                pass
            _unmark_popup(page, token)
            before_close(found["popup"])
            continue
        attempts += 1
        # Closing a popup is never a test step: a call it would send that may change data is not sent (SEC-85).
        with ActivityWatch(page, block_writes=True) as watch:
            how = None
            if found.get("control"):
                control = page.locator(f'[data-crawler-close="{token}"]').first
                try:
                    control.click(timeout=timeout_ms)
                    how = found["control"]
                except Exception:
                    pass
            popup = page.locator(f'[data-crawler-popup="{token}"]').first
            for fallback in ("escape", "backdrop"):
                if how or not _still_shown(popup):
                    break
                if fallback == "escape":
                    page.keyboard.press("Escape")
                elif found.get("backdrop"):
                    page.mouse.click(found["backdrop"]["x"], found["backdrop"]["y"])
                else:
                    continue
                page.wait_for_timeout(300)
                if not _still_shown(popup):
                    how = fallback
            settle(page, watch, {"action_timeout_ms": timeout_ms})
            _unmark_popup(page, token)
        if how:
            closed.append({"popup": found["popup"], "control": how})
    return closed


# Every popup the crawl closes is first saved as the page shows it (PageCrawl._capture_popup): a page
# folder "popup-<label>" next to the crawled pages, one state, once per popup in the crawl's output (the
# folder existing is the claim, so parallel workers and later runs do not save it again). The crawl's
# coverage lists any popup it closed with no such page (popup_coverage).
POPUP_PAGE_PREFIX = "popup-"


def popup_words(label):
    """A popup's label without its numbers ('Offer modal-8231' -> 'Offer modal'): a generated id names the same
    popup on every load, and a page name has no numbers (BUG-94)."""

    return " ".join(re.sub(r"\d+", " ", str(label or "")).split()).strip(" -_.:#")


def popup_page_name(label):
    """The page folder of a popup's capture: popup-<its label as a file name, without numbers>."""

    return POPUP_PAGE_PREFIX + (re.sub(r"[^a-z]+", "-", popup_words(label).lower()).strip("-")[:60] or "unnamed")


def save_popup_page(folder, scan, label, met_on, url, screenshot=None, identity=None, action=None, words=None):
    """
    A popup's capture as a crawled page in folder (made by the caller):
    one state - the page with the popup open - no transitions, its report
    saying which popup, on which page and URL it was met, and for an
    action's target, which action it covered ("popup"). words: the crawl
    config's word lists its state id is made with (crawl_words.call_words).
    """

    folder = Path(folder)
    scan = redact(scan)
    PageFiles(folder).make_dir(SCANS)
    PageFiles(folder).write(scan_name(1), json.dumps(scan, **SCAN_JSON))
    state = {"state_id": state_id(scan, words=words), "n": 1, "url": url, "scan": scan_name(1), "depth": 0,
             "reached_by": None, "screenshot": shot_ref(Path(screenshot).name) if screenshot else None}
    PageFiles(folder).write(STATES, json.dumps([state], indent=2))
    PageFiles(folder).write(TRANSITIONS, "[]")
    report = {"page": folder.name, "label": folder.name, "display_name": f"Popup: {popup_words(label) or 'unnamed'}",
              "entry_url": url,
              "finished": True, "identity": identity, "states": 1, "transitions": 0, "popups_closed": [],
              "popup": {"label": label, "met_on": met_on, "url": url, "action": action, "at": _now_iso()}}
    PageFiles(folder).write(REPORT, json.dumps(redact(report), indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    return folder


def popup_coverage(out_dir, reports):
    """
    The crawl's check that every popup it closed was captured: {"closed":
    {label: pages}, "captured": {label: folder}, "not_captured": [label]}
    from the pages' reports (popups closed on open and on top of an
    action) and the popup-<label> folders.
    """

    out_dir = Path(out_dir)
    closed = {}
    for report in reports:
        for popup in (report.get("popups_closed") or []) + (report.get("popups_closed_on_actions") or []):
            label = popup.get("popup")
            if label:
                closed.setdefault(label, set()).add(report.get("label") or report.get("page"))
    captured = {}
    for folder in CrawlStore(out_dir).pages_named(f"{POPUP_PAGE_PREFIX}*"):
        report = _report_view(PageFiles(folder).path(REPORT))
        if not report:
            continue
        label = (report.get("popup") or {}).get("label")
        if label and report.get("finished"):
            captured[label] = folder.name
    # Its folder is the claim: a popup whose label differs only by numbers (a generated id) is captured (BUG-94).
    folders = set(captured.values())
    return {"closed": {label: len(pages) for label, pages in sorted(closed.items())}, "captured": captured,
            "not_captured": sorted(label for label in closed
                                   if label not in captured and popup_page_name(label) not in folders)}


EMPTY_SCAN_RETRIES = 2      # a scan with no elements (between two loads): scanned again, at most this often
EMPTY_SCAN_WAIT_MS = 1000   # ... after the page loaded and this pause
COVER_CHECK_MS = 3000   # a step's trial click: is its target under something else (1 s is often too
                        # short to see it: the first attempt waits for the element to be stable)


def _covered(locator, timeout_ms=COVER_CHECK_MS):
    """True when a trial click shows something else on top of the element (nothing is clicked)."""

    try:
        locator.click(trial=True, timeout=timeout_ms)
    except Exception as error:
        return "intercepts pointer events" in str(error)
    return False


def uncover(page, locator, config=None, timeout_ms=5000):
    """
    Closes the popups on the page that the locator's element is not in
    (dismiss_popups, skipping those it is in): a step's target in one
    popup with another opened on top of it (a promo under a ship-to
    country popup - which one shows last varies). Returns what was closed.
    """

    try:
        locator.first.evaluate("el => el.setAttribute('data-crawler-target', '')")
        holding = page.evaluate(_POPUP_SCRIPT, {"words": _popup_words(config), "holding": True})
        page.evaluate("() => document.querySelectorAll('[data-crawler-target]')"
                      ".forEach(el => el.removeAttribute('data-crawler-target'))")
    except Exception:
        return []
    return dismiss_popups(page, config, timeout_ms=timeout_ms, skip=holding or [])


def _still_shown(locator):
    try:
        return locator.is_visible()
    except Exception:
        return False
