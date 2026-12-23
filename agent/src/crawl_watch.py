"""Watching a page while it acts: activity, the write guard and settling after an action."""

import contextlib
import re
import time
from crawl_frames import TAB_SETTLE_MS
from crawl_downloads import _note_length
from crawl_perform import _NETWORK_TYPES, _option, _QUIET_SCRIPT, NAVIGATION_READY


# ------------------------------------------------------------
# Settling
# ------------------------------------------------------------

READ_METHODS = ("GET", "HEAD", "OPTIONS")
MAX_WRITE_REQUESTS = 20   # per action, in the page report


class ActivityWatch:
    """
    Watches a page while an action runs: main-frame navigations and the
    page's own fetch / XHR calls still in flight. Use as a context
    manager around the action and the settle.
    """

    def __init__(self, page, block_writes=False, allow_write=None):
        self.page = page
        self.navigated = False
        self.in_flight = set()
        self.js_dialogs = []    # [{"type", "message"}] alert / confirm / prompt shown
        self.opened_tabs = []   # URLs of pages the action opened (closed again)
        self.downloads = []     # the browser's downloads the action started (Playwright Download objects)
        self.download_sizes = {}    # url -> the answer's Content-Length: a download's size without waiting for its file
        self.write_requests = []  # [{"method", "url"}] calls that may change data on the server (not GET)
        # Exploration is read-only: a call that may change data is not sent
        # ("blocked": true in write_requests). A crawl config allows them
        # with "allow_write_requests": true.
        self.block_writes = block_writes
        # allow_write(request) -> True lets one call through the block (a sign-in's own form submission, DEC-29);
        # it is sent and listed in write_requests without "blocked".
        self.allow_write = allow_write

    def _may_pass(self, request):
        try:
            return bool(self.allow_write and self.allow_write(request))
        except Exception:
            return False

    def _on_navigated(self, frame):
        if frame == self.page.main_frame:
            self.navigated = True

    def _on_request(self, request):
        if request.resource_type in _NETWORK_TYPES:
            self.in_flight.add(request)
        try:
            method = (request.method or "GET").upper()
            if method not in READ_METHODS and len(self.write_requests) < MAX_WRITE_REQUESTS:
                call = {"method": method, "url": request.url.split("?")[0].split("#")[0]}
                if self.block_writes and not self._may_pass(request):
                    call["blocked"] = True
                self.write_requests.append(call)
        except Exception:
            pass

    def _route(self, route):
        try:
            if (route.request.method or "GET").upper() not in READ_METHODS and not self._may_pass(route.request):
                route.abort("blockedbyclient")
                return
        except Exception:
            pass
        try:
            route.fallback()   # a read: on to the context's own routes, else the network
        except Exception:
            pass

    def _on_request_done(self, request):
        self.in_flight.discard(request)

    def _on_dialog(self, dialog):
        # Alerts can only be accepted; confirm / prompt are dismissed so a
        # crawler never confirms anything.
        self.js_dialogs.append({"type": dialog.type, "message": dialog.message[:300]})
        try:
            if dialog.type in ("alert", "beforeunload"):
                dialog.accept()
            else:
                dialog.dismiss()
        except Exception:
            pass

    def _on_download(self, download):
        self.downloads.append(download)

    def _on_response(self, response):
        _note_length(self.download_sizes, response)

    def _on_new_page(self, new_page):
        # The tab's address once it has settled (SEC-60): a tab that sends itself on to another site after it
        # loaded is recorded where it went, so only a tab that stays on the site is crawled.
        try:
            new_page.wait_for_load_state("load", timeout=10000)
            new_page.wait_for_timeout(TAB_SETTLE_MS)
            new_page.wait_for_load_state("load", timeout=10000)
        except Exception:
            pass
        self.opened_tabs.append(new_page.url)
        try:
            new_page.close()
        except Exception:
            pass

    def __enter__(self):
        if self.block_writes:
            self.page.route("**/*", self._route)
        self.page.on("framenavigated", self._on_navigated)
        self.page.on("request", self._on_request)
        self.page.on("requestfinished", self._on_request_done)
        self.page.on("requestfailed", self._on_request_done)
        self.page.on("dialog", self._on_dialog)
        self.page.on("download", self._on_download)
        self.page.on("response", self._on_response)
        self.page.context.on("page", self._on_new_page)
        return self

    def __exit__(self, *exc):
        self.page.remove_listener("framenavigated", self._on_navigated)
        self.page.remove_listener("request", self._on_request)
        self.page.remove_listener("requestfinished", self._on_request_done)
        self.page.remove_listener("requestfailed", self._on_request_done)
        self.page.remove_listener("dialog", self._on_dialog)
        self.page.remove_listener("download", self._on_download)
        self.page.remove_listener("response", self._on_response)
        self.page.context.remove_listener("page", self._on_new_page)
        if self.block_writes:
            try:
                self.page.unroute("**/*", self._route)
            except Exception:
                pass
        return False


