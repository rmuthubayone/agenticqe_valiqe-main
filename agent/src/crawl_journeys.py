"""Journeys: deep pages reached step by step."""

import copy
import re
import time
from crawl_common import _flatten
from crawl_perform import element_selector
from crawl_identity import identity_config


# ============================================================
# Journeys: deep pages reached the way a user reaches them
# ============================================================
#
# "journeys": [{"name": "checkout_guest", "url": "...", "identity": "registered" (optional),
#               "reset": [actions run before each open: empty the bag],
#               "pre_actions": [what it needs first: a ship-to country] (optional;
#                               default: the config's "journey_pre_actions"),
#               "steps": [action, {"expect": {"text" | "url" | "selector": ...}},
#                         {"crawl": "bag"}, ..., {"crawl": "payment", "stop": true}]}]
# Each {"crawl": name} checkpoint becomes a page "<journey>_<name>" whose
# reach steps are the journey's steps before it, so it is opened, restored
# and crawled like any page. A step or expect that fails fails the
# checkpoint ("journey ... broke at step n") - unless the page is already
# where a later URL expectation of the journey says (the application
# skipped steps it does not need: a saved address, no shipping step); the
# journey goes on from there - or the step is
# "optional": true (tried for OPTIONAL_STEP_TIMEOUT_MS, then left; a step
# after it that needed it fails then); later checkpoints replay the
# same step and fail the same way, never crawling a wrong state. On a
# "stop" checkpoint nothing that moves on is done (buttons, submits,
# Enter in a field); links are recorded, not followed.
# A value a journey types can be replaced by the config's "journey_values"
# ({recorded value: new value}, ${run} / ${unique} in the new one): a
# sign-up recorded with an email that has an account by now.

OPTIONAL_STEP_TIMEOUT_MS = 5000   # a journey step marked "optional": how long it is tried


def _target_words(action):
    target = action.get("target") or {}
    return " ".join(str(target.get(key) or "") for key in ("text", "name", "css", "label")).lower()


def check_journeys(config):
    """Problems in the config's journeys (a step naming a deny_actions phrase, no checkpoint ...)."""

    problems, names = [], set()
    deny = [str(phrase).lower() for phrase in config.get("deny_actions") or []]
    for journey in config.get("journeys") or []:
        name = journey.get("name")
        if not name:
            problems.append("a journey has no name")
            continue
        if name in names:
            problems.append(f"journey {name!r} is named twice")
        names.add(name)
        if journey.get("identity"):
            try:
                identity_config(config, journey["identity"])
            except ValueError as error:
                problems.append(f"journey {name!r}: {error}")
        steps = journey.get("steps") or []
        if not any("crawl" in step for step in steps):
            problems.append(f"journey {name!r} has no {{\"crawl\": ...}} checkpoint")
        for n, step in enumerate(steps, start=1):
            words = _target_words(step)
            hit = next((phrase for phrase in deny if phrase and phrase in words), None)
            if hit and not step.get("allow_denied"):
                problems.append(f"journey {name!r} step {n} acts on {words.strip()!r}, a deny_actions phrase "
                                f"({hit!r}); set \"allow_denied\": true on the step if it is meant")
    return problems


def journey_value(value, values):
    """
    A journey step's value as the config's "journey_values" replace it
    ({recorded value: the value to type}): a sign-up recorded with an
    email that now has an account types a new one. The new value may
    name ${run} (the crawl run's start time) or ${unique} (new each time
    the journey's steps run: a page opened or restored again signs up
    again), filled in when the step runs (PageCrawl._run).
    """

    if isinstance(value, str) and value in (values or {}):
        return str(values[value])
    return value


