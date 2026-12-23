"""One action, then settle, then rescan: the transition between two states."""

import time
from urllib.parse import urlparse
from page_identity import hash_route
from crawl_compare import _url_signature, compare_scans, structural_signature
from crawl_frames import state_id
from crawl_downloads import download_record
from crawl_dialogs import mark_shown_controls
from crawl_perform import _ignored_keys, _option, covered_by_neighbour, describe_action, locator_for, perform
from crawl_popups import detect_popups, dismiss_popups
from crawl_waits import _CHANGE_WATCH_START, _present, _unchanged, precheck, quick_fingerprint
from crawl_watch import ActivityWatch, settle


# ------------------------------------------------------------
# Transitions
# ------------------------------------------------------------

def _path_of(url):
    parsed = urlparse(url or "")
    return (parsed.netloc.lower(), parsed.path)


def _without_noise(effects, noise):
    """Effects with the keys known to change on their own removed."""

    cleaned = dict(effects)
    for field in ("added", "removed", "changed", "restyled"):
        cleaned[field] = [key for key in effects.get(field, []) if key not in noise]
    cleaned["noise_ignored"] = sum(
        1 for field in ("added", "removed", "changed", "restyled")
        for key in effects.get(field, []) if key in noise
    )
    return cleaned


def calibrate_noise(page, before, scan, waits_ms=(700, 1100)):
    """
    Keys that change while nobody acts: scans the page again after each
    wait in waits_ms and compares every sample with `before` and with
    the previous sample (a periodic change can look unchanged in one
    pair). Their changes are later ignored when deciding whether an
    action did anything.
    """

    samples = [before]
    for wait_ms in waits_ms:
        page.wait_for_timeout(wait_ms)
        samples.append(scan(page))

    noise = set()
    pairs = [(samples[0], s) for s in samples[1:]] + list(zip(samples[1:], samples[2:]))
    for first, second in pairs:
        effects = compare_scans(first, second)
        for field in ("added", "removed", "changed", "restyled"):
            noise.update(effects.get(field, []))
    return frozenset(noise)


def _volatile_keys(volatile, *scans):
    """Keys of the elements whose structural signature is volatile."""

    if not volatile:
        return set()
    return {
        entry.get("key") for scan in scans for entry in scan.get("elements", [])
        if structural_signature(entry) in volatile
    }


