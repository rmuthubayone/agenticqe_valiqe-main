"""
Page scanner: the recorder's "Scan page", run from Playwright for Python.

Injects the scan code kept in agent/src/scan_page/ (copied from the recorder, see
agent/src/scan_page/SOURCE.md) into the page's main frame and returns the scan in
the recorder's n.scan.json format, so dom_pruner.py and the rest of the
pipeline read it like a recorder scan.

    playwright-aria.js   Playwright's role / accessible-name code (self.__pwAria)
    profile.js           element profiles, locators, page scan  (self.__recProfile)
    scan_file.js         scan-file builder and element keys     (self.__agentScanFile)

Library use (an open Playwright page):
    from page_scanner import scan_page, save_scan
    scan = scan_page(page, app="ariat", page_name="Home", build="crawler")
    save_scan(scan, "crawl_out/1.scan.json")

Command line (opens the URL, scans once, saves):
    python agent\\src\\page_scanner.py <url> <out.scan.json> [--app A] [--page P]
        [--build B] [--headed] [--wait-ms 3000]
"""

import argparse
import json
from pathlib import Path


SCAN_CODE_DIR = Path(__file__).resolve().parent / "scan_page"

# Injection order matters: profile.js reads self.__pwAria when it loads.
SCAN_FILES = ("playwright-aria.js", "profile.js", "scan_file.js")

# Same settings as the recorder's "Scan page" (recorder-extension/content.js).
SCAN_OPTIONS = {"max": 2000, "totalMs": 90000, "perElementMs": 150}

# Recorder release the scan code was copied from (meta.recorderVersion).
RECORDER_VERSION = "2.11.2"


# ============================================================
# Injection
# ============================================================

_sources = None


def scan_sources():
    """The scan code files, read once."""

    global _sources

    if _sources is None:
        _sources = [
            (SCAN_CODE_DIR / name).read_text(encoding="utf-8")
            for name in SCAN_FILES
        ]

    return _sources


def inject(page):
    """
    Loads the scan code into the page's main frame. Idempotent: the
    files skip themselves when already loaded. page.evaluate is used
    (not a script tag) so a Content-Security-Policy cannot block it.
    """

    if page.evaluate("() => !!(self.__recProfile && self.__agentScanFile)"):
        return

    for source in scan_sources():
        page.evaluate(source)


# ============================================================
# Scan
# ============================================================

def scan_page(page, app="app", page_name=None, build="crawler", role=None,
              options=None):
    """
    Scans the current page; returns the scan dict (recorder format:
    version, tool, meta, elements [{key, element}]).
    """

    inject(page)

    # JSON.stringify drops undefined; the round trip through Playwright
    # turns it into null, so the scan goes through JSON in the page.
    return json.loads(page.evaluate(
        """([options, args]) => {
            const result = self.__recProfile.scanPage(options);
            return JSON.stringify(self.__agentScanFile.buildScan({ result, ...args }).scan);
        }""",
        [
            options or SCAN_OPTIONS,
            {
                "app": app,
                "page": page_name,
                "build": build,
                "role": role,
                "recorderVersion": RECORDER_VERSION,
            },
        ],
    ))


def mark_user_action(page):
    """
    Tells the recorder's screen tracker that a user action follows:
    elements added after it are profiled as dynamic (renderingType).
    """

    inject(page)
    page.evaluate("() => self.__recProfile.screen.markUserAction()")


def save_scan(scan, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(scan, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


# ============================================================
# Command line
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Scan one page into a recorder-format scan file.")
    parser.add_argument("url")
    parser.add_argument("out")
    parser.add_argument("--app", default="app")
    parser.add_argument("--page", default=None)
    parser.add_argument("--build", default="crawler")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--wait-ms", type=int, default=3000)
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(args.url, wait_until="load", timeout=90000)
        page.wait_for_timeout(args.wait_ms)

        scan = scan_page(page, app=args.app, page_name=args.page, build=args.build)
        save_scan(scan, args.out)
        browser.close()

    meta = scan["meta"]
    print(f"{args.out}: {meta['elements']} elements ({meta['static']} static), "
          f"{meta['found']} found, {meta['ms']} ms")


if __name__ == "__main__":
    main()
