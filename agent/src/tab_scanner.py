"""
Tab scanner: a page scan of a tab open in Chrome, as it is - for a page
no address reaches by itself (a checkout step, a page after a search, a
form half filled, a dialog open). Nothing is opened, clicked or closed in
the tab: what the person sees is what is scanned.

A browser can be read from outside only when it was started with a
debugging port; Chrome (136 and later) allows that only with a profile of
its own, never the everyday one. --open starts Chrome so: its own profile
folder (sign-ins kept between sessions), the port on 127.0.0.1 only.
Chrome, else Edge - not Playwright's own Chromium, which never finishes
the attach (Playwright waits on its browser-UI targets).

The scan is the page scan of page_scanner.py with the page's iframes as a
crawl scans them (crawler.add_frame_scans: its own frames, and other
sites' frames the config allows - frame_allow_patterns, a payment
provider's card fields; their elements' selectors go through the
iframe), saved as a scan-only page
folder (crawler.write_scan_page, source "tab"): the QE platform's scan
inbox compares it with the crawl and saves or discards it.

Command line:
    python agent\\src\\tab_scanner.py --open --profile DIR [--port 9222] [--url URL] [--headless]
    python agent\\src\\tab_scanner.py --list [--port 9222]
    python agent\\src\\tab_scanner.py --scan TAB_ID --out DIR [--port 9222] [--app A] [--name N]
        [--config CFG] [--settle-ms 3000] [--time-limit 180]

    --list      the open tabs as JSON: [{"id", "title", "url"}]
    --scan      the tab of that id (from --list) into the scan-only page
                folder DIR; a line per step (the page, each frame) as it
                goes. A tab attached but sending no frames (an earlier
                connection left it paused) is told to run on, then
                connected to again once (answering); a frame that does
                not answer is left out (crawler.FRAME_READY_MS); a scan that has not finished
                after --time-limit seconds (0: none) stops with the step
                it was at - a page that stopped answering is never
                waited on.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

DEFAULT_PORT = 9222
HOST = "127.0.0.1"          # the debugging port is never opened to other machines
SETTLE_MS = 3000            # a tab still loading is given this long to settle
SHOT_TIMEOUT_MS = 15000
CONNECT_TIMEOUT_MS = 30000  # attaching to the browser; a browser that never answers is named, not waited on
WAKE_WAIT_S = 3             # a paused tab told to run on: how long it may take to send its address
TIME_LIMIT_S = 180          # the whole scan: one still running then is stuck (a page that stopped answering)
STOPPED = 3                 # the exit code of a scan stopped at its time limit
BLANK = "about:blank"       # Open Chrome: an empty page, not the browser's start page


# ============================================================
# The browser
# ============================================================

def browser_candidates():
    """Chrome, then Edge, on this machine (both read the same debugging protocol)."""

    found = []
    if os.name == "nt":
        roots = [os.environ.get(n) for n in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        names = [Path("Google/Chrome/Application/chrome.exe"), Path("Microsoft/Edge/Application/msedge.exe")]
        found += [Path(root) / name for name in names for root in roots if root]
    found += [Path(p) for p in ("/usr/bin/google-chrome", "/usr/bin/chromium",
                                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    # wherever the system puts them on its path (a Linux package, a snap, a symlink in /usr/local/bin)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "msedge", "chrome"):
        on_path = shutil.which(name)
        if on_path:
            found.append(Path(on_path))
    return list(dict.fromkeys(path for path in found if path.exists()))


def browser_path():
    found = browser_candidates()
    return found[0] if found else None


def open_browser(profile, port=DEFAULT_PORT, url=None, executable=None, headless=False):
    """
    Starts the browser with its own profile and the debugging port, apart
    from this process (closing the platform leaves it open), at url - an
    empty page (about:blank) without one, not the browser's start page.
    Returns {"pid", "browser"}.
    """

    executable = Path(executable) if executable else browser_path()
    if not executable:
        raise RuntimeError("no Chrome or Edge found on this machine: install Chrome to scan its tabs")
    Path(profile).mkdir(parents=True, exist_ok=True)
    argv = [str(executable), f"--remote-debugging-port={int(port)}", f"--remote-debugging-address={HOST}",
            f"--user-data-dir={Path(profile).resolve()}", "--no-first-run", "--no-default-browser-check"]
    if headless:
        argv.append("--headless=new")
    argv.append(url or BLANK)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=flags, start_new_session=os.name != "nt")
    return {"pid": process.pid, "browser": str(executable)}


def new_tab(port=DEFAULT_PORT, url=None, timeout=5):
    """A new tab at url (else an empty page) in the browser on the port, in front. Returns its id."""

    request = urllib.request.Request(f"{endpoint(port)}/json/new?{urllib.parse.quote(url or BLANK, safe=':/?&=%#')}",
                                     method="PUT")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        target = json.loads(response.read().decode("utf-8"))
    try:
        urllib.request.urlopen(f"{endpoint(port)}/json/activate/{target.get('id')}", timeout=timeout).close()
    except OSError:
        pass
    return target.get("id")


def endpoint(port):
    return f"http://{HOST}:{int(port)}"


def list_tabs(port=DEFAULT_PORT, timeout=2):
    """
    The open tabs of the browser on the port: [{"id", "title", "url"}],
    web pages only. None when no browser listens there.
    """

    try:
        with urllib.request.urlopen(f"{endpoint(port)}/json/list", timeout=timeout) as response:
            targets = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return [{"id": t.get("id"), "title": t.get("title") or "", "url": t.get("url") or ""}
            for t in targets if t.get("type") == "page" and re.match(r"https?://", t.get("url") or "")]


# ============================================================
# The scan
# ============================================================

def page_name(url):
    """A tab's scan folder: its URL's words, a record's ID left out (page_names.url_folder_name, NEW-173)."""

    from page_names import url_folder_name
    return url_folder_name(url)


