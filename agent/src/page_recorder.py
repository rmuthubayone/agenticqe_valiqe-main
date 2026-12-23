"""
Page recorder: the recorder's action capture, run from Playwright for
Python (no browser extension). A browser window opens on the
application; what the person does there is saved in the recorder's
recording format (<scenario>_<time>.recording.json, read by
recording_reader.py as a crawler journey), and every page they open gets
a page scan, saved as a scan-only page folder (crawler.write_scan_page)
that the QE platform compares with the crawl.

    record_page/capture.js          parts of the recorder's content.js
                                    (record_page/SOURCE.md): clicks, fills,
                                    selects, keys, drags, hovers, uploads,
                                    observations (headings, counters)
    scan_page/playwright-aria.js    element profiles and locators, shared
    scan_page/profile.js            with the page scan (page_scanner.py)

What the extension's background did is done here (Recorder): events in
order (seq), the tab and frame of each, a double click replacing its
first click, an upload joined to the click that opened the file chooser,
new / closed tabs, and a "goto" for a page the person opened. Playwright
does not say how a navigation started: one within NAVIGATION_CAUSE_S of an
action or another navigation on its tab is taken as caused by it, any
other as opened by the person ("goto"; back / forward / reload too).
Secrets are never written: the capture masks sensitive fields (value
null, "masked": true).

Not in the copy, so not recorded: validations, hovers by shortcut, step
markers, page names, screenshots, API calls, data parameters.

No automatic sign-in: the person signs in in the window. With --profile
the browser keeps its cookies between recordings.

Command line:
    python agent\\src\\page_recorder.py <url> --scenario NAME --out DIR [--app A]
        [--description D] [--profile DIR] [--scans DIR] [--config CFG]
        [--stop-file F] [--max-minutes 240] [--headless] [--script STEPS.json]

    --scans     a scan-only page folder per page opened (<n>-<page>/), and
                scans.json listing them
    --stop-file the recording stops when this file appears (also when the
                window is closed, or after --max-minutes)
    --script    steps done by Playwright instead of a person (tests):
                [{"do": "goto"|"click"|"fill"|"press"|"select"|"wait",
                  "selector": ..., "value": ...}]
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import page_scanner   # noqa: E402  (agent/src on sys.path first)


# Injection order matters: profile.js reads self.__pwAria, capture.js self.__recProfile.
CAPTURE_FILES = (HERE / "scan_page" / "playwright-aria.js", HERE / "scan_page" / "profile.js",
                 HERE / "record_page" / "capture.js")

RECORDER_VERSION = page_scanner.RECORDER_VERSION
NAVIGATION_CAUSE_S = 10      # a navigation this soon after an action / navigation on its tab was caused by it
DOUBLE_CLICK_MS = 1000
UPLOAD_AFTER_CLICK_MS = 120000
SAVE_EVERY_S = 2.0
SCAN_SETTLE_MS = 8000        # how long a page to scan may take to settle (crawler.wait_until_stable)


# ============================================================
# Helpers
# ============================================================

def _now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _local_time(iso):
    try:
        moment = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except (AttributeError, ValueError):
        return iso
    offset = moment.strftime("%z")
    return f"{moment:%Y-%m-%d %H:%M:%S} (UTC{offset[:3]}:{offset[3:]})"


def file_slug(text, fallback):
    """The recorder's fileSlug (shared.js)."""

    return re.sub(r"[^\w-]+", "-", str(text or fallback)).strip("-").lower() or fallback


def screen_key(url):
    """A screen of a page: its address without the query (the recorder's screen: path, #route)."""

    match = re.match(r"^(https?://[^/?#]+)([^?#]*)(?:\?[^#]*)?(#!?/[^?]*)?", url or "")
    return (match.group(1).lower() + (match.group(2) or "/") + (match.group(3) or "")) if match else url


def capture_sources():
    return [path.read_text(encoding="utf-8") for path in CAPTURE_FILES]


# ============================================================
# Recorder: the extension's background, for a Playwright context
# ============================================================

