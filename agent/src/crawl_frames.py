"""Frames and tabs of a page, near matches between states, and the state id."""

import hashlib
import re
from urllib.parse import urlparse
from crawl_common import _flatten, _name, _visible
from crawl_compare import _identity_tokens, _normalize_numbers, _scan_url, _url_signature, structural_signature
from crawl_forms import add_form_values


# ------------------------------------------------------------
# Frames of the same site (a form or widget inside an iframe), and
# frames of other sites the config allows: a payment provider's card
# fields (config frame_allow_patterns, regular expressions on the
# frame URL). Other cross-site frames (ads, trackers, players) are
# left out.
# ------------------------------------------------------------

# Smaller frames are trackers / pixels, not content. A frame may be one
# line high: a payment provider's card field is an 18 px frame.
FRAME_MIN_SIZE = 20          # width
FRAME_MIN_HEIGHT = 8
# A frame must answer (its document past loading) within this long before
# it is scanned; one that does not - still loading, suspended - is left
# out and named in the scan (meta.frames_skipped), never waited on.
FRAME_READY_MS = 20000
MAX_TAB_PAGES = 10           # new tabs one page's actions open that site mode crawls as pages
TAB_SETTLE_MS = 1000         # a new tab's wait after it loaded, for a redirect it makes itself
FRAME_MAX_DEPTH = 3          # an iframe in an iframe in an iframe; deeper ones are named, not scanned
FRAME_HOP = ">>>"            # between the selectors of a frame path (dom_pruner, framework_publisher)
FRAME_READY_SCRIPT = "() => document.readyState !== 'loading'"

# A selector for the iframe element, unique in its document: id, else
# name / title / src when unique, else its position.
_FRAME_SELECTOR_SCRIPT = r"""
(el) => {
  const unique = (sel) => { try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
  if (el.id && unique(`iframe#${CSS.escape(el.id)}`)) return `iframe#${CSS.escape(el.id)}`;
  for (const attr of ["name", "title", "src"]) {
    const value = el.getAttribute(attr);
    const sel = value ? `iframe[${attr}=${JSON.stringify(value)}]` : null;
    if (sel && unique(sel)) return sel;
  }
  return `iframe >> nth=${[...document.querySelectorAll("iframe")].indexOf(el)}`;
}
"""


def _frame_url(frame):
    """
    The frame's address. Playwright attached to a browser already open
    (a tab scan) may not know it for a frame of another site: the
    frame says where it is.
    """

    if frame.url:
        return frame.url
    try:
        return frame.evaluate("() => location.href") or ""
    except Exception:
        return ""


def _same_site_frames(page, exclude=(), allow=(), parent=None):
    """
    [(frame, selector)]: the page's own visible iframes (same scheme +
    host), and those of other sites whose URL matches an `allow` pattern
    (config frame_allow_patterns), in page order; not those whose URL or
    selector matches an `exclude` pattern (config frame_exclude_patterns).
    parent: the frame whose own iframes these are (default: the page's).
    """

    patterns = [re.compile(pattern) for pattern in exclude or ()]
    allowed = [re.compile(pattern) for pattern in allow or ()]
    origin = urlparse(page.url)
    parent = parent or page.main_frame
    frames = []
    for frame in page.frames:
        if frame.parent_frame is not parent:
            continue
        where = urlparse(_frame_url(frame))
        if where.scheme not in ("http", "https"):
            continue
        if ((where.scheme, where.netloc) != (origin.scheme, origin.netloc) and
            not any(pattern.search(where.geturl()) for pattern in allowed)):
            continue
        if any(pattern.search(where.geturl()) for pattern in patterns):
            continue
        try:
            handle = frame.frame_element()
            box = handle.bounding_box()
            if not box or box["width"] < FRAME_MIN_SIZE or box["height"] < FRAME_MIN_HEIGHT:
                continue
            selector = handle.evaluate(_FRAME_SELECTOR_SCRIPT)
            if any(pattern.search(selector) for pattern in patterns):
                continue
            frames.append((frame, selector))
        except Exception:
            continue
    return frames