MAX_GUARD_BLOCKED = 50    # calls a WriteGuard lists (the count goes on)


class WriteGuard:
    """
    Write blocking on a whole browser context for a crawl's life (SEC-68): a call that may change data (not
    GET, HEAD, OPTIONS) is not sent from any of its pages - a tab an action opened, a timer or a debounced save
    firing after the action, the page between actions - and a WebSocket's messages from the page are dropped
    (the server's still reach the page). The steps the config's author wrote (login, pre_actions, journey
    steps) send theirs: opened(page) lets the calls of that one page through while the step runs, nothing else.
    The context is made with service_workers="block": a service worker's own calls would pass no route.
    """

    def __init__(self, context):
        self.open_page = None
        self.blocked = []
        self.count = 0
        context.route("**/*", self._route)
        try:
            context.route_web_socket(re.compile(".*"), self._socket)
        except Exception:
            pass      # an older Playwright: no WebSocket routing

    def _note(self, method, url):
        self.count += 1
        if len(self.blocked) < MAX_GUARD_BLOCKED:
            self.blocked.append({"method": method, "url": str(url).split("?")[0].split("#")[0], "blocked": True})

    def _route(self, route):
        try:
            request = route.request
            method = (request.method or "GET").upper()
            if method not in READ_METHODS:
                try:
                    page = request.frame.page
                except Exception:
                    page = None
                if self.open_page is None or page is not self.open_page:
                    self._note(method, request.url)
                    route.abort("blockedbyclient")
                    return
        except Exception:
            pass
        try:
            route.fallback()
        except Exception:
            pass

    def _socket(self, socket):
        try:
            server = socket.connect_to_server()
        except Exception:
            try:
                socket.close()
            except Exception:
                pass
            return

        def from_page(message):
            if self.open_page is not None:
                server.send(message)
            else:
                self._note("WEBSOCKET", socket.url)
        socket.on_message(from_page)

    @contextlib.contextmanager
    def opened(self, page):
        """The calls of `page` are sent while the block runs (a step the config's author wrote)."""

        before, self.open_page = self.open_page, page
        try:
            yield
        finally:
            self.open_page = before


class PageFrozen(RuntimeError):
    """The page's own scripts keep its tab busy: no script of ours runs there."""


def _check_responsive(page, options):
    """
    Raises PageFrozen when the page does not run a trivial script within
    frozen_ms: its own JavaScript is stuck (an endless loop). Any other
    script call would then wait forever - page.evaluate has no timeout;
    wait_for_function has one.
    """

    frozen_ms = _option(options, "frozen_ms")
    if not frozen_ms:
        return
    try:
        page.wait_for_function("() => true", timeout=frozen_ms)
    except Exception as error:
        if "Timeout" in type(error).__name__ or "Timeout " in str(error):
            raise PageFrozen(f"the page does not respond: its scripts keep it busy "
                             f"(no answer in {frozen_ms / 1000:.0f} s)") from None
        # A navigation under way: the quiet wait below handles it.


def settle(page, watch, options=None):
    """
    Waits until the page has settled after an action:
      1. a navigation started -> wait for DOMContentLoaded (NAVIGATION_READY);
      2. the action's fetch / XHR calls finished (at most network_wait_ms);
      3. no element inserted or removed for quiet_ms.
    Everything within action_timeout_ms. Returns what happened:
    {"navigated", "loaded", "network_idle", "quiet", "waited_ms"}.
    A frozen page (its scripts never answer) raises PageFrozen.
    """

    started = time.monotonic()
    total_ms = _option(options, "action_timeout_ms")

    def remaining_ms():
        return max(0, total_ms - int((time.monotonic() - started) * 1000))

    # Give a click time to start its navigation / requests.
    page.wait_for_timeout(100)

    loaded = True
    if watch.navigated:
        try:
            page.wait_for_load_state(NAVIGATION_READY, timeout=max(1, remaining_ms()))
        except Exception:
            loaded = False

    network_deadline = time.monotonic() + min(_option(options, "network_wait_ms"), remaining_ms()) / 1000
    while watch.in_flight and time.monotonic() < network_deadline:
        page.wait_for_timeout(50)
    network_idle = not watch.in_flight

    _check_responsive(page, options)
    quiet = {"quiet": False}
    for _ in range(3):  # the page may navigate while we wait
        try:
            quiet = page.evaluate(_QUIET_SCRIPT, {
                "quietMs": _option(options, "quiet_ms"),
                "maxMs": max(_option(options, "quiet_ms"), remaining_ms()),
            })
            break
        except Exception:
            watch.navigated = True
            try:
                page.wait_for_load_state(NAVIGATION_READY, timeout=max(1, remaining_ms()))
            except Exception:
                loaded = False

    return {
        "navigated": watch.navigated,
        "loaded": loaded,
        "network_idle": network_idle,
        "quiet": bool(quiet.get("quiet")),
        "waited_ms": int((time.monotonic() - started) * 1000),
    }
