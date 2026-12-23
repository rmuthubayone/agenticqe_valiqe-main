"""
Run heal: a Robot Framework listener that repairs a build's test while it
runs. Just before a Browser keyword acts on one of the build's locators
(<out>/generated_test.parts.json "locators"), the element is looked for;
when none shows within HEAL_WAIT, the live page is scanned (the crawler's
scan code, as run_capture.py scans it) and the step's element is found
again there as a discovery round finds it (run_repair.find_again: the
step's evidence check and ranking, code first, then the locator's model,
then Claude). The keyword then acts on the element found, and every later
call on that locator in the run does too: the run goes on, and can pass.

Nothing is written into the build while the test runs. Each heal is kept
for the orchestrator, which writes it back after the run (orchestrator.
apply_heals: automatically, whatever the step; only a test a person edited by hand
waits for a person's word). A step it cannot heal fails as before: run_capture.py captures
the page and the discovery rounds go on.

Not healed: a check that an element is gone or how many there are (Get
Element Count, Wait For Elements State hidden / detached: no element is
the expected answer), a locator built from a value (a product named by
the test data: not one of the build's locators as written), a value that
differs (an assertion: the application's or the data's, never healed).

    <folder>/heals.json              {"heals": [{"label", "keyword", "old", "new", "key", "by", "why",
                                                 "folder"}], "failed": [{"label", "old", "why"}]}
    <folder>/<label>/scan.json       the page the step was healed on (and capture.json, screenshot.png:
                                     what crawl_scans.save_captured takes)

A Playwright test (TypeScript, JavaScript, Python) heals the same way, with the same code: its runtime's
resolve() waits HEAL_WAIT for a locate()'s element; when none shows, the runtime scans the live page with the
scan script the run is given and calls this module's command line, which finds the step's element again and
records the heal here, as the listener does. The framework map's "runtime" "heal" names the settings the run
passes (run_stage.script_heal_env); a framework whose map has none is not healed.

Usage (the orchestrator adds it to a build's live run with discovery):
    python -m robot --listener "agent\\src\\run_heal.py;<build out folder>" ... <suite>.robot
    python agent\\src\\run_heal.py <out> heal <selector> <scan file> [<keyword> [<url>]]   -> {"new", "label", "folder"}
    python agent\\src\\run_heal.py <out> unshown <old selector> <new selector>             (the new one does not show)
"""

import json
import re
import sys
import time
from pathlib import Path


import run_repair
from dated_values import pick_form
from qe_common import get_dom_selector
from model_builder import LOCATED, VISIBLE_ONLY, only_visible, usable_selectors
from test_model import robot_selector
from run_capture import BROWSER, CAPTURE_FILE, SCAN_FILE, SCREENSHOT, scan_script


# ============================================================
# Configuration
# ============================================================

HEAL_DIR = "heal"                       # <out>/captures/heal: this run's heals
HEALS_FILE = "heals.json"
HEAL_WAIT = 8.0                         # seconds an element may take to show before the step is healed
POLL = 0.5
SUFFIXES = (VISIBLE_ONLY, pick_form("first"))
# Browser keywords where no element is a right answer: never healed.
NOT_HEALED = {"get element count", "get element states"}
GONE_STATES = {"hidden", "detached", "disabled"}


def base_selector(selector):
    """The selector without what the generator adds to it (>> visible=true, >> nth=0)."""

    selector = str(selector)
    changed = True
    while changed:
        changed = False
        for suffix in SUFFIXES:
            if selector.endswith(suffix):
                selector, changed = selector[: -len(suffix)], True
    return selector


def step_selectors(entry):
    element = entry.get("element") or {}
    return set(usable_selectors(element)) | {get_dom_selector(element)}


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ============================================================
# The heal (any framework's run)
# ============================================================

def warn(message):
    """A warning in the Robot run's log (only a Robot run has the library: the module is imported without it)."""

    from robot.api import logger
    logger.warn(message)


def say(message):
    """A warning of the command line: on stderr, its answer alone on stdout."""

    print(message, file=sys.stderr)


