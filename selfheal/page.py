"""
Page: what selfheal asks of the page a test runs on, the same for every
framework. An adapter's page supplies the native calls; the scan, an
element's profile, the page's address and text, and the recording of a
person's steps are all scripts run in the page (selfheal/scan), so they
are written once here (ScriptPage).

An adapter's page (selfheal/adapters/...) implements:

    timeout()                   the framework's own wait for an element, in seconds
    strict()                    True when a selector matching several elements fails the step
    count(selector)             elements the selector matches now, None when it cannot be asked
    wait_attached(selector, s)  True when the selector matches an element within s seconds
    set_timeout(s)              a step that is not healed fails within s seconds; returns what
    restore_timeout(earlier)    restores (the adapter's own way: a timeout setting, a flag)
    evaluate(selector, script, arg=None)
                                the script (a function's source) run in the page - on the
                                element the selector matches when one is given; None on failure
    screenshot(path)            a .png of the page; True when written
    settle(s)                   after an action: waits for a page it opened to load
    act(step)                   does a step a person showed or described ({"action": click | fill |
                                select | press, "selector", "value", "key"}); last_error says why not

and may implement (facts for classify.py; None / [] when it cannot tell):

    errors()                    the page's uncaught script errors and console errors, newest last
    page_count()                how many pages (tabs) the test's browser has open
    in_frame(selector)          the frame (its name or address) where the selector matches an element
    tab_ids()                   the ids of the test's tabs (its browser context's pages), oldest first
    current_tab()               the id of the tab the calls act on
    switch_to(tab_id)           the calls act on that tab from now on; True when it did
    follows_tabs                True when the framework's own next steps run in the tab switched to
                                (the Robot libraries' active page); False when the test's code
                                holds its page (Playwright)

Each call fails quietly (None / False): a heal that cannot look at the
page leaves the step as it was written.
"""

import json
import re
import time

from selfheal.scan import (describe_script, loaded_script, loader, page_text_script, recorded_script,
                           recorder_script, scan_script, stop_recording_script)


# What the page can tell about a failure beyond its text (classify.py's facts): its own HTTP status, the
# requests of its own site that failed (fetch / XHR: a third party's image is not the application's), a
# sign-in form at a sign-in address, shadow roots.
FACTS_SCRIPT = r"""() => {
  const out = { status: null, failed: [], login: false, shadow: false };
  try {
    const nav = performance.getEntriesByType("navigation")[0];
    if (nav && nav.responseStatus) out.status = nav.responseStatus;
    for (const entry of performance.getEntriesByType("resource")) {
      if (!(entry.responseStatus >= 400) || !["fetch", "xmlhttprequest"].includes(entry.initiatorType)) continue;
      let origin = "";
      try { origin = new URL(entry.name).origin; } catch (error) { /* not an address */ }
      if (origin === location.origin) out.failed.push({ url: entry.name, status: entry.responseStatus });
    }
    out.failed = out.failed.slice(-10);
  } catch (error) { /* no timing in this browser */ }
  out.login = !!document.querySelector("input[type=password]") &&
    /log-?in|sign-?in|auth|sso|session/i.test(location.pathname + location.hash);
  try {
    const all = document.querySelectorAll("*");
    for (let i = 0; i < all.length && i < 5000; i++) if (all[i].shadowRoot) { out.shadow = true; break; }
  } catch (error) { /* none */ }
  return out;
}"""