def act(page, before, action, scan, *, inputs=None, noise=frozenset(), options=None,
        ignore_query_params=None, volatile=frozenset(), popups=None, popups_present=None,
        skip_unchanged_scan=False, before_close=None, allow_writes=False, routes=(), words=None):
    """
    Performs one action on a page in the state scanned as `before` and
    reports the transition.

    Read-only unless allow_writes: a call the action makes that may change
    data on the server (not GET / HEAD / OPTIONS) is not sent, and is listed
    in the transition's write_requests with "blocked": true.

        scan     callable(page) -> scan dict (e.g. page_scanner.scan_page
                 with app / page name bound)
        noise    keys that change without any action (calibrate_noise)
        volatile structural signatures of content that changes between
                 loads (volatile_signatures); ignored like noise and left
                 out of the state ids
        popups   the crawl config, to close a popup / overlay that showed
                 up after `before` and covers the target (the action is
                 then performed once more); None: never
        popups_present  labels of the popups on the page when `before`
                 was scanned (detect_popups; default: when the action starts)
        skip_unchanged_scan  no new scan when nothing in the page changed
                 (no DOM change, same controls and links, same URL):
                 `before` is the scan after it ("scan_skipped": true)
        words    the crawl config's word lists (crawl_words.call_words) the
                 state ids find prices and counts by; None: crawl_words.json's

    Options precheck_ms: first a short check that the target can be acted
    on; a hidden / covered one is not acted on (status "skipped", reason
    "not actionable: hidden", "not_actionable": true; a target that is not
    there at all: status "failed", "not actionable: not found").

    Returns (after_scan, transition). after_scan is None when the action
    failed or was not performed. transition:
        from_state, to_state, action (described), status
        ("ok" | "restyled" | "no_change" | "failed" | "skipped"; "restyled"
        = only class attributes changed), reason, effects (url_changed,
        navigated, left_page, dialog_opened, dialog_closed, added,
        removed, changed, restyled, noise_ignored), settle, duration_ms.
    """

    from page_scanner import mark_user_action

    started = time.monotonic()
    from_state = state_id(before, ignore_query_params=ignore_query_params, volatile=volatile, words=words)
    transition = {
        "from_state": from_state,
        "to_state": None,
        "action": describe_action(action, inputs),
        "status": "failed",
        "reason": None,
        "effects": None,
        "settle": None,
    }

    url_before = page.url
    present = None
    if popups is not None:
        present = popups_present if popups_present is not None else detect_popups(page, popups)
    check_ms = _option(options, "precheck_ms")
    if check_ms:
        why = precheck(page, action, check_ms)
        if why == "covered" and action.get("type") == "click" and action.get("target") \
                and covered_by_neighbour(locator_for(page, action["target"]), check_ms):
            why = None   # a neighbour in its own box on top: its spot is clicked (perform)
            action = {**action, "spot": True}
            transition["clicked_spot"] = True
        elif why == "not found" and action.get("target") and _present(page, action["target"]):
            why = None   # there, just not ready within the check: the action waits for it
        # A popup that opened after the scan is closed by the retry below.
        if why and not (why == "covered" and present is not None
                        and any(p not in present for p in detect_popups(page, popups))):
            # Not there at all (the scan saw it): a failure. Hidden / covered: not acted on.
            transition.update({"status": "failed" if why == "not found" else "skipped",
                               "reason": f"not actionable: {why}", "not_actionable": True,
                               "duration_ms": int((time.monotonic() - started) * 1000)})
            return None, transition
    fingerprint_before = None
    watch = None
    try:
        with ActivityWatch(page, block_writes=not allow_writes) as watch:
            try:
                mark_user_action(page)
            except Exception:
                pass  # the scan still works; elements are just not marked dynamic
            # The controls shown now: those the action shows are judged with the words shown with them.
            mark_shown_controls(page)
            if skip_unchanged_scan:
                try:
                    fingerprint_before = quick_fingerprint(page, with_links=True)
                    page.evaluate(_CHANGE_WATCH_START)
                except Exception:
                    fingerprint_before = None
            try:
                perform(page, action, inputs, _option(options, "element_wait_ms"))
            except Exception as error:
                # A popup that opened on its own (a timer) covers the target:
                # close it and try again. Popups that were part of the state
                # (one the crawl opened) stay: their cover is the state.
                if present is None or "intercepts pointer events" not in str(error):
                    raise
                closed = dismiss_popups(page, popups, timeout_ms=_option(options, "pre_action_wait_ms"),
                                        skip=present, before_close=before_close)
                if not closed:
                    raise
                transition["popups_closed"] = closed
                perform(page, action, inputs, _option(options, "element_wait_ms"))
            transition["settle"] = settle(page, watch, options)
        if fingerprint_before and not transition["settle"]["navigated"] and page.url == url_before \
                and not watch.js_dialogs and not watch.opened_tabs and _unchanged(page, fingerprint_before):
            after = before
            transition["scan_skipped"] = True
        else:
            after = scan(page)
    except Exception as error:
        transition["reason"] = f"{type(error).__name__}: {str(error).splitlines()[0][:300]}"
        transition["duration_ms"] = int((time.monotonic() - started) * 1000)
        if watch is not None and watch.write_requests:
            transition["write_requests"] = watch.write_requests
        return None, transition

    if watch.write_requests:
        transition["write_requests"] = watch.write_requests
    effects = _without_noise(compare_scans(before, after),
                             set(noise) | _volatile_keys(volatile, before, after) | _ignored_keys(before, after))
    effects["url_changed"] = _url_signature(page.url, None, ignore_query_params) \
        != _url_signature(url_before, None, ignore_query_params)
    effects["navigated"] = transition["settle"]["navigated"]
    # A button that moves to another '#' route of an application with routes as pages has left the page too (GAP-49).
    effects["left_page"] = _path_of(page.url) != _path_of(url_before) or bool(
        routes and hash_route(page.url, routes) != hash_route(url_before, routes))
    effects["url"] = page.url
    effects["js_dialogs"] = watch.js_dialogs
    effects["opened_tabs"] = watch.opened_tabs
    # A file the action downloaded (GAP-13): what it is, never kept here (PageCrawl keeps it when asked).
    effects["downloads"] = [
        download_record(d.url, d.suggested_filename, size=watch.download_sizes.get(d.url), found_by="download")
        for d in watch.downloads]
    if watch.downloads:
        transition["_downloads"] = list(watch.downloads)

    to_state = state_id(after, ignore_query_params=ignore_query_params, volatile=volatile, words=words)
    something_happened = (
        effects["url_changed"] or effects["dialog_opened"] or effects["dialog_closed"]
        or effects["added"] or effects["removed"] or effects["changed"]
        or effects["js_dialogs"] or effects["opened_tabs"] or effects["downloads"]
        # A control state only (a field no longer read-only): another state.
        or to_state != from_state
    )
    if something_happened:
        status = "ok"
    elif effects["restyled"]:
        status = "restyled"  # only classes changed: maybe a real "selected", maybe noise
    else:
        status = "no_change"

    transition.update({
        "to_state": to_state,
        "status": status,
        "effects": effects,
        "duration_ms": int((time.monotonic() - started) * 1000),
    })
    return after, transition