def add_frame_scans(page, scan, scan_frame, exclude=(), allow=(), progress=None, ready_ms=FRAME_READY_MS,
                    max_depth=FRAME_MAX_DEPTH, config=None):
    """
    Adds the elements of the page's iframes (same site, or allowed) to
    the scan: keys "frame<k>:<key>", element.frame = the iframe's selector
    (actions find them inside it), element.frameUrl. An iframe inside an
    iframe is scanned too, up to max_depth frames deep (config
    frame_max_depth): its element.frame is the frame path, outermost first
    ("iframe#a >>> iframe#b", the FRAME_HOP form the publisher reads); the
    page's own iframes are numbered first. scan_frame(frame) -> the frame's
    scan. meta.frames lists the frames scanned; `exclude` / `allow`:
    patterns of frames left out / let in (_same_site_frames). A frame that
    does not answer within ready_ms, or is deeper than max_depth, is left
    out (meta.frames_skipped). progress(text): a line per frame. config: the crawl's (its words tell a private
    field: add_form_values). Returns the scan.
    """

    frames = [(frame, selector, selector, 1) for frame, selector in _same_site_frames(page, exclude, allow)]
    number = 0
    while number < len(frames):
        frame, selector, path, depth = frames[number]
        number += 1
        if progress:
            progress(f"frame {number} of {len(frames)}: {_frame_url(frame)[:100]}")
        try:
            frame.wait_for_function(FRAME_READY_SCRIPT, timeout=ready_ms)
        except Exception as error:
            scan["meta"].setdefault("frames_skipped", []).append(
                {"selector": selector, "url": _frame_url(frame),
                 "reason": f"no answer within {ready_ms // 1000} s: {str(error).splitlines()[0][:160]}"})
            if progress:
                progress(f"frame {number} of {len(frames)}: no answer within {ready_ms // 1000} s - left out")
            continue
        try:
            frame_scan = add_form_values(frame, scan_frame(frame), config)
        except Exception:
            continue
        for entry in frame_scan.get("elements", []):
            scan["elements"].append({**entry, "key": f"frame{number}:{entry.get('key')}",
                                     "element": {**entry.get("element", {}), "frame": path,
                                                 "frameUrl": _frame_url(frame)}})
        scan["meta"].setdefault("frames", []).append(
            {"selector": path, "url": _frame_url(frame), "elements": len(frame_scan.get("elements", [])),
             **({"depth": depth} if depth > 1 else {})})
        inner = _same_site_frames(page, exclude, allow, parent=frame)
        if depth >= max_depth:
            scan["meta"].setdefault("frames_skipped", []).extend(
                {"selector": f"{path} {FRAME_HOP} {sel}", "url": _frame_url(child),
                 "reason": f"more than {max_depth} frames deep"} for child, sel in inner)
            continue
        frames.extend((child, sel, f"{path} {FRAME_HOP} {sel}", depth + 1) for child, sel in inner)
    return scan