# A popup covering the element (a click there would land on it): the popup's name and its close button, marked
# data-selfheal-close for the click; null when nothing covers it (or ordinary content does: not a popup). A button
# is picked only when its whole name (punctuation aside) is a close word, or a consent word in a popup whose own
# heading or name has a consent topic and that is not an alert dialog (a confirmation): never a longer name.
COVERED_SCRIPT = r"""(element, words) => {
  const box = element.getBoundingClientRect();
  if (!box.width || !box.height) return null;
  const x = box.left + box.width / 2, y = box.top + box.height / 2;
  if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return null;
  const top = document.elementFromPoint(x, y);
  if (!top || top === element || element.contains(top) || top.contains(element)) return null;
  if (top.tagName === "LABEL" && top.control === element) return null;
  let cover = null;
  for (let node = top; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    if (node.contains(element)) break;
    const style = getComputedStyle(node);
    if (["fixed", "absolute", "sticky"].includes(style.position) || node.tagName === "DIALOG" ||
        ["dialog", "alertdialog"].includes(node.getAttribute("role")) || node.getAttribute("aria-modal") === "true") cover = node;
  }
  if (!cover) return null;
  const given = Array.isArray(words) ? { close: words } : (words || {});
  const clean = (text) => String(text || "").toLowerCase().replace(/[.,!?:;'"()’]/g, " ").replace(/\s+/g, " ").trim();
  const closeWords = (given.close || []).map(clean), consentWords = (given.consent || []).map(clean);
  const topics = (given.topics || []).map(clean).filter(Boolean);
  const nameOf = (node) => String(node.getAttribute("aria-label") || node.getAttribute("title") || node.innerText ||
    node.value || "").trim().toLowerCase().replace(/\s+/g, " ");
  const headingOf = (scope) => {
    const parts = [scope.getAttribute("aria-label") || ""];
    for (const id of String(scope.getAttribute("aria-labelledby") || "").split(/\s+/)) {
      const named = id && document.getElementById(id);
      if (named) parts.push(named.innerText || "");
    }
    const heading = scope.querySelector("h1, h2, h3, h4, h5, h6, [role=heading], legend");
    if (heading) parts.push(heading.innerText || "");
    return clean(parts.join(" "));
  };
  const consentOk = (scope) => {
    for (let node = scope; node && node !== document.documentElement; node = node.parentElement)
      if (node.getAttribute("role") === "alertdialog") return false;
    const heading = " " + headingOf(scope) + " ";
    return topics.some((topic) => heading.includes(" " + topic + " "));
  };
  const scopes = [cover, ...document.querySelectorAll("[role=dialog],[role=alertdialog],[aria-modal=true],dialog[open]")];
  const buttons = [];
  for (const scope of scopes) {
    const consent = consentOk(scope);
    for (const b of scope.querySelectorAll("button, [role=button], a, input[type=button], input[type=submit], [aria-label]")) {
      const r = b.getBoundingClientRect();
      if (r.width && r.height && !buttons.some((seen) => seen.b === b) && !b.contains(element)) buttons.push({ b, consent });
    }
  }
  let pick = null;
  for (const word of closeWords) {
    pick = buttons.find(({ b }) => word && clean(nameOf(b)) === word);
    if (pick) break;
  }
  if (!pick) for (const word of consentWords) {
    pick = buttons.find(({ b, consent }) => word && consent && clean(nameOf(b)) === word);
    if (pick) break;
  }
  pick = pick ? pick.b : null;
  document.querySelectorAll("[data-selfheal-close]").forEach((node) => node.removeAttribute("data-selfheal-close"));
  if (pick) pick.setAttribute("data-selfheal-close", "1");
  const what = cover.getAttribute("aria-label") || (cover.id ? "#" + cover.id : "") ||
    (typeof cover.className === "string" && cover.className ? "." + cover.className.trim().split(/\s+/)[0] : "") ||
    cover.tagName.toLowerCase();
  return { cover: String(what).slice(0, 60), close: pick ? (nameOf(pick) || pick.tagName.toLowerCase()).slice(0, 40) : null };
}"""
CLOSE_SELECTOR = "[data-selfheal-close]"


def is_xpath(selector):
    return bool(re.match(r"\s*(?:xpath=|//|\(//)", str(selector or "")))


