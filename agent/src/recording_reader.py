"""
Recording reader: a recorder capture (<name>.recording.json, the
recorder's own format) read as a crawler journey, so the crawler reaches
the deep pages a person went through (a bag, a checkout) and crawls them
like any page. No model: the recording already says what was done.

Recordings live in agent/input/Recording (config "recordings": another
folder, relative to the config; false: none). A recording belongs to a
crawl config when its first page is on one of the config's domains
(allowed_domains, else start_url's).

A crawl of the whole configuration (every page, site mode) crawls only the
recorded journeys the config chooses (SEC-87): "recorded_journeys", a list
of journey names or recording file names (true: all of them). The others
are still journeys a person can name (crawler --page <journey>: the
Recorder's Crawl journey and Try), never crawled because a tester recorded
something on the application's domains.

From the recording's events, in order:
    kept        the actions (click, fill, press, select, check) and page
                opens on the tab the recording started in, on the app's
                domains; observations, assertions and other tabs are not
                replayed, nor a click that picked the element an assertion
                right after it checks (the recorder's assert mode)
    optional    a click on an element that is no control (a text, a
                container: "optional": true) - the journey goes on when it
                is not found; a step after it that needed it fails then
    target      the recorded element's best selector (crawler
                element_selector: a unique, non-positional one first), with
                its other unique selectors as "fallbacks" (used when it
                finds nothing: a button whose name changed). When the only
                unique one is a position (a CSS path, an XPath) the step is
                named instead - the recorded role selector, else a class
                selector with the element's text (the first match is acted
                on) - and the position is its first fallback; with no name
                to use the step keeps the position, "fragile": true
    value       a fill's recorded value; a secret (masked by the recorder,
                a password field, a card field) is never read from the
                recording: ${env:<APP>_<FIELD>} names it, set the
                environment variable to replay past it
    checkpoint  {"crawl": ...} on arriving at a new page (path and #part
                of the URL, with an expected URL; the journey's
                "checkpoint_pages" names each one's page), where the recorder saw
                new content on the page after an action that moves on (a
                bag opened by Add to Bag), before a step that
                needs a secret (the journey still gives the pages before
                it when the variable is not set), and at the end, as a
                "stop" checkpoint: the last action is not done when it
                moves on (a submit, a link, Enter) - nothing is submitted
                for good - nor are actions after the last one that moves
                on (a fill there shows nothing the stop page does not)
    ends early  at an action naming a deny_actions phrase ("place order")
                or a never_repeat_actions one ("pay", "submit": a crawl
                would do it again on every open), or one the crawler cannot replay (inside an iframe the
                recording cannot tell from another: it gives the frame's
                address only); the last checkpoint becomes a "stop" one
                and the reason is in the journey's "notes"
    other tabs  events of other tabs and sites (the person looking
                something up meanwhile) are never read into a journey

Usage:
    python agent\\src\\recording_reader.py --config agent\\crawl_configs\\<app>.json [--recordings DIR]
        prints each recording's journey (steps, checkpoints, notes);
        secrets show as their ${env:...} names
    python agent\\src\\crawler.py --config agent\\crawl_configs\\<app>.json --page <journey> --out <crawl>
        crawls a journey's checkpoints into a crawl output
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import page_identity
from dated_values import undated_element
from page_names import is_record_id, ordinal_words
from record_ids import segments_seen
from workspace import input_dir


# ============================================================
# Settings
# ============================================================

RECORDING_GLOB = "*.recording.json"

ACTION_TYPES = {"click", "fill", "press", "select", "check", "uncheck", "goto"}
# Autocomplete values of fields whose value is a secret (a card, a password).
SECRET_AUTOCOMPLETE = re.compile(r"(password|^cc-(number|csc|cvc))", re.IGNORECASE)
MOVES_ON_TYPES = {"submit", "image", "button"}
TEXT_SELECTOR = re.compile(r"^(internal:text=|text=)")
CONTROL_TAGS = {"a", "button", "input", "select", "textarea", "label", "option", "summary"}
CONTROL_ROLES = {"link", "button", "checkbox", "radio", "tab", "menuitem", "option", "combobox", "textbox",
                 "switch", "slider", "spinbutton", "searchbox", "listbox", "treeitem"}
MAX_NAME_WORDS = 8
MAX_FALLBACKS = 6            # other recorded selectors of a step's element          # a control's name; longer text is a description
POSITIONAL_KINDS = {"css-path", "xpath"}     # a selector that is the element's place on the page

_CACHE = {}   # recording file -> (mtime, size, recording)


# ============================================================
# Reading
# ============================================================

def read_recording(path):
    """The recording's JSON (cached while the file is unchanged)."""

    path = Path(path)
    stat = path.stat()
    cached = _CACHE.get(str(path))
    if cached and cached[:2] == (stat.st_mtime, stat.st_size):
        return cached[2]
    recording = json.loads(path.read_text(encoding="utf-8"))
    _CACHE[str(path)] = (stat.st_mtime, stat.st_size, recording)
    return recording


