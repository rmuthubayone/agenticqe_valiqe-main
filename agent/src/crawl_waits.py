"""Waiting for a page to settle and watching for change: stable waits, scrolling for more, pre-checks, undo."""

import hashlib
import time
from crawl_common import _flatten
from crawl_forms import FILLED
from crawl_perform import element_selector, locator_for, reveal_by_hover


# A page crawled with its popups kept (site.scan_popups): deep enough to
# go through a popup's steps (open a list, choose, save).
POPUP_PAGE_LIMITS = {"max_depth": 5, "max_states_per_page": 25, "max_actions_per_state": 20,
                     "max_minutes_per_page": 25}

# Pages keeping their popups change for seconds after they settle (late
# popups, lazy sections): their state is read once the page stops changing.
STABLE_WAIT_KEPT_POPUPS_MS = 10000
STABLE_CHECK_MS = 1000

# Scrolls through the page once (lazy sections load), then back to the top.
_WARM_UP_SCRIPT = r"""
async () => {
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const height = () => document.documentElement.scrollHeight;
  for (let y = 0, steps = 0; y < height() && steps < 20; y += innerHeight, steps++) {
    window.scrollTo(0, y);
    await pause(150);
  }
  window.scrollTo(0, 0);
}
"""


def wait_until_stable(page, max_ms):
    """
    Scrolls through the page once, then waits until its controls and
    links stay the same for STABLE_CHECK_MS (at most max_ms). Returns
    True when it became stable.
    """

    try:
        page.evaluate(_WARM_UP_SCRIPT)
    except Exception:
        pass
    deadline = time.monotonic() + max_ms / 1000
    previous = quick_fingerprint(page, with_links=True)
    while time.monotonic() < deadline:
        page.wait_for_timeout(STABLE_CHECK_MS)
        now = quick_fingerprint(page, with_links=True)
        if now == previous:
            return True
        previous = now
    return False


# Scrolls to the page's end and waits for it to grow (a list loading more
# rows on scroll); again while it grows, at most `rounds` times; then back to
# the top. Inner scroll panels (a list in a box of its own) are scrolled to
# their end too, and growing counts. Returns how many times it grew. A page no
# taller than its window, with no panel that scrolls, has nothing to load: 0.
_LOAD_ON_SCROLL_SCRIPT = r"""
async ({rounds, waitMs}) => {
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const root = document.scrollingElement || document.documentElement;
  const height = () => Math.max(root.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const count = () => document.getElementsByTagName("*").length;
  const panels = () => [...document.querySelectorAll("*")].filter((el) => {
    if (el === root || el === document.body || el.scrollHeight <= el.clientHeight + 1 || el.clientHeight < 40)
      return false;
    const overflow = getComputedStyle(el).overflowY;
    return overflow === "auto" || overflow === "scroll";
  });
  const inner = () => panels().reduce((sum, el) => sum + el.scrollHeight, 0);
  if (height() <= innerHeight + 1 && !panels().length) return 0;
  let grew = 0;
  for (let round = 0; round < rounds; round++) {
    const before = height(), elements = count(), innerBefore = inner();
    for (const el of panels()) {
      el.scrollTop = el.scrollHeight;
      await pause(50);
    }
    for (let y = scrollY, steps = 0; y < before && steps < 20; y += innerHeight, steps++) {
      window.scrollTo(0, y);
      await pause(50);
    }
    window.scrollTo(0, height());
    const until = Date.now() + waitMs;
    let more = false;
    while (Date.now() < until) {
      await pause(100);
      if (height() > before || count() > elements || inner() > innerBefore) { more = true; break; }
    }
    if (!more) break;
    grew++;
    await pause(150);
  }
  window.scrollTo(0, 0);
  for (const el of panels()) el.scrollTop = 0;
  return grew;
}
"""