class ScriptPage:
    """The page's scripts, on an adapter's evaluate()."""

    last_error = ""

    # -------------------------------------------------------- facts an adapter may give (see the docstring)

    def errors(self):
        return []

    def page_count(self):
        return None

    def in_frame(self, selector):
        return None

    follows_tabs = False

    def tab_ids(self):
        return None

    def current_tab(self):
        return None

    def switch_to(self, tab_id):
        return False

    def facts(self, selector=None, pages_before=None):
        """What the page tells about a failure (classify.py's facts); {} when nothing can be asked."""

        found = self.evaluate(None, FACTS_SCRIPT)
        found = dict(found) if isinstance(found, dict) else {}
        try:
            errors = [" ".join(str(e).split())[:300] for e in self.errors() or [] if e]
        except Exception:
            errors = []
        if errors:
            found["errors"] = errors[-5:]
        found["shadow"] = bool(found.get("shadow")) and is_xpath(selector)
        if selector:
            try:
                frame = self.in_frame(selector)
            except Exception:
                frame = None
            if frame:
                found["in_frame"] = frame
        if pages_before:
            try:
                now = self.page_count()
            except Exception:
                now = None
            if now and now > pages_before:
                found["pages"] = now - pages_before
        return {k: v for k, v in found.items() if v not in (None, False, [], "")}

    def covered(self, selector, words, consent_words=(), consent_topics=()):
        """{"cover", "close"} of a popup covering the element (its close button marked CLOSE_SELECTOR), or None."""

        found = self.evaluate(selector, COVERED_SCRIPT, arg={"close": list(words or []),
                                                             "consent": list(consent_words or []),
                                                             "topics": list(consent_topics or [])})
        return found if isinstance(found, dict) and found.get("cover") else None

    def evaluate(self, selector, script, arg=None):        # the adapter's
        raise NotImplementedError

    def ensure_scan_code(self):
        """Loads the scan code into the page when it is not there (one large call per page)."""

        if self.evaluate(None, loaded_script()) is True:
            return True
        self.evaluate(None, "() => {\n" + loader() + "return true;\n}")
        return self.evaluate(None, loaded_script()) is True

    def scan(self):
        """The page's scan ({"meta", "elements"}), or None."""

        if not self.ensure_scan_code():
            return None
        text = self.evaluate(None, scan_script(load=False))
        try:
            return json.loads(text) if text else None
        except ValueError:
            return None

    def describe(self, selector):
        """{"profile", "url", "title"} of the element the selector matches, or None."""

        if not self.ensure_scan_code():
            return None
        found = self.evaluate(selector, describe_script(load=False))
        return found if isinstance(found, dict) and found.get("profile") else None

    def where(self):
        """{"url", "title"} of the page, or {}."""

        found = self.evaluate(None, "() => ({ url: location.href, title: document.title })")
        return found if isinstance(found, dict) else {}

    def text(self):
        found = self.evaluate(None, page_text_script())
        return found if isinstance(found, str) else ""

    # -------------------------------------------------------- a flow change shown by a person

    def record(self, beacon=None):
        """The page records what the person does (again after each page they open); True when it does."""

        if not self.ensure_scan_code():
            return False
        return self.evaluate(None, recorder_script(), arg=beacon) is True

    def recorded(self):
        """The events recorded in the page and its tab's storage: [{"id", "t", "action", "profile", ...}]."""

        text = self.evaluate(None, recorded_script())
        try:
            found = json.loads(text) if text else []
        except ValueError:
            return []
        return found if isinstance(found, list) else []

    def stop_recording(self):
        self.evaluate(None, stop_recording_script())

    def own_event(self, event):
        """A recorded event as this framework runs it: its element's selectors as locators the framework takes
        (the scan's own here; SeleniumLibrary turns them into its locators)."""

        return event


# ============================================================
# A frame: the page's calls inside one iframe
# ============================================================

def frame_of(selector, hop):
    """
    The frame part of a selector that enters a frame - the Browser
    library's "iframe >>> #pay", Playwright's frameLocator ("iframe >>
    internal:control=enter-frame >> #pay") - up to and with its last hop,
    or None. hop: the adapter's (page.frame_hop).
    """

    text = str(selector or "")
    if not hop or hop not in text:
        return None
    end = text.rindex(hop) + len(hop)
    while end < len(text) and text[end] == " ":
        end += 1
    if text[end:end + 2] == ">>":                       # Playwright: "... enter-frame >> #pay"
        end += 2
        while end < len(text) and text[end] == " ":
            end += 1
    return text[:end] if end < len(text) else None