def with_journeys(config):
    """The config with each journey checkpoint added to its pages (once); the
    application's recordings are journeys too (recording_reader.py)."""

    if not config.get("_journeys_added"):
        from recording_reader import with_recordings
        config = with_recordings(config, selector_of=element_selector)
    if config.get("_journeys_added") or not config.get("journeys"):
        return config
    # One start time for the whole run (its workers get it with the config).
    config = {**config, "_run_stamp": config.get("_run_stamp") or time.strftime("%Y%m%d%H%M%S")}
    values = config.get("journey_values") or {}
    problems = check_journeys(config)
    if problems:
        raise ValueError("crawl config journeys: " + "; ".join(problems))
    pages = list(config.get("pages") or [])
    for journey in config["journeys"]:
        steps = []
        for n, step in enumerate(journey.get("steps") or [], start=1):
            if "crawl" in step:
                page = {"name": f"{journey['name']}_{step['crawl']}", "reach": copy.deepcopy(steps),
                        "journey": {"name": journey["name"], "checkpoint": step["crawl"], "steps": len(steps)},
                        "reset": journey.get("reset") or [], "stop": bool(step.get("stop"))}
                if journey.get("source"):
                    # A recording's (recording_reader): its steps run once per crawl of the page (PageCrawl
                    # reached), and only a journey the config chooses is crawled unless named (SEC-87).
                    page["journey"]["recorded"] = True
                    if not journey.get("chosen"):
                        page["chosen"] = False
                for key in ("url", "identity"):
                    if journey.get(key):
                        page[key] = journey[key]
                # What the journey needs before its steps (the ship-to country
                # its recording was made in): its own, else the config's
                # journey_pre_actions - the rest of the site is crawled without.
                pre_actions = journey.get("pre_actions", config.get("journey_pre_actions"))
                if pre_actions:
                    page["pre_actions"] = copy.deepcopy(pre_actions)
                if step.get("limits"):
                    page["limits"] = step["limits"]
                pages.append(page)
            else:
                step = {**step, "value": journey_value(step["value"], values)} if "value" in step else step
                steps.append({**step, "_journey": journey["name"], "_step": n})
    return {**config, "pages": pages, "_journeys_added": True}


def skipped_ahead(url, actions, index):
    """
    The position after a later URL expectation of the same journey that
    `url` already meets, or None: the application skipped steps it does
    not need (a checkout with a saved address goes from sign-in straight
    to payment). Only a URL is evidence of where the application is.
    """

    for position in range(index, len(actions)):
        expect = actions[position].get("expect") or {}
        if "url" in expect and re.search(expect["url"], url or ""):
            return position + 1
    return None


def expect_shown(page, expect, timeout_ms):
    """Waits for a journey's expected text / URL / element; returns what was missing, or None."""

    try:
        if "text" in expect:
            page.get_by_text(expect["text"], exact=bool(expect.get("exact"))).first.wait_for(
                state="visible", timeout=timeout_ms)
        if "selector" in expect:
            page.locator(expect["selector"]).first.wait_for(state="visible", timeout=timeout_ms)
        if "url" in expect:
            deadline = time.monotonic() + timeout_ms / 1000
            while not re.search(expect["url"], page.url):
                if time.monotonic() >= deadline:
                    return f"URL matching {expect['url']!r} (on {page.url})"
                page.wait_for_timeout(250)
    except Exception:
        return repr(expect.get("text") or expect.get("selector"))
    return None


_MOVES_ON_TYPES = {"submit", "image", "button"}


def stop_page_actions(candidates):
    """A stop checkpoint's candidates: what moves on is not done; a search is typed without Enter."""

    kept = []
    for action, decision in candidates:
        if decision == "act" and action.get("type") == "fill" and action.get("submit"):
            action = {**action, "submit": False}
        elif decision == "act" and moves_on(action):
            decision = "skip:journey stop"
        kept.append((action, decision))
    return kept


def moves_on(action):
    """Whether an action could take the page past a journey's stop (a button, a submit, Enter)."""

    element = _flatten((action.get("target") or {}).get("element") or {})
    role = (element.get("role") or "").lower()
    tag = (element.get("tag") or "").lower()
    kind = str((element.get("attributes") or {}).get("type") or "").lower()
    if action.get("type") == "fill" and action.get("submit"):
        return True
    if action.get("type") == "press":
        return True
    return action.get("type") == "click" and (
        role == "button" or tag == "button" or (tag == "input" and kind in _MOVES_ON_TYPES))
