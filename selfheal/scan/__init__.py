"""
Scan: the page-scan code, run inside the browser page (any framework that
can evaluate JavaScript in the page uses the same script).

The files here are copied unchanged (see SOURCE.md); parity.py tells when
a copy differs from its source. Two scripts are built from them:

    scan_script()          () => JSON text of the whole page's scan
                           {"meta", "elements": [{"key", "element", "selectors"}]}
    describe_script()      (element) => the profile of one element, in the
                           scan's element format (learning on pass)

Both load the scan code once per page (loaded_script() tells whether it is).

Usage:
    from selfheal.scan import scan_script, describe_script, loaded_script
"""

import json
from pathlib import Path


# ============================================================
# Configuration
# ============================================================

SCAN_DIR = Path(__file__).resolve().parent
SCAN_FILES = ("playwright-aria.js", "profile.js", "scan_file.js")
SCAN_OPTIONS = {"max": 2000, "totalMs": 90000, "perElementMs": 150}
SOURCE_VERSION = "2.11.2"

_sources = None


# ============================================================
# Scripts
# ============================================================

def sources():
    """The scan code files, read once."""

    global _sources
    if _sources is None:
        _sources = [(SCAN_DIR / name).read_text(encoding="utf-8") for name in SCAN_FILES]
    return _sources


def loader():
    """The scan code loaded into the page, each file in its own scope, once."""

    load = "".join(f"(() => {{\n{source}\n}})();\n" for source in sources())
    return "if (!(self.__recProfile && self.__agentScanFile)) {\n" + load + "}\n"


def loaded_script():
    """() => true when the page already holds the scan code (a small call before a large one)."""

    return "() => !!(self.__recProfile && self.__agentScanFile)"


def scan_script(load=True):
    """() => the page's scan as JSON text. load=False: the page already holds the scan code."""

    args = {"app": "selfheal", "page": None, "build": "selfheal", "role": None, "recorderVersion": SOURCE_VERSION}
    return (
        "() => {\n" + (loader() if load else "")
        + f"const result = self.__recProfile.scanPage({json.dumps(SCAN_OPTIONS)});\n"
        + f"return JSON.stringify(self.__agentScanFile.buildScan({{ result, ...{json.dumps(args)} }}).scan);\n"
        + "}"
    )


def describe_script(load=True):
    """(element) => the element's profile (the scan's element format), plus the page's URL and title."""

    return (
        "(element) => {\n" + (loader() if load else "")
        + "const profile = self.__recProfile.describe(element);\n"
        + "return { profile, url: location.href, title: document.title };\n"
        + "}"
    )


def page_text_script(limit=20000):
    """() => the page's visible text (for the failure kinds that read the page)."""

    return f"() => (document.body && document.body.innerText || '').slice(0, {int(limit)})"


# ============================================================
# Recording what a person does (a flow change shown)
# ============================================================

RECORDED_KEY = "selfheal.recorded"

RECORDER = r"""
(beacon) => {
  // The page records each click, filled field, chosen option and Enter of the person, with the element's
  // profile (the scan's describe), in sessionStorage - so a step that leaves the page is still read - and in a
  // window list; a beacon to the ask page too, when it is given (a page of another origin keeps neither).
  window.__selfhealRecording = true;
  if (window.__selfhealRecorder) return true;
  window.__selfhealRecorder = true;
  window.__selfhealEvents = window.__selfhealEvents || [];
  const KEY = "__KEY__";
  const P = self.__recProfile;
  const TEXT = 'input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit])' +
               ':not([type=reset]):not([type=image]):not([type=file]), textarea, [contenteditable=""], [contenteditable=true]';
  const profileOf = (el) => { try { return P.describe(el); } catch (e) { return null; } };
  const isText = (el) => !!(el && el.matches && el.matches(TEXT));
  const add = (event) => {
    if (!window.__selfhealRecording) return;
    event.id = Date.now() + "-" + Math.random().toString(36).slice(2, 8);
    event.t = Date.now(); event.url = location.href; event.title = document.title;
    window.__selfhealEvents.push(event);
    try {
      const list = JSON.parse(sessionStorage.getItem(KEY) || "[]"); list.push(event);
      sessionStorage.setItem(KEY, JSON.stringify(list));
    } catch (e) { /* no storage for this page */ }
    try { if (beacon) navigator.sendBeacon(beacon, JSON.stringify(event)); } catch (e) { /* no beacon */ }
  };
  document.addEventListener("click", (e) => {
    const start = e.target && e.target.closest ? e.target : null;
    const el = start && (start.closest(P.INTERACTIVE) || start);
    if (!el || isText(el) || el.tagName === "SELECT" || el.tagName === "OPTION") return;
    add({ action: "click", profile: profileOf(el) });
  }, true);
  document.addEventListener("change", (e) => {
    const el = e.target;
    if (!el || !el.tagName) return;
    if (el.tagName === "SELECT") {
      add({ action: "select", value: el.value, label: (el.selectedOptions[0] || {}).label || "", profile: profileOf(el) });
    } else if (isText(el)) {
      const secret = (el.type || "").toLowerCase() === "password";
      add({ action: "fill", value: secret ? null : (el.value ?? el.textContent), secret, profile: profileOf(el) });
    }
  }, true);
  document.addEventListener("keydown", (e) => {
    const el = e.target;
    if (e.key !== "Enter" || !isText(el)) return;
    const secret = (el.type || "").toLowerCase() === "password";
    add({ action: "press", key: "Enter", value: secret ? null : el.value, secret, profile: profileOf(el) });
  }, true);
  return true;
}
""".replace("__KEY__", RECORDED_KEY).strip()        # Browser takes a function only when the text starts with it


def recorder_script():
    """(beacon URL or null) => true: the page records what the person does (the scan code loaded first)."""

    return RECORDER


def recorded_script():
    """() => JSON text of the events recorded on this page and in its tab's storage."""

    return ("() => { let stored = []; try { stored = JSON.parse(sessionStorage.getItem('" + RECORDED_KEY
            + "') || '[]'); } catch (e) {} return JSON.stringify(stored.concat(window.__selfhealEvents || [])); }")


def stop_recording_script():
    """() => true: recording stops, the stored events are removed."""

    return ("() => { window.__selfhealRecording = false; window.__selfhealEvents = []; "
            "try { sessionStorage.removeItem('" + RECORDED_KEY + "'); } catch (e) {} return true; }")