def is_recording(data):
    return isinstance(data, dict) and isinstance(data.get("events"), list) and isinstance(data.get("meta"), dict)


def recordings_folder(config):
    """The config's recordings folder, or None (config "recordings": false)."""

    setting = config.get("recordings", True)
    if setting is False:
        return None
    if setting is True or not setting:
        return input_dir("Recording", __file__)
    folder = Path(setting)
    if not folder.is_absolute():
        folder = Path(config.get("_config_dir") or ".") / folder
    return folder


def app_hosts(config):
    hosts = {str(d).lower() for d in config.get("allowed_domains") or []}
    if not hosts and config.get("start_url"):
        hosts.add(urlparse(config["start_url"]).netloc.lower())
    return hosts


def _on_hosts(url, hosts):
    host = urlparse(url or "").netloc.lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def recordings_for(config, folder=None):
    """[(file, recording)] of the folder's recordings that start on the config's domains, by file name."""

    folder = Path(folder) if folder else recordings_folder(config)
    if folder is None or not folder.is_dir():
        return []
    hosts = app_hosts(config)
    found = []
    for file in sorted(folder.glob(RECORDING_GLOB)):
        try:
            recording = read_recording(file)
        except (OSError, ValueError):
            continue
        if not is_recording(recording):
            continue
        start = _start_event(recording)
        if start and _on_hosts(start.get("url"), hosts):
            found.append((file, recording))
    return found


def _start_event(recording):
    events = sorted(recording.get("events") or [], key=lambda e: e.get("seq") or 0)
    return next((e for e in events if e.get("type") == "goto"), events[0] if events else None)


# ============================================================
# Events -> journey steps
# ============================================================

def _slug(text, fallback="page"):
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    return slug[:50] or fallback


def page_key(url):
    """What makes a recorded URL another page: its path and its #part (a checkout's stage) - the
    RECORDED_PAGE rules of page_identity.py, where every definition of 'the same page' lives (ARC-18)."""

    parts = page_identity.page_parts(url or "", page_identity.RECORDED_PAGE)
    return parts.path, parts.fragment


def page_name(key, evidence=None):
    path, fragment = key
    last = [part for part in path.split("/") if part and not is_record_id(part, evidence)]    # a record's ID names no page
    name = _slug(re.sub(r"\.\w+$", "", last[-1]) if last else "home", "home")
    return name + ("_" + _slug(fragment) if fragment else "")


def expected_url(key):
    path, fragment = key
    return re.escape(path) + (".*#" + re.escape(fragment) if fragment else "")


def _element(event):
    element = event.get("element") or {}
    return element.get("element") if isinstance(element.get("element"), dict) else element