def load_on_scroll(page, rounds, wait_ms):
    """
    Loads what a page loads on scroll (a list adding rows as the reader
    reaches its end): scrolls to the end while the page grows, at most
    `rounds` times (limits.scroll_rounds; 0: never). Returns the number of
    times it grew (0: it does not load on scroll).
    """

    if not rounds or rounds <= 0:
        return 0
    try:
        grew = page.evaluate(_LOAD_ON_SCROLL_SCRIPT, {"rounds": int(rounds), "waitMs": int(wait_ms)})
    except Exception:
        return 0
    return int(grew) if isinstance(grew, (int, float)) else 0


# A quick fingerprint of the page's controls and their states (and its
# headings): enough to confirm a state the crawler returned to, without a
# full scan. A mismatch is never trusted - the full scan decides then.
# withLinks: links too (the check that an action changed nothing). Frames
# of the same site count like the page.
_QUICK_FINGERPRINT_SCRIPT = r"""
(withLinks) => {
  const selector = "button, input, select, textarea, summary, [role=button], [role=checkbox], [role=radio], " +
    "[role=switch], [role=tab], [role=menuitem], [role=option], [role=combobox], [role=dialog], " +
    "[role=alertdialog], [aria-expanded], [aria-pressed], [aria-checked], [aria-selected], h1, h2, h3" +
    (withLinks ? ", a[href]" : "");
  const docs = [document];
  for (const frame of document.querySelectorAll("iframe")) {
    try { if (frame.contentDocument) docs.push(frame.contentDocument); } catch (e) {}
  }
  const out = [];
  for (const el of docs.flatMap((doc) => [...doc.querySelectorAll(selector)])) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const s = getComputedStyle(el);
    if (s.visibility === "hidden" || s.display === "none") continue;
    const tag = el.tagName;
    const type = (el.getAttribute("type") || "").toLowerCase();
    let value = "";
    if (tag === "SELECT") value = el.value;
    else if ((tag === "INPUT" || tag === "TEXTAREA") && type !== "checkbox" && type !== "radio")
      value = type === "password" ? (el.value ? "filled" : "") : el.value;
    const name = (el.getAttribute("aria-label") || el.innerText || el.getAttribute("value") || "")
      .replace(/\s+/g, " ").trim().slice(0, 40);
    out.push([tag, el.getAttribute("role") || "", type, name, el.checked ? 1 : 0,
              el.getAttribute("aria-expanded") || "", el.getAttribute("aria-pressed") || "",
              el.getAttribute("aria-checked") || "", el.getAttribute("aria-selected") || "",
              el.disabled ? 1 : 0, value, withLinks ? el.getAttribute("href") || "" : ""].join("|"));
  }
  return out.join("\n");
}
"""


def quick_fingerprint(page, with_links=False):
    """A short hash of the page's visible controls, their states and headings (None when it cannot be read)."""

    try:
        return hashlib.sha256(page.evaluate(_QUICK_FINGERPRINT_SCRIPT, with_links).encode("utf-8")).hexdigest()[:16]
    except Exception:
        return None


# Counts every DOM change (elements, attributes, text; shadow roots and
# frames of the same site too) from the moment it is started: an action
# after which nothing changed and the controls look the same needs no new
# scan. Changes the page makes on its own (a clock, a carousel) count too:
# such a page is simply scanned as before.
_CHANGE_WATCH_START = r"""
() => {
  if (window.__crawlerChanges) window.__crawlerChanges.observer.disconnect();
  const state = { count: 0 };
  state.observer = new MutationObserver((records) => { state.count += records.length; });
  const options = { childList: true, subtree: true, attributes: true, characterData: true };
  const docs = [document];
  for (const frame of document.querySelectorAll("iframe")) {
    try { if (frame.contentDocument) docs.push(frame.contentDocument); } catch (e) {}
  }
  for (const doc of docs) {
    state.observer.observe(doc, options);
    for (const el of doc.querySelectorAll("*")) if (el.shadowRoot) state.observer.observe(el.shadowRoot, options);
  }
  window.__crawlerChanges = state;
}
"""