class Recorder:
    """
    Records a Playwright browser context: install() before the pages
    open, then save() whenever wanted (the file is rewritten), stop() at
    the end. scans_dir: a page scan per page opened (scan_pending()).
    """

    def __init__(self, context, app, scenario, out_dir, description=None, scans_dir=None, config=None):
        self.context = context
        self.app, self.scenario = app, scenario
        self.config = config or {}
        self.events = []
        self.tabs = {}            # page -> tab id
        self.activity = {}        # tab id -> monotonic time of its last action / navigation
        self.opened = set()       # tabs a page opened
        self.started = _now_utc()
        self.meta = {"app": app, "scenario": scenario, "description": description or "", "dataScan": 1,
                     "recordedAt": self.started, "recorderVersion": RECORDER_VERSION,
                     "recordedWith": "page_recorder.py (recorder capture, no extension)"}
        self.out_file = Path(out_dir) / (f"{file_slug(scenario, 'recording')}_"
                                         f"{datetime.now():%Y%m%d-%H%M%S}.recording.json")
        self.scans_dir = Path(scans_dir) if scans_dir else None
        self.scan_queue, self.scanned, self.scans = [], set(), []
        self.dirty, self.saved_at, self.ended = False, 0.0, None
        self._scan_browser = None

    # -------------------------------------------------------- setup

    def install(self):
        self.context.expose_binding("__qeRecord", self._on_event)
        for source in capture_sources():
            self.context.add_init_script(source)
        self.context.on("page", self._on_page)
        for page in self.context.pages:
            self._on_page(page)

    def _tab(self, page):
        if page not in self.tabs:
            self.tabs[page] = len(self.tabs) + 1
        return self.tabs[page]

    def _on_page(self, page):
        if page in self.tabs:
            return
        tab = self._tab(page)
        opener = None
        try:
            opener = page.opener()
        except Exception:
            pass
        if opener is not None and opener in self.tabs:
            self.opened.add(tab)
            self.activity[tab] = time.monotonic()
            self._append({"type": "newTab", "tabId": tab, "sourceTabId": self.tabs[opener], "url": page.url,
                          "frame": {"top": True, "url": page.url}})
        page.on("framenavigated", lambda frame: self._on_navigation(page, frame))
        page.on("close", lambda _page: self._on_close(page))

    def _on_close(self, page):
        tab = self.tabs.get(page)
        if tab is not None and any(e.get("tabId") == tab for e in self.events):
            self._append({"type": "closeTab", "tabId": tab})

    def _on_navigation(self, page, frame):
        if frame != page.main_frame or not re.match(r"^https?:", frame.url or "", re.I):
            return
        tab = self._tab(page)
        now = time.monotonic()
        caused = now - self.activity.get(tab, -1e9) < NAVIGATION_CAUSE_S
        first = not any(e.get("tabId") == tab and e.get("url") for e in self.events)
        self.activity[tab] = now
        if (first and tab not in self.opened) or not caused:
            last = next((e for e in reversed(self.events) if e.get("tabId") == tab and e.get("url")), None)
            kind = "reload" if last and last.get("type") in ("goto", "reload") and last["url"] == frame.url else "goto"
            self._append({"type": kind, "url": frame.url, "pageTitle": self._title(page), "tabId": tab,
                          "frame": {"top": True, "url": frame.url}})
        self._want_scan(frame.url)

    @staticmethod
    def _title(page):
        try:
            return page.title()
        except Exception:
            return None

    # -------------------------------------------------------- events from the pages

    def _on_event(self, source, event):
        page, frame = source.get("page"), source.get("frame")
        if not isinstance(event, dict) or page is None:
            return
        tab = self._tab(page)
        event = dict(event)
        page_url, frame_path = event.pop("pageUrl", None), event.pop("framePath", None)
        top = frame == page.main_frame
        event.update({"url": page_url or page.url, "pageTitle": event.get("pageTitle") or None, "tabId": tab,
                      "frame": {"top": top, "url": frame.url if frame else page.url,
                                **({} if top else {"path": frame_path})}})
        if event.get("pageTitle") is None:
            event.pop("pageTitle")
        self.activity[tab] = time.monotonic()
        self._append(event)
        if top:
            self._want_scan(page.url)

    def _append(self, event):
        """appendNow of the extension's background: the merge rules, then the next seq."""

        event.setdefault("ts", int(time.time() * 1000))
        last = self.events[-1] if self.events else None
        element = event.get("element") or {}
        if event.get("type") == "dblclick" and last and last.get("type") == "click" \
                and last.get("tabId") == event.get("tabId") \
                and (last.get("element") or {}).get("cssPath") == element.get("cssPath") \
                and event["ts"] - last.get("ts", 0) < DOUBLE_CLICK_MS:
            self.events.pop()
        if event.get("type") == "upload" and last and last.get("type") == "click" and not last.get("upload") \
                and last.get("tabId") == event.get("tabId") and event["ts"] - last.get("ts", 0) < UPLOAD_AFTER_CLICK_MS:
            last["upload"] = {"files": event.get("files"), "input": event.get("element")}
            self.dirty = True
            return
        event["seq"] = (self.events[-1]["seq"] if self.events else 0) + 1
        self.events.append(event)
        self.dirty = True

    # -------------------------------------------------------- the recording file

    def recording(self):
        """The recording in the recorder's export shape (shared.js buildExport)."""

        ended = self.ended or _now_utc()
        meta = dict(self.meta)
        if self.ended:
            meta["endedAt"] = self.ended
        return {
            "//": f"Recorder {RECORDER_VERSION} (page_recorder.py) - capture started {_local_time(self.started)}",
            "version": 1, "tool": "recorder", "meta": meta, "events": self.events,
            "//end": (f"Capture ended {_local_time(ended)}" if self.ended
                      else f"Still recording at export time {_local_time(ended)}"),
        }

    def save(self, force=False):
        if not (self.dirty or force):
            return self.out_file
        self.out_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.out_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.recording(), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.out_file)
        self.dirty, self.saved_at = False, time.monotonic()
        return self.out_file

    def stop(self):
        """Flushes what is still being typed, then saves the recording as ended."""

        for page in list(self.tabs):
            try:
                for frame in page.frames:
                    frame.evaluate("() => window.__qeRecorderFlush && window.__qeRecorderFlush()")
                page.wait_for_timeout(300)   # the flushed fills arrive through the binding
            except Exception:
                pass
        self.ended = _now_utc()
        return self.save(force=True)

    # -------------------------------------------------------- page scans

    def _want_scan(self, url):
        if self.scans_dir is None or not re.match(r"^https?:", url or "", re.I):
            return
        key = screen_key(url)
        if key not in self.scanned and all(key != k for k, _ in self.scan_queue):
            self.scan_queue.append((key, url))

    def scan_pending(self, playwright):
        """
        Scans the next page waiting, in a browser of its own with the
        recording's cookies (the person's window is never blocked): the
        page opened at its address, popups closed, settled - its entry
        state, as a crawl's first state. Returns the folder or None.
        """

        if not self.scan_queue:
            return None
        key, url = self.scan_queue.pop(0)
        self.scanned.add(key)
        import crawler
        from page_names import url_folder_name
        name = url_folder_name(url)          # a record's ID left out (NEW-173)
        folder = self.scans_dir / f"{len(self.scans) + 1:02d}-{name}"
        row = {"folder": folder.name, "url": url, "scanned_at": _now_utc()}
        try:
            if self._scan_browser is None:
                self._scan_browser = playwright.chromium.launch(headless=True)
            context = self._scan_browser.new_context(storage_state=self.context.storage_state(),
                                                     viewport={"width": 1366, "height": 900})
            try:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                crawler.dismiss_popups(page, self.config, wait_ms=1500)
                crawler.wait_until_stable(page, SCAN_SETTLE_MS)
                scan = page_scanner.scan_page(page, app=self.app, page_name=name, build="recorder")
                if (self.config or {}).get("scan_frames", True):
                    # Its iframes as a crawl scans them (a payment provider's card fields).
                    crawler.add_frame_scans(
                        page, scan, lambda frame: page_scanner.scan_page(frame, app=self.app, page_name=name,
                                                                         build="recorder"),
                        (self.config or {}).get("frame_exclude_patterns") or (),
                        (self.config or {}).get("frame_allow_patterns") or (), config=self.config)
                # Plain text the scan leaves out (an order number, a total), as a crawl adds it.
                scan = crawler.add_text_pass(page, scan, self.config or {}, self.app, name)
                shot = crawler.page_screenshot(page, self.config)
                report = crawler.write_scan_page(folder, scan, url, name, f"{crawler._slug(self.app, 'app')}_{name}",
                                                 screenshot=shot, config=self.config, source="recording")
                row.update(title=(scan.get("meta") or {}).get("title"), elements=len(scan.get("elements") or []),
                           control_kinds=len(report.get("page_signature") or []))
            finally:
                context.close()
        except Exception as error:   # a page that cannot be scanned must not stop the recording
            row["error"] = str(error).splitlines()[0][:300]
        self.scans.append(row)
        self.scans_dir.mkdir(parents=True, exist_ok=True)
        (self.scans_dir / "scans.json").write_text(json.dumps({"recording": self.out_file.name, "scans": self.scans},
                                                              indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"page scan {folder.name}: {row.get('error') or str(row.get('elements')) + ' elements'}", flush=True)
        return folder

    def close(self):
        if self._scan_browser is not None:
            try:
                self._scan_browser.close()
            except Exception:
                pass
            self._scan_browser = None


# ============================================================
# A recording session
# ============================================================

def _run_script(page, steps):
    for step in steps:
        do, selector, value = step.get("do"), step.get("selector"), step.get("value")
        if do == "goto":
            page.goto(value, wait_until="domcontentloaded")
        elif do == "click":
            page.click(selector)
        elif do == "fill":
            page.click(selector)
            page.keyboard.type(str(value))
        elif do == "press":
            page.press(selector or "body", value)
        elif do == "select":
            page.select_option(selector, value)
        elif do == "wait":
            page.wait_for_timeout(int(value or 500))
        page.wait_for_timeout(300)


def record(url, out_dir, scenario, app="app", description=None, profile=None, scans_dir=None, config=None,
           stop_file=None, max_minutes=240, headless=False, script=None, playwright=None):
    """
    Opens the window, records until it is closed / the stop file appears /
    time is up. Returns the file. playwright: a running sync Playwright to
    use (else one is started).
    """

    if playwright is None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as started:
            return _record(started, url, out_dir, scenario, app, description, profile, scans_dir, config,
                           stop_file, max_minutes, headless, script)
    return _record(playwright, url, out_dir, scenario, app, description, profile, scans_dir, config,
                   stop_file, max_minutes, headless, script)


def _record(playwright, url, out_dir, scenario, app, description, profile, scans_dir, config, stop_file,
            max_minutes, headless, script):
    stop_file = Path(stop_file) if stop_file else None
    deadline = time.monotonic() + max_minutes * 60
    options = {"headless": headless}
    if not headless:
        options["no_viewport"] = True
    if profile:
        context = playwright.chromium.launch_persistent_context(str(profile), **options)
    else:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(**({"no_viewport": True} if not headless else {}))
        context.on("close", lambda _context: browser.close())
    recorder = Recorder(context, app, scenario, out_dir, description, scans_dir, config)
    recorder.install()
    page = context.pages[0] if context.pages else context.new_page()
    recorder._on_page(page)
    page.goto(url, wait_until="domcontentloaded")
    print(f"recording {scenario!r} -> {recorder.out_file}", flush=True)
    print("record in the browser window; close it (or press Stop in the platform) to finish", flush=True)
    try:
        if script:
            _run_script(page, script)
        while True:
            if stop_file and stop_file.exists():
                print("stop asked", flush=True)
                break
            if time.monotonic() > deadline:
                print(f"time limit ({max_minutes} min) reached", flush=True)
                break
            if script and not recorder.scan_queue:
                break
            live = [p for p in context.pages if not p.is_closed()]
            if not live:
                print("the window was closed", flush=True)
                break
            if recorder.scan_queue:
                recorder.scan_pending(playwright)
            live[0].wait_for_timeout(250)
            if time.monotonic() - recorder.saved_at > SAVE_EVERY_S:
                recorder.save()
    except Exception as error:
        if "closed" not in str(error).lower():
            raise
        print("the window was closed", flush=True)
    finally:
        out = recorder.stop()
        recorder.close()
        try:
            context.close()
        except Exception:
            pass
    actions = sum(1 for e in recorder.events if e.get("type") not in ("goto", "newTab", "closeTab", "observe"))
    print(f"saved {out}: {len(recorder.events)} events, {actions} actions, {len(recorder.scans)} page scans", flush=True)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record a flow in a browser window (recorder capture, no extension).")
    parser.add_argument("url")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--out", required=True, help="folder of the recording file")
    parser.add_argument("--app", default="app")
    parser.add_argument("--description")
    parser.add_argument("--profile", help="browser profile folder (keeps the sign-in between recordings)")
    parser.add_argument("--scans", help="folder of the page scans (one scan-only page folder per page)")
    parser.add_argument("--config", help="crawl config (popups to close before a scan, query parameters to ignore)")
    parser.add_argument("--stop-file")
    parser.add_argument("--max-minutes", type=float, default=240)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--script", help="JSON steps done by Playwright (tests)")
    args = parser.parse_args(argv)
    config = None
    if args.config:
        import crawler
        config = crawler.load_config(args.config)   # with the crawler's defaults (popup words ...)
    script = json.loads(Path(args.script).read_text(encoding="utf-8")) if args.script else None
    record(args.url, args.out, args.scenario, app=args.app, description=args.description, profile=args.profile,
           scans_dir=args.scans, config=config, stop_file=args.stop_file, max_minutes=args.max_minutes,
           headless=args.headless, script=script)
    return 0


if __name__ == "__main__":
    sys.exit(main())