def is_secret(event):
    """A value the recording must not give: masked by the recorder, a password field, a card number / code."""

    element = _element(event)
    attributes = element.get("attributes") or {}
    kind = str(attributes.get("type") or element.get("type") or "").lower()
    autocomplete = str(attributes.get("autocomplete") or "")
    return bool(event.get("masked")) or kind == "password" or bool(SECRET_AUTOCOMPLETE.search(autocomplete))


def secret_name(app, event):
    """The environment variable a secret field's value is read from: <APP>_<FIELD>."""

    element = _element(event)
    attributes = element.get("attributes") or {}
    field = (element.get("name") or attributes.get("name") or attributes.get("autocomplete")
             or element.get("id") or "secret")
    return re.sub(r"[^A-Z0-9]+", "_", f"{app}_{field}".upper()).strip("_")


def moves_on(event):
    """Whether a recorded action can take the page past where it is: a button or submit, a link, Enter."""

    element = _element(event)
    role = str(element.get("role") or "").lower()
    tag = str(element.get("tag") or "").lower()
    kind = str((element.get("attributes") or {}).get("type") or element.get("type") or "").lower()
    if event.get("type") == "press":
        return str(event.get("key") or "").lower() == "enter"
    if event.get("type") != "click":
        return False
    return role in ("button", "link") or tag in ("button", "a") or (tag == "input" and kind in MOVES_ON_TYPES)


def is_control(event):
    """A recorded element a person operates: a link, a button, a field, a label of one, an element with a role."""

    element = _element(event)
    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    return tag in CONTROL_TAGS or role in CONTROL_ROLES


def assertion_pick(event, following):
    """A click that picked the element an assertion right after it checks (the recorder's assert mode)."""

    if event.get("type") != "click" or not following or following.get("type") != "assert":
        return False
    mine, theirs = _element(event), _element(following)
    return bool(mine.get("cssPath")) and mine.get("cssPath") == theirs.get("cssPath")


def denied_phrase(event, deny, selector=None):
    """
    The deny_actions phrase the recorded action is on: in the control's
    name (or its text, when it is a name: at most MAX_NAME_WORDS words),
    value, link, title or the selector replayed. A long text clicked (a
    checkbox label saying "unsubscribe at any time") is not a command.
    """

    element = _element(event)
    attributes = element.get("attributes") or {}
    names = [str(element.get(k) or "") for k in ("accessibleName", "text", "label")]
    words = [n for n in names if n and len(n.split()) <= MAX_NAME_WORDS]
    words += [str(attributes.get(k) or "") for k in ("value", "href", "title", "aria-label")]
    words.append(str(selector or ""))
    haystack = " ".join(words).lower()
    return next((phrase for phrase in deny if phrase and phrase in haystack), None)


def frame_selector(event, frame_fields):
    """The iframe of an event inside one: by its address, when only one recorded field was in a frame of it."""

    url = (event.get("frame") or {}).get("url") or ""
    if not url or len(frame_fields.get(url, ())) > 1:
        return None
    return f'iframe[src={json.dumps(url)}]'


def _frame_fields(events):
    fields = {}
    for event in events:
        if not (event.get("frame") or {}).get("top", True):
            element = _element(event)
            fields.setdefault(event["frame"].get("url") or "", set()).add(
                element.get("id") or element.get("cssPath") or json.dumps(element.get("selectors"), sort_keys=True))
    return fields


def without_dated_text(element):
    """
    The element with its text selectors that carry numbers (a delivery
    date, a price: "Arrives: Mon, 10/19") left out when another unique
    selector is there: what they match changes from day to day. A test id
    or data value holding a date is matched by its stable part instead,
    the first row taken (dated_values: one rewrite for every reader).
    """

    element = undated_element(element)
    selectors = [s for s in element.get("selectors") or [] if isinstance(s, dict)]
    dated = [s for s in selectors if TEXT_SELECTOR.match(str(s.get("selector") or "")) and re.search(r"\d", s["selector"])]
    kept = [s for s in selectors if s not in dated]
    if not dated or not any(s.get("unique") is True for s in kept):
        return element
    return {**element, "selectors": kept}