def find_tab(browser, tab_id):
    """The Playwright page of the tab with this target id, or None."""

    for context in browser.contexts:
        for page in context.pages:
            try:
                session = context.new_cdp_session(page)
                try:
                    info = session.send("Target.getTargetInfo")["targetInfo"]
                finally:
                    session.detach()
            except Exception:
                continue
            if info.get("targetId") == tab_id:
                return page
    return None


def _has_address(page, wait_s):
    deadline = time.monotonic() + wait_s
    while not page.url:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def _run_on(page):
    """Runtime.runIfWaitingForDebugger on the tab: a tab paused for a debugger goes on."""
    try:
        session = page.context.new_cdp_session(page)
        try:
            session.send("Runtime.runIfWaitingForDebugger")
        finally:
            session.detach()
    except Exception:
        pass


def answering(connect, browser, tab_id, say=None):
    """
    (browser, page) of the tab once it answers the debugging connection.
    A tab attached but sending no frames (no address: an earlier
    connection left it paused, waiting for a debugger) is told to run on;
    still silent, the browser is connected to again once (connect(): a
    new connection). RuntimeError when it still does not answer.
    """

    say = say or progress
    page = find_tab(browser, tab_id)
    if page is None:
        raise RuntimeError(f"no open tab {tab_id}: it was closed, or the browser restarted")
    if page.url:
        return browser, page
    say("the tab sends no address: asking it to run on")
    _run_on(page)
    if _has_address(page, WAKE_WAIT_S):
        return browser, page
    say("still no address: connecting to the browser again")
    browser.close()                 # connected, not launched: disconnects only
    browser = connect()
    page = find_tab(browser, tab_id)
    if page is not None:
        _run_on(page)
        if _has_address(page, WAKE_WAIT_S):
            return browser, page
    browser.close()
    raise RuntimeError(f"tab {tab_id} does not answer the debugging connection (no address): reload it "
                       f"(F5) in Chrome, or open the page in a new tab, then scan again")


def progress(text):
    """One step of the scan, as it happens (the job's log)."""

    print(f"  {text}", flush=True)


def scan_frames(page, scan, config, app, name, build, say=progress):
    """
    The page's iframes into the scan as a crawl scans them
    (crawler.add_frame_scans): the page's own frames, and other sites'
    frames the config allows (frame_allow_patterns: a payment provider's
    card fields); config frame_exclude_patterns left out.
    """

    import crawler
    import page_scanner
    config = config or {}
    if not config.get("scan_frames", True):
        return scan
    return crawler.add_frame_scans(
        page, scan, lambda frame: page_scanner.scan_page(frame, app=app, page_name=name, build=build),
        config.get("frame_exclude_patterns") or (), config.get("frame_allow_patterns") or (), progress=say,
        config=config)


def watchdog(seconds, step):
    """
    A timer that ends the scan after `seconds` (step(): the step it is at):
    a call into a page that stopped answering never returns, so the
    process is stopped, saying where. None for no limit.
    """

    if not seconds:
        return None

    def stop():
        print(f"ERROR: the scan stopped after {seconds} s - the page did not answer (last step: {step()}). "
              f"Scan the tab again once it has finished loading; a frame that never answers can be left out "
              f"with the config's frame_exclude_patterns.", flush=True)
        os._exit(STOPPED)

    timer = threading.Timer(seconds, stop)
    timer.daemon = True
    timer.start()
    return timer


