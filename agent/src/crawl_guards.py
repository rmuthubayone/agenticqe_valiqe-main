"""What the crawler may not do: stay on the allowed site, no typing off site, no downloads by click, no control
that starts an action on the system."""

import re
from urllib.parse import urljoin, urlparse
from crawl_common import _name
from crawl_words import call_words  # noqa: F401 (re-exported: the one way a call reads its config's words)
from crawl_frames import FRAME_HOP
from crawl_secrets import SECRET_REF_RE


def _allowed(url, config):
    host = (urlparse(url).hostname or "").lower()
    domains = [d.lower() for d in (config.get("allowed_domains") or [])]
    if not domains:
        domains = [(urlparse(config.get("start_url", "")).hostname or "").lower()]
    return any(host == d or host.endswith("." + d) for d in domains)


def on_site_url(url, config, page=None, what="the step's address"):
    """
    url made absolute (against the page's, else start_url); a ValueError when its host is outside the config's
    allowed_domains (SEC-86): a login page or a goto step is never opened on another site, so nothing is typed
    there.
    """

    base = page.url if page is not None and str(page.url or "").startswith("http") else config.get("start_url") or ""
    full = urljoin(base, str(url or ""))
    if not _allowed(full, config):
        raise ValueError(f"{what} is on {urlparse(full).hostname or 'no site'}, outside allowed_domains: "
                         "not opened, nothing typed")
    return full


def refuse_typing_off_site(page, action, config, everything=False):
    """
    A ValueError when `action` types a secret (everything: any value, as a login step does) while the page is on a
    host outside allowed_domains (NEW-04): a sign-in that redirected away is not given the password. The page's
    own host is checked just before each typing, not only the address the login started from.
    """

    value = str(action.get("value") or "")
    if action.get("type") != "fill" or not value or not (everything or SECRET_REF_RE.search(value)):
        return
    urls = [str(getattr(page, "url", "") or "")]
    target = action.get("target") if isinstance(action.get("target"), dict) else {}
    frame = target.get("frame") or (target.get("element") or {}).get("frame")
    if frame:                                   # NEW-27: the frame typed into is checked too, hop by hop
        here = page
        for hop in str(frame).split(FRAME_HOP):
            try:
                inner = here.locator(hop.strip()).first.element_handle(timeout=3000).content_frame()
                urls.append(str(inner.url or ""))
                here = inner
            except Exception:                   # noqa: BLE001 - a frame that cannot be read is not typed into
                raise ValueError("the frame to type into cannot be checked: nothing typed") from None
    for n, url in enumerate(urls):
        scheme = urlparse(url).scheme.lower()
        if n and scheme not in ("http", "https"):   # an about:blank / about:srcdoc / data: frame is made by the
            continue                                # page above it, which was checked already
        if hasattr(page, "url") and scheme not in ("http", "https"):         # NEW-28: data:, blob:, about: pages
            raise ValueError("the page is not an http(s) page: nothing typed")
        if scheme and not _allowed(url, config):
            raise ValueError(f"the page is on {urlparse(url).hostname or 'no site'}, outside allowed_domains: "
                             "nothing typed")


UNNAMED_SUBMIT = "unnamed submit"


def is_download(href, attributes=None, config=None):
    """
    A link to a file, not a page: it has the download attribute, or its
    URL path ends in a file kind crawl_words.json "download_extensions"
    lists (.pdf, .csv, .zip ...; a config's "words" adds its own).
    """

    if "download" in (attributes or {}):
        return True
    path = urlparse(str(href or "")).path.lower()
    leaf = path.rsplit("/", 1)[-1]
    if "." not in leaf:
        return False
    words = call_words(config)
    return leaf.rsplit(".", 1)[-1] in {str(e).lower().lstrip(".") for e in words["download_extensions"]}


def _acting_control(flat):
    """A control that acts when clicked, not one that sets a form's field: a button (aria-pressed too), a
    switch, a menu item, a submit / button input, a check box outside a form (a toggle)."""

    attributes = flat.get("attributes") or {}
    tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
    role = str(flat.get("role") or attributes.get("role") or "").lower()
    kind = str(attributes.get("type") or flat.get("type") or "").lower()
    if role in ("button", "switch", "menuitem", "menuitemcheckbox") or (tag == "button" and role in ("", "button")):
        return True
    if tag == "input" and kind in ("submit", "button", "image", "reset"):
        return True
    return (role == "checkbox" or (tag == "input" and kind == "checkbox")) and not flat.get("form")


def _said(words, text):
    """Where the text says each of `words` as whole words (an s / es / d / ed / ing ending too): [(word, start, end)]
    in the order of `words`."""

    found = []
    for word in words:
        phrase = r"\s+".join(re.escape(part) for part in str(word).lower().split())
        if phrase:
            found += [(str(word), m.start(), m.end())
                      for m in re.finditer(rf"(?<![\w-]){phrase}(?:s|es|d|ed|ing)?(?![\w-])", text)]
    return found


def system_action(flat, config=None):
    """
    The crawl_words.json "system_actions" word an acting control on a page names (NEW-132: "Inject this
    failure", a "Simulate an outage" switch), or None: such a control starts an action on the system and is
    never clicked while exploring. NEW-170: a "display_toggles" phrase clears a system word only where it says
    that word itself ("Reset the view": "reset" is part of the display phrase "reset the view"); a display word
    beside another acting word clears nothing ("Show and run failure", "Trigger view" stay denied). The words are
    the call's config's (call_words): a config's "words" adds its own to either list.
    """

    if not _acting_control(flat):
        return None
    attributes = flat.get("attributes") or {}
    text = " ".join(str(part) for part in (
        _name(flat), flat.get("text"), flat.get("label"), attributes.get("aria-label"), attributes.get("title"),
        attributes.get("value")) if part).lower()
    if not text.strip():
        return None
    words = call_words(config)
    shown = [(start, end) for _, start, end in _said(words.get("display_toggles") or (), text)]
    for word, start, end in _said(words.get("system_actions") or (), text):
        if not any(a <= start and end <= b for a, b in shown):
            return word
    return None