_CHANGE_WATCH_READ = r"""
() => {
  const state = window.__crawlerChanges;
  if (!state) return -1;
  state.observer.disconnect();
  window.__crawlerChanges = null;
  return state.count;
}
"""


def _unchanged(page, fingerprint_before):
    """Whether nothing changed in the page since _CHANGE_WATCH_START (and its controls look the same)."""

    try:
        if page.evaluate(_CHANGE_WATCH_READ) != 0:
            return False
    except Exception:
        return False
    return fingerprint_before is not None and quick_fingerprint(page, with_links=True) == fingerprint_before


# The short check before an action that a control can be acted on (shown,
# not covered, enabled): a hidden carousel slide or a menu item shown only
# on hover is recorded as not actionable in ~1 s instead of failing after
# element_wait_ms.
_NOT_ACTIONABLE = (
    ("not visible", "hidden"), ("intercepts pointer events", "covered"),
    ("outside of the viewport", "outside the viewport"), ("not enabled", "disabled"),
    ("not stable", "moving"), ("not editable", "not editable"),
)


def _not_actionable_reason(error):
    text = str(error)
    for needle, reason in _NOT_ACTIONABLE:
        if needle in text:
            return reason
    return "not found" if "Timeout" in text else type(error).__name__


def precheck(page, action, timeout_ms):
    """None when the action's target can be acted on now; else why not (hidden, covered, ...)."""

    target = action.get("target")
    if not target or action.get("type") == "press":
        return None
    locator = locator_for(page, target)
    reveal_by_hover(page, locator, timeout_ms)   # a menu item shown on hover counts as actionable
    try:
        if action.get("type") in ("click", "check", "uncheck"):
            locator.click(trial=True, timeout=timeout_ms)
        else:
            locator.wait_for(state="visible", timeout=timeout_ms)
            if not locator.is_enabled():
                return "disabled"
            if action.get("type") == "fill" and not locator.is_editable():
                return "not editable"   # read-only (until something else opens it)
    except Exception as error:
        return _not_actionable_reason(error)
    return None


def _present(page, target):
    try:
        return locator_for(page, target).count() > 0
    except Exception:
        return False


def undo_action(action):
    """
    The action that takes a page back to where `action` started, when
    there is one: a checkbox / switch / toggle button (aria-expanded,
    aria-pressed) clicked again, the previous option selected again, the
    previous text typed again (not a password, not a submitted search),
    check <-> uncheck. None for anything else (a button that adds to a
    cart is not undone by a second click).
    """

    target = action.get("target") or {}
    element = target.get("element")
    if not element:
        return None
    css = element_selector(element)
    if not css:
        return None
    flat = _flatten(element)
    kind = action.get("type")
    role, tag = (flat.get("role") or "").lower(), (flat.get("tag") or "").lower()
    input_type = str((flat.get("attributes") or {}).get("type", "")).lower()
    aria = flat.get("aria") or {}
    previous = flat.get("formValue")
    if kind == "click":
        if role in ("checkbox", "switch") or (tag == "input" and input_type == "checkbox") \
                or "expanded" in aria or "pressed" in aria:
            return {"type": "click", "target": _css_target(element)}
        return None
    if kind in ("check", "uncheck"):
        return {"type": "uncheck" if kind == "check" else "check", "target": _css_target(element)}
    if kind == "select_other" and previous not in (None, FILLED):
        return {"type": "select", "target": _css_target(element), "value": previous}
    # A field's earlier text is not known when the scan kept only that it was filled (form_value).
    if kind == "fill" and previous == "" and input_type != "password" and not action.get("submit"):
        return {"type": "fill", "target": _css_target(element), "value": previous}
    return None


def _css_target(element):
    """A stored target for a scanned element: its selector (and its iframe's)."""

    target = {"css": element_selector(element)}
    if _flatten(element).get("frame"):
        target["frame"] = _flatten(element)["frame"]
    return target