def parts_file(out):
    """The build's <suite>.parts.json: generated_test's, else the newest of another suite name (BUG-13: a suite of
    another name turned the healing off without a word)."""
    out = Path(out)
    default = out / "generated_test.parts.json"
    if default.is_file():
        return default
    found = sorted(out.glob("*.parts.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return found[0] if found else default


class Healer:
    """
    The build's locators and located steps, and the heals of this run (<out>/captures/heal/heals.json, read
    again when there: a script runtime calls the command line once per heal). Nothing here drives a browser:
    the run's own code scans the page and checks that a new selector shows.
    """

    def __init__(self, out, report=None):
        self.out = Path(out)
        self.folder = self.out / "captures" / HEAL_DIR
        self.say = report or (lambda message: warn(message))      # warn: looked up when said
        parts = load_json(parts_file(self.out), {})
        # As the Robot run's keywords hold them: a value a locator takes as ${name} (the model writes {{name}}).
        self.locators = {robot_selector(loc["selector"]) for loc in parts.get("locators") or [] if loc.get("selector")}
        # As a script runtime's locator file holds them ({{name}}: a locator built from a value is never healed).
        self.bases = {base_selector(loc["selector"]) for loc in parts.get("locators") or []
                      if loc.get("selector") and "{{" not in loc["selector"]}
        plan = load_json(self.out / "step_plan.json", {})
        self.order = []                 # (label, its selectors) of the located steps, in the test's order
        for entry in plan.get("steps") or []:
            if entry.get("status") == LOCATED and entry.get("element"):
                self.order.append((str(entry.get("label", entry.get("step"))), step_selectors(entry)))
        self.cursor = 0                 # the place in `order` the run has reached
        record = load_json(self.folder / HEALS_FILE, {})
        self.record = {"heals": list(record.get("heals") or []), "failed": list(record.get("failed") or [])}

    def step_of(self, selector):
        """The step the run is on that acts on `selector`: the first such step from where the run is."""

        base = base_selector(selector)
        for index in range(self.cursor, len(self.order)):
            label, selectors = self.order[index]
            if base in selectors:
                self.cursor = index
                return label
        return next((label for label, selectors in self.order if base in selectors), None)

    def folder_of(self, label):
        folder = self.folder / re.sub(r"[^0-9a-z.]+", "-", label.lower())
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def find(self, label, old, keyword, url, scan, folder):
        """
        The step's element found again in a scan of the live page (run_repair.find_again): (its selector or None,
        find_again's answer). The scan is kept in the step's folder as crawl_scans.save_captured takes it.
        """

        try:
            text = json.dumps(scan, ensure_ascii=False)
            (folder / SCAN_FILE).write_text(text, encoding="utf-8")
            (folder / "1.scan.json").write_text(text, encoding="utf-8")       # run_repair cleans <n>.scan.json
            (folder / CAPTURE_FILE).write_text(json.dumps({
                "keyword": keyword, "message": f"healed: no element of {old}", "url": url,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"), "healed": True}, indent=2), encoding="utf-8")
            found = run_repair.find_again(self.out, label, folder / "1.scan.json")
        except Exception as error:
            found = {"element": None, "why": f"{type(error).__name__}: {str(error)[:200]}"}
        element = found.get("element")
        return (only_visible(get_dom_selector(element), [element]) if element else None), found

    def keep(self, label, old, keyword, new, found, folder):
        """The heal (new) or the failure to heal recorded and said; returns new."""

        if not new:
            self.record["failed"].append({"label": label, "old": old, "why": found.get("why")})
            self.say(f"heal: step {label} not healed ({found.get('why')}): the step fails as before")
        else:
            element = found["element"]
            self.record["heals"].append({
                "label": label, "keyword": keyword, "old": old, "new": new, "key": element.get("key"),
                "selector": get_dom_selector(element), "by": found["by"], "why": found["why"], "folder": str(folder)})
            self.say(f"heal: step {label} healed: {old} -> {new} ({found['by']}: {found['why']})")
        self.save()
        return new

    def unshown(self, old, new):
        """A heal whose new selector the run found showing nothing: a failure, as the listener records one."""

        for heal in reversed(self.record["heals"]):
            if heal.get("old") == old and heal.get("new") == new:
                self.record["heals"].remove(heal)
                why = f"{new} found again in the scan does not show on the page"
                self.record["failed"].append({"label": heal["label"], "old": old, "why": why})
                self.say(f"heal: step {heal['label']} not healed ({why}): the step fails as before")
                self.save()
                return True
        return False

    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / HEALS_FILE).write_text(json.dumps(self.record, indent=2, ensure_ascii=False), encoding="utf-8")


# ============================================================
# Listener (a Robot run)
# ============================================================

class run_heal(Healer):
    """The listener (named after its module, so Robot passes it the build's folder)."""

    ROBOT_LISTENER_API_VERSION = 3

    def __init__(self, out):
        super().__init__(out)
        self.record = {"heals": [], "failed": []}       # a Robot run starts its own record
        self.healed = {}                # old selector -> new, for the rest of the run
        self.tried = set()

    # -------------------------------------------------------- hook

    def start_library_keyword(self, data, implementation, result):
        if getattr(implementation, "owner", None) is None or implementation.owner.name != BROWSER:
            return
        if not data.args or data.name.lower() in NOT_HEALED:
            return
        if data.name.lower() == "wait for elements state" and len(data.args) > 1 \
                and str(data.args[1]).strip().lower() in GONE_STATES:
            return
        try:
            from robot.libraries.BuiltIn import BuiltIn
            selector = BuiltIn().replace_variables(data.args[0])
        except Exception:
            return
        if not isinstance(selector, str) or selector not in self.locators and selector not in self.healed:
            return
        if selector in self.healed:
            data.args = (self.healed[selector],) + tuple(data.args[1:])
            return
        label = self.step_of(selector)
        if label is None or (selector, label) in self.tried:
            return
        browser = BuiltIn().get_library_instance(BROWSER)
        if self.shows(browser, selector):
            return
        self.tried.add((selector, label))
        new = self.heal(browser, label, selector, data.name)
        if new:
            self.healed[selector] = new
            data.args = (new,) + tuple(data.args[1:])

    @staticmethod
    def shows(browser, selector, wait=HEAL_WAIT):
        """Whether an element of `selector` shows within `wait` seconds."""

        end = time.monotonic() + wait
        while True:
            try:
                if browser.get_element_count(selector) > 0:
                    return True
            except Exception:
                pass
            if time.monotonic() >= end:
                return False
            time.sleep(POLL)

    # -------------------------------------------------------- heal

    def heal(self, browser, label, old, keyword):
        """The step's element found again on the live page: its selector, else None (the step fails as before)."""

        folder = self.folder_of(label)
        try:
            scan = json.loads(browser.evaluate_javascript(None, scan_script()))
            url = browser.get_url()
            try:
                browser.take_screenshot(filename=str(folder / SCREENSHOT), fullPage=True)
            except Exception:
                pass                    # the scan is what counts
            new, found = self.find(label, old, keyword, url, scan, folder)
        except Exception as error:
            new, found = None, {"element": None, "why": f"{type(error).__name__}: {str(error)[:200]}"}
        if new and not self.shows(browser, new, wait=0):
            found, new = {"why": f"{new} found again in the scan does not show on the page"}, None
        return self.keep(label, old, keyword, new, found, folder)


# ============================================================
# Command line (a script runtime's run)
# ============================================================

def heal_command(out, selector, scan_file, keyword="", url=""):
    """
    One heal asked by a script runtime: {"new": the selector to act on, or None; "label": the step; "folder":
    where its scan is kept (the runtime saves its screenshot there); "why": when not healed}. A selector that is
    not one of the build's locators as written (one built from a value), or no located step acts on, is not
    healed and not recorded.
    """

    healer = Healer(out, report=say)
    if base_selector(selector) not in healer.bases:
        return {"new": None, "why": "not one of the build's locators as written"}
    label = healer.step_of(selector)
    if label is None:
        return {"new": None, "why": "no located step acts on it"}
    folder = healer.folder_of(label)
    try:
        scan = json.loads(Path(scan_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        healer.keep(label, selector, keyword, None, {"why": f"the page's scan cannot be read: {error}"}, folder)
        return {"new": None, "label": label, "why": "the page's scan cannot be read"}
    new, found = healer.find(label, selector, keyword, url, scan, folder)
    healer.keep(label, selector, keyword, new, found, folder)
    return {"new": new, "label": label, "folder": str(folder), "why": found.get("why")}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 4 and argv[1] == "heal":
        answer = heal_command(argv[0], argv[2], argv[3], *argv[4:6])
    elif len(argv) == 4 and argv[1] == "unshown":
        answer = {"unshown": Healer(argv[0], report=say).unshown(argv[2], argv[3])}
    else:
        say("usage: run_heal.py <out> heal <selector> <scan file> [<keyword> [<url>]] | <out> unshown <old> <new>")
        return 2
    print(json.dumps(answer, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