def recorded_fallbacks(element, chosen):
    """
    The recorded element's other unique selectors, in the recorder's
    order (at most MAX_FALLBACKS): the crawler uses the first finding
    exactly one element when the chosen selector finds none - a button
    whose name changed since the recording ("Sign In" for "Sign In Create
    Account": its role, label and text selectors all fail together).
    """

    seen, fallbacks = {chosen}, []
    for entry in element.get("selectors") or []:
        selector = entry.get("selector") if isinstance(entry, dict) else None
        if selector and entry.get("unique") is True and selector not in seen:
            seen.add(selector)
            fallbacks.append(selector)
    return fallbacks[:MAX_FALLBACKS]


def is_positional(element, selector):
    """Whether the chosen selector is the element's place on the page (its CSS path, an XPath)."""

    if not selector:
        return False
    if selector == element.get("cssPath") or str(selector).startswith(("xpath=", "/")):
        return True
    return any(isinstance(s, dict) and s.get("selector") == selector and s.get("kind") in POSITIONAL_KINDS
               for s in element.get("selectors") or [])


def named_selector(element):
    """
    A selector naming the element when its only unique ones are positions:
    the recorded role selector (several elements may share it: the first
    is acted on), else a recorded class / attribute selector narrowed to the
    element's text. None when the element has no short text without digits
    (a price, an address: what it shows changes) and no role selector.
    """

    selectors = [s for s in element.get("selectors") or [] if isinstance(s, dict) and s.get("selector")]
    role = next((s["selector"] for s in selectors if s.get("kind") == "role"), None)
    if role:
        return role
    text = " ".join(str(element.get("text") or element.get("accessibleName") or "").split())
    if not text or re.search(r"\d", text) or len(text.split()) > MAX_NAME_WORDS:
        return None
    base = next((s["selector"] for s in selectors if s.get("kind") not in POSITIONAL_KINDS | {"text", "anchored",
                                                                                            "anchored-low"}
                 and not TEXT_SELECTOR.match(str(s["selector"]))), None)
    return f"{base} >> internal:has-text={json.dumps(text)}i" if base else None


def journey_step(event, app, selector_of, frame_fields):
    """(the crawler action for a recorded event, None) or (None, why it cannot be replayed)."""

    kind = event.get("type")
    if kind == "goto":
        return {"type": "goto", "url": event.get("url")}, None
    element = _element(event)
    selector = selector_of(without_dated_text(element)) if element else None
    if element and not selector:
        return None, f"step {event.get('seq')}: the recorded element has no selector"
    target = {"css": selector} if selector else None
    fallbacks = recorded_fallbacks(without_dated_text(element), selector) if selector else []
    if selector and is_positional(element, selector):
        named = named_selector(without_dated_text(element))
        if named:
            # The place on the page is kept as the first fallback (the name finds nothing: the text changed).
            target["css"] = named
            fallbacks = [selector] + [f for f in fallbacks if f != named]
        else:
            target["fragile"] = True
    if fallbacks:
        target["fallbacks"] = fallbacks[:MAX_FALLBACKS]
    if target and not (event.get("frame") or {}).get("top", True):
        frame = frame_selector(event, frame_fields)
        if not frame:
            return None, (f"step {event.get('seq')} is inside an iframe ({urlparse(event['frame'].get('url')).netloc}) "
                          "the recording cannot tell from another one of the same address")
        target["frame"] = frame
    if kind in ("click", "check", "uncheck"):
        step = {"type": kind, "target": target}
        if not is_control(event):
            step["optional"] = True
        return step, None
    if kind in ("fill", "select"):
        value = "${env:" + secret_name(app, event) + "}" if is_secret(event) else event.get("value")
        return {"type": kind, "target": target, "value": "" if value is None else str(value)}, None
    if kind == "press":
        step = {"type": "press", "key": event.get("key")}
        if target:
            step["target"] = target
        return step, None
    return None, f"step {event.get('seq')}: action {kind!r} is not replayed"