def scan_tab(tab_id, out, port=DEFAULT_PORT, app="app", name=None, config=None, settle_ms=SETTLE_MS,
             time_limit=TIME_LIMIT_S):
    """
    Scans the tab as it is into the scan-only page folder `out`. Returns
    the folder's crawl report. The browser stays open: the scan only
    disconnects from it. Each step is a line as it starts (progress);
    the scan stops after time_limit seconds (watchdog).
    """

    state = {"step": "connecting to the browser"}

    def say(text):
        state["step"] = text
        progress(text)

    timer = watchdog(time_limit, lambda: state["step"])
    try:
        return _scan_tab(tab_id, out, port, app, name, config, settle_ms, say)
    finally:
        if timer:
            timer.cancel()


def _scan_tab(tab_id, out, port, app, name, config, settle_ms, say):

    import crawler
    import page_scanner
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        say(f"connecting to the browser on {endpoint(port)}")

        def connect():
            try:
                return playwright.chromium.connect_over_cdp(endpoint(port), timeout=CONNECT_TIMEOUT_MS)
            except Exception as error:
                raise RuntimeError(f"the browser on {endpoint(port)} did not answer within {CONNECT_TIMEOUT_MS // 1000} s "
                                   f"(open it with --open: Chrome or Edge): {str(error).splitlines()[0]}")

        browser = connect()
        try:
            # Attached, but a tab that never sent its frames would wait forever on every call.
            browser, page = answering(connect, browser, tab_id, say)
            say(f"waiting for the page to settle: {page.url[:120]}")
            page.bring_to_front()           # a tab in the background is not drawn: no screenshot
            crawler.wait_until_stable(page, settle_ms)
            url = page.url
            name = name or page_name(url)
            say("scanning the page")
            scan = page_scanner.scan_page(page, app=app, page_name=name, build="tab")
            say(f"page scanned: {len(scan.get('elements') or [])} elements; its frames")
            scan_frames(page, scan, config, app, name, "tab", say)
            # Plain text the scan leaves out (an order number, a total), as a crawl adds it.
            say("the page's plain text")
            scan = crawler.add_text_pass(page, scan, config or {}, app, name)
            say("screenshot")
            try:
                shot = crawler.page_screenshot(page, config, timeout=SHOT_TIMEOUT_MS)
            except Exception:
                shot = None
            say(f"writing the scan ({len(scan.get('elements') or [])} elements)")
            return crawler.write_scan_page(Path(out), scan, url, name, f"{crawler._slug(app, 'app')}_{name}",
                                           screenshot=shot, config=config, source="tab")
        finally:
            browser.close()                 # connected, not launched: disconnects only


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan a tab open in Chrome, as it is.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--open", action="store_true", help="start Chrome with its own profile and the port")
    mode.add_argument("--list", action="store_true", help="the open tabs as JSON")
    mode.add_argument("--scan", metavar="TAB_ID", help="scan this tab into --out")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--profile", help="--open: the browser's profile folder")
    parser.add_argument("--url", help="--open: the page to open first")
    parser.add_argument("--headless", action="store_true", help="--open: no window (tests)")
    parser.add_argument("--out", help="--scan: the scan-only page folder")
    parser.add_argument("--app", default="app")
    parser.add_argument("--name", help="--scan: the page's name (default from its address)")
    parser.add_argument("--config", help="crawl config (query parameters to ignore, page signature)")
    parser.add_argument("--settle-ms", type=int, default=SETTLE_MS)
    parser.add_argument("--time-limit", type=int, default=TIME_LIMIT_S,
                        help="--scan: stop after this many seconds (0: no limit)")
    args = parser.parse_args(argv)

    if args.open:
        if not args.profile:
            parser.error("--open needs --profile")
        print(json.dumps(open_browser(args.profile, args.port, args.url, headless=args.headless)))
        return 0
    if args.list:
        tabs = list_tabs(args.port)
        if tabs is None:
            print(f"ERROR: no browser with a debugging port on {endpoint(args.port)} (start one with --open)")
            return 1
        print(json.dumps(tabs, indent=2, ensure_ascii=False))
        return 0
    if not args.out:
        parser.error("--scan needs --out")
    config = None
    if args.config:
        import crawler
        config = crawler.load_config(args.config)
    report = scan_tab(args.scan, args.out, args.port, args.app, args.name, config, args.settle_ms, args.time_limit)
    print(f"tab scanned: {report.get('entry_url')} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