class FramePage(ScriptPage):
    """
    The step's frame as a page (SH-18): its scan, address and text are the
    frame's, a selector found there runs with the frame part before it
    (full()); one that already has it is left as it is. Everything else is
    the page's.
    """

    def __init__(self, page, prefix):
        self.base, self.prefix = page, prefix
        self.frame_hop = None                           # a frame in a frame is in the prefix already

    def full(self, selector):
        selector = str(selector or "")
        return selector if selector.startswith(self.prefix) else self.prefix + selector

    def inner(self, selector):
        selector = str(selector or "")
        return selector[len(self.prefix):] if selector.startswith(self.prefix) else selector

    def __getattr__(self, name):                        # timeout, strict, set_timeout, screenshot, settle ...
        return getattr(self.base, name)

    @property
    def last_error(self):
        return getattr(self.base, "last_error", "")

    @property
    def fail_fast(self):
        return getattr(self.base, "fail_fast", None)

    def count(self, selector):
        return self.base.count(self.full(selector))

    def wait_attached(self, selector, seconds):
        return self.base.wait_attached(self.full(selector), seconds)

    def evaluate(self, selector, script, arg=None):
        if selector is None:                            # in the frame's document: on its root element
            return self.base.evaluate(self.prefix + "html", f"(element, arg) => ({script})(arg)", arg)
        return self.base.evaluate(self.full(selector), script, arg)

    def act(self, step):
        return self.base.act({**step, "selector": self.full(step["selector"])})

    def errors(self):
        return self.base.errors()

    def page_count(self):
        return self.base.page_count()

    @property
    def follows_tabs(self):
        return getattr(self.base, "follows_tabs", False)

    def tab_ids(self):
        return self.base.tab_ids()

    def current_tab(self):
        return self.base.current_tab()

    def switch_to(self, tab_id):
        return self.base.switch_to(tab_id)

    def own_event(self, event):
        return self.base.own_event(event)


# ============================================================
# Tabs: the steps of a flow change that move to another tab (SH-19)
# ============================================================

class Tabs:
    """
    The tabs a flow change's steps move between, on the adapter's tab
    calls: the one they start in, the ones known so far. move() does a
    saved step's move (a new tab the step before opened, or back);
    follow() sees what a person or Claude did (a tab opened: the calls
    act on it now; the tab left closed: back to the first one).
    """

    WAIT_S = 0.2

    def __init__(self, page):
        self.page = page
        try:
            self.start = page.current_tab()
            self.known = list(page.tab_ids() or [])
        except Exception:
            self.start, self.known = None, []
        self.current = self.start

    def available(self):
        return self.start is not None

    def ids(self):
        try:
            return self.page.tab_ids()
        except Exception:
            return None

    def go(self, tab_id):
        try:
            done = bool(self.page.switch_to(tab_id))
        except Exception:
            done = False
        if done:
            self.current = tab_id
        return done

    def move(self, to, seconds):
        """A saved step's move ("new": the newest tab opened since, waited for; "back"); True when done."""

        if not self.available():
            self.page.last_error = "this framework's adapter cannot move between tabs"
            return False
        if to == "back":
            done = self.go(self.start)
        else:
            deadline = time.time() + max(seconds, 0.0)
            fresh = []
            while True:
                fresh = [tab for tab in self.ids() or [] if tab not in self.known]
                if fresh or time.time() >= deadline:
                    break
                time.sleep(self.WAIT_S)
            if not fresh:
                self.page.last_error = "no new tab opened"
                return False
            done = self.go(fresh[-1])
        self.known = list(self.ids() or self.known)
        return done

    def follow(self):
        """The move the calls made now ("new": a tab opened; "back": the tab left closed), else None."""

        if not self.available():
            return None
        ids = self.ids()
        if ids is None:
            return None
        fresh = [tab for tab in ids if tab not in self.known]
        self.known = list(ids)
        if fresh:
            return "new" if self.go(fresh[-1]) else None
        if self.current not in ids and self.current != self.start and self.start in ids:
            return "back" if self.go(self.start) else None
        return None

    def back(self):
        """To the tab the steps started in (the test's page), when they left it."""

        if self.available() and self.current != self.start:
            self.go(self.start)