def recording_journey(recording, config, name, selector_of=None):
    """
    The journey of a recording: {"name", "url", "steps", "notes",
    "recording"}, or None when nothing in it reaches another page. See
    the module documentation for the rules.
    """

    if selector_of is None:
        from crawler import element_selector as selector_of   # the crawler's own target rule
    app = config.get("app") or "app"
    hosts = app_hosts(config)
    deny = [str(p).lower() for p in config.get("deny_actions") or []]
    # Money moved, an approval, an order: never done again by every open of a checkpoint (SEC-87).
    never_repeat = [str(p).lower() for p in config.get("never_repeat_actions") or []]
    events = sorted(recording.get("events") or [], key=lambda e: e.get("seq") or 0)
    start = _start_event(recording)
    if start is None:
        return None
    tab = start.get("tabId")
    on_tab = [e for e in events if e.get("tabId") == tab and _on_hosts(e.get("url"), hosts) and e is not start]
    picks = {id(e) for e, after in zip(on_tab, on_tab[1:] + [None]) if assertion_pick(e, after)}
    events = [e for e in on_tab if e.get("type") in ACTION_TYPES | {"observe"} and id(e) not in picks]
    frame_fields = _frame_fields(events)

    steps, notes, names, secrets = [], [], {}, []
    pages = {}            # checkpoint -> its page (path and #part)
    since = []            # (step, event) after the last checkpoint
    here = page_key(start.get("url"))
    seen = segments_seen(e.get("url") for e in on_tab)      # what the recording shows of an ID's shape

    def checkpoint(stop=False):
        base = page_name(here, seen)
        names[base] = names.get(base, 0) + 1
        # A page visited again is told apart by a word ('hat_second_visit'), never a counter (RUL-26).
        label = base if names[base] == 1 else f"{base}_{_slug(ordinal_words(names[base]))}_visit"
        steps.append({"crawl": label, **({"stop": True} if stop else {})})
        pages[label] = here[0] + ("#" + here[1] if here[1] else "")
        since.clear()

    def drop(step):
        steps[:] = [s for s in steps if s is not step]

    def finish(end=False):
        # Steps after the last checkpoint that do not move on change nothing
        # a stop checkpoint would not see; at the end of the recording its
        # last action, when it moves on (a submit), is not done either.
        while since and not moves_on(since[-1][1]):
            drop(since.pop()[0])
        if end and since:
            step, last = since.pop()
            drop(step)
            notes.append(f"the last action (step {last.get('seq')}) moves on: not done, "
                         "the journey stops before it")
            while since and not moves_on(since[-1][1]):
                drop(since.pop()[0])
        if since:
            checkpoint(stop=True)
        elif steps and "crawl" in steps[-1]:
            steps[-1]["stop"] = True

    for event in events:
        key = page_key(event.get("url"))
        if event.get("type") == "observe":
            # New content the recorder saw on this page after an action (a bag
            # opened by Add to Bag): a checkpoint there. Its page is not taken
            # for an arrival: observations are noted out of order.
            if key == here and any(moves_on(e) for _, e in since):
                checkpoint()
            continue
        if key != here:
            here = key
            if since:
                steps.append({"expect": {"url": expected_url(key)}})
                checkpoint()
        step, why = journey_step(event, app, selector_of, frame_fields)
        hit = denied_phrase(event, deny, ((step or {}).get("target") or {}).get("css"))
        if hit:
            notes.append(f"ends before step {event.get('seq')}: it acts on a deny_actions phrase ({hit!r})")
            finish()
            break
        hit = denied_phrase(event, never_repeat, ((step or {}).get("target") or {}).get("css"))
        if hit:
            notes.append(f"ends before step {event.get('seq')}: it acts on a never_repeat_actions phrase ({hit!r}): "
                         "a crawl would do it again on every open")
            finish()
            break
        if step is None:
            notes.append(f"ends before {why}")
            finish()
            break
        if event.get("type") in ("fill", "select") and is_secret(event):
            if any(not is_secret(e) for _, e in since):
                checkpoint()
            secrets.append((step, f"step {event.get('seq')} needs environment variable {secret_name(app, event)} "
                                  "(a secret: never read from the recording)"))
        steps.append(step)
        since.append((step, event))
    else:
        finish(end=True)

    if not any("crawl" in s for s in steps):
        return None
    # Only the secrets of steps the journey still does.
    notes = [note for step, note in secrets if any(s is step for s in steps)] + notes
    meta = recording.get("meta") or {}
    start_key = page_key(start.get("url"))
    return {"name": name, "url": start.get("url"), "steps": steps, "notes": notes,
            "recording": meta.get("description") or meta.get("scenario"),
            "checkpoint_pages": {k: v for k, v in pages.items() if any(s.get("crawl") == k for s in steps)},
            "start_page": start_key[0] + ("#" + start_key[1] if start_key[1] else "")}