def state_id(scan, page=None, ignore_query_params=None, volatile=frozenset(), words=None, values=True):
    """
    Short SHA-256 identifying a page state. It describes the page's
    structure and controls, not its (often rotating) content, so the same
    page loaded twice gets the same id.

    Built from:
      - the URL: scheme + host (lowercased) + path + query params sorted
        by key, without utm_* / gclid / fbclid and config
        ignore_query_params;
      - structural tokens of the visible scan elements (_identity_tokens):
          * elements of a repeated collection - COLLECTION_MIN or more
            elements with the same role and CSS-path shape (product
            tiles, result rows, slides) - give one token per role and
            landmark region, without names or counts;
          * other links inside the main content region are content, not
            structure, and give no token;
          * every other element gives role|accessibleName, with prices
            and counts replaced by '#', plus its control state (aria
            checked / expanded / selected / pressed) when it has one, and
            a form field's validation message or invalid mark;
      - the accessible names of open dialogs (dialog / alertdialog).

    Elements whose structural_signature is in `volatile` (content seen
    to change between loads of the page, such as ads) are left out.

    words: the word lists of the call's config (crawl_words.call_words):
    the count words and currency codes prices and counts are found by;
    None: crawl_words.json's alone, never this process's (NEW-202).

    Two runs of the same config yield the same ids; rotating content,
    prices, counts and tracking query params do not change the id.

    values=False: the id of the state's shape without the values entered in
    its form fields (a ticked box, a chosen option, a filled text field):
    two states with the same such id differ only in those values (NEW-93,
    crawl_page's value-only variants).
    """

    elements = scan.get("elements", []) if isinstance(scan, dict) else []
    url = _scan_url(scan, page)
    url_sig = _url_signature(url, page, ignore_query_params)

    # ignoredInState: inside a part of the page the config says is no state
    # (ignore_selectors: a clock, a cart count) - see mark_ignored.
    visible = [flat for flat in map(_flatten, elements) if _visible(flat) and not flat.get("ignoredInState")]
    tokens = _identity_tokens(visible, volatile, words, values)
    dialog_names = sorted(
        _normalize_numbers(_name(flat), words)
        for flat in visible
        if (flat.get("role") or "").lower() in ("dialog", "alertdialog")
        and structural_signature(flat) not in volatile
    )

    sig = (
        url_sig + "\u0000"
        + "\u0001".join(tokens) + "\u0000"
        + "\u0001".join(dialog_names)
    )

    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]


# A state reached again that differs from the one recorded only by tiny
# elements coming or going - a script's helper input of a few pixels,
# a focus trap - is that state (config "near_state_match", default on).
NEAR_MATCH_PX = 10          # an element narrower or lower than this is no control a user works with
NEAR_MATCH_MAX = 3          # at most this many such elements differ


def _token_base(token):
    """A state-id token without its control state and look-alike index ("checkbox|First#1|checked=true" -> "checkbox|First")."""

    role, _, rest = token.partition("|")
    name = rest.split("|", 1)[0] if "|" in rest else rest
    return f"{role}|{re.sub(r'#[0-9]+$', '', name)}"


def near_match(expected, scan, ignore_query_params=None, volatile=frozenset(), words=None):
    """
    True when `scan` is the state `expected` (a scan) records although
    their ids differ: same URL and open dialogs, and the only difference
    is up to NEAR_MATCH_MAX tiny elements (under NEAR_MATCH_PX) there in
    one and not the other. A control in another state (ticked, open,
    selected, filled), a collection or a larger element coming or going
    is another state. words: the call's word lists, as state_id takes them.
    """

    if _url_signature(_scan_url(expected, None), None, ignore_query_params) != \
            _url_signature(_scan_url(scan, None), None, ignore_query_params):
        return False
    shown = [[flat for flat in map(_flatten, s.get("elements", [])) if _visible(flat) and not flat.get("ignoredInState")]
             for s in (expected, scan)]
    dialogs = [sorted(_normalize_numbers(_name(flat), words) for flat in elements
                      if (flat.get("role") or "").lower() in ("dialog", "alertdialog")
                      and structural_signature(flat) not in volatile) for elements in shown]
    if dialogs[0] != dialogs[1]:
        return False
    ours, theirs = (set(_identity_tokens(elements, volatile, words)) for elements in shown)
    differ = ours ^ theirs
    if not differ or len(differ) > NEAR_MATCH_MAX or any(t.startswith("collection|") for t in differ):
        return False
    if {_token_base(t) for t in ours - theirs} & {_token_base(t) for t in theirs - ours}:
        return False                 # the same control in another state
    bases = {_token_base(t) for t in differ}
    for flat in shown[0] + shown[1]:
        if _token_base(f"{(flat.get('role') or '').lower()}|{_normalize_numbers(_name(flat), words)}") in bases:
            rect = flat.get("rect") or {}
            if not rect or min(float(rect.get("width") or 0), float(rect.get("height") or 0)) >= NEAR_MATCH_PX:
                return False
    return True