def recorded_journeys(config, folder=None, selector_of=None):
    """[journey] of the config's recordings (names from the recording's description, unique)."""

    taken = {j.get("name") for j in config.get("journeys") or []}
    journeys = []
    for file, recording in recordings_for(config, folder):
        meta = recording.get("meta") or {}
        name = _slug(meta.get("description") or file.name.split(".")[0], "recording")
        if name in taken:
            name = _slug(file.name.split(".")[0], "recording")
        taken.add(name)
        journey = recording_journey(recording, config, name, selector_of)
        if journey:
            journey["source"] = file.name
            journeys.append(journey)
    return journeys


def chosen(config, journey):
    """Whether the config chooses the recorded journey for its crawls (config "recorded_journeys": a list of
    journey names or recording file names, true: all; none by default, SEC-87)."""

    setting = config.get("recorded_journeys")
    if setting is True:
        return True
    if not isinstance(setting, list):
        return False
    names = {str(n).lower() for n in setting}
    source = str(journey.get("source") or "").lower()
    return str(journey.get("name") or "").lower() in names or bool(source) and (
        source in names or source.split(".")[0] in names)


def with_recordings(config, selector_of=None):
    """The config with its recordings' journeys added (once), each with "chosen": whether a crawl of the whole
    configuration crawls it (chosen()); one not chosen is crawled only when named."""

    if config.get("_recordings_added"):
        return config
    journeys = recorded_journeys(config, selector_of=selector_of)
    if not journeys:
        return config
    journeys = [{**j, "chosen": chosen(config, j)} for j in journeys]
    return {**config, "journeys": list(config.get("journeys") or []) + journeys, "_recordings_added": True}


# ============================================================
# CLI
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Recordings read as crawler journeys.")
    parser.add_argument("--config", required=True, help="crawl config JSON")
    parser.add_argument("--recordings", help=f"recordings folder (default: config 'recordings', else the workspace's input/Recording)")
    args = parser.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    config["_config_dir"] = str(Path(args.config).resolve().parent)
    journeys = recorded_journeys(config, args.recordings)
    if not journeys:
        print("no recording starts on this application's domains")
        return 1
    for journey in journeys:
        print(f"journey {journey['name']}  ({journey['source']}: {journey['recording']})  from {journey['url']}")
        for n, step in enumerate(journey["steps"], start=1):
            if "crawl" in step:
                print(f"  {n:3}  == checkpoint {step['crawl']}{' (stop)' if step.get('stop') else ''}")
            elif "expect" in step:
                print(f"  {n:3}     expect {step['expect']}")
            else:
                target = (step.get("target") or {}).get("css") or ""
                frame = (step.get("target") or {}).get("frame")
                value = f" = {step['value']!r}" if "value" in step else ""
                key = f" {step['key']}" if step.get("key") else ""
                print(f"  {n:3}  {step['type']}{key} {target}{' in ' + frame if frame else ''}{value}")
        for note in journey["notes"]:
            print(f"  note: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
