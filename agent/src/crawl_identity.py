"""Signed-in crawls: sessions, sign-in and the identities of a config."""

import json
import re
import time
from pathlib import Path
from crawl_common import _slug, log, note_ignored
from crawl_guards import on_site_url, refuse_typing_off_site
from crawl_secrets import (resolve_secrets, secrets_available, sessions_dir, sign_in_wait_minutes, SIGNED_IN_WAIT_MS,
                           use_credentials, write_session)
from crawl_perform import _option, NAVIGATION_READY, perform, SETTLE_DEFAULTS
from crawl_watch import ActivityWatch, settle
from crawl_popups import dismiss_popups
from crawl_pacing import browser_user_agent


# Playwright's storage_state keeps cookies and localStorage only. A site that
# keeps its sign-in token in sessionStorage (per tab) would be signed out in
# every new browser context, so a saved session carries each origin's
# sessionStorage too (origins[].sessionStorage, the localStorage shape) and a
# new context puts it back before the page's own scripts run (once per tab:
# a sign-out the page does itself stays signed out).

SESSION_RESTORED_KEY = "__crawler_session_restored"


def browser_storage(context):
    """context.storage_state() plus the sessionStorage of each open page's origin."""

    storage = context.storage_state()
    origins = {entry.get("origin"): entry for entry in storage.get("origins") or []}
    for page in context.pages:
        try:
            origin, items = page.evaluate("() => [location.origin, Object.entries(sessionStorage)]")
        except Exception as error:
            note_ignored("reading a page's session storage (left out of the saved session)", error)
            continue
        items = [{"name": k, "value": v} for k, v in items or [] if k != SESSION_RESTORED_KEY]
        if not items or not origin or origin == "null":
            continue
        entry = origins.get(origin)
        if entry is None:
            entry = origins[origin] = {"origin": origin, "localStorage": []}
            storage.setdefault("origins", []).append(entry)
        entry["sessionStorage"] = items
    return storage


def split_session_storage(storage):
    """(storage Playwright accepts, init script restoring its sessionStorage or None)."""

    if not isinstance(storage, dict):
        return storage, None
    saved = {entry.get("origin"): {i["name"]: i["value"] for i in entry["sessionStorage"]}
             for entry in storage.get("origins") or [] if entry.get("sessionStorage")}
    if not saved:
        return storage, None
    plain = {**storage, "origins": [{k: v for k, v in entry.items() if k != "sessionStorage"}
                                    for entry in storage.get("origins") or []]}
    script = ("(() => { const saved = %s; const items = saved[location.origin];"
              " if (!items) return; try { if (sessionStorage.getItem(%s)) return;"
              " for (const [k, v] of Object.entries(items)) sessionStorage.setItem(k, v);"
              " sessionStorage.setItem(%s, '1'); } catch (e) {} })();"
              % (json.dumps(saved), json.dumps(SESSION_RESTORED_KEY), json.dumps(SESSION_RESTORED_KEY)))
    return plain, script


def identity_config(config, name):
    identities = config.get("identities") or {}
    if name not in identities:
        raise ValueError(f"no identity {name!r} in the config's identities ({', '.join(identities) or 'none'})")
    return identities[name]


def session_file(config, name):
    """<app>_<identity>.json; a config for another environment of the app (its "_environment": internal, set by
    the QE platform per environment, not a setting a person writes) has its own: <app>_<identity>.<environment>.json,
    so it never starts from another one's session."""

    env = config.get("_environment")
    suffix = f".{_slug(env)}" if env else ""
    return Path(config.get("sessions_dir") or sessions_dir()) / f"{_slug(config.get('app'), 'app')}_{_slug(name)}{suffix}.json"


def signed_in(page, check, timeout_ms=SIGNED_IN_WAIT_MS):
    """Whether the page shows the identity's signed-in check (waiting up to timeout_ms)."""

    if not check:
        return True
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            if "text" in check and page.get_by_text(check["text"], exact=bool(check.get("exact"))).first.is_visible():
                return True
            if "selector" in check and page.locator(check["selector"]).first.is_visible():
                return True
            if "url" in check and re.search(check["url"], page.url):
                return True
            if "cookie" in check and any(c.get("name") == check["cookie"] for c in page.context.cookies()):
                return True
        except Exception as error:
            note_ignored("checking the signed-in check (read as not signed in)", error)
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(250)


def _submits(action):
    """The step that submits: a click or a key press, or a fill that presses Enter."""

    return action.get("type") in ("click", "press") or bool(action.get("submit"))


def _say_blocked(watch):
    for call in watch.write_requests:
        if call.get("blocked"):
            log(f"sign-in: blocked a {call['method']} call to {call['url']} - a sign-in sends only the calls of its own "
                "submit steps and the browser's own form posts")


def run_login(page, config, identity, options=None):
    """The identity's login steps from its login URL (the caller checks signed_in after)."""

    login_url = on_site_url(identity.get("login_url") or config["start_url"], config, what="the login page")
    with ActivityWatch(page, block_writes=True, allow_write=lambda request: request.is_navigation_request()) as watch:
        page.goto(login_url, wait_until=NAVIGATION_READY,
                  timeout=_option(options, "action_timeout_ms") * 2)
        settle(page, watch, options)
    _say_blocked(watch)
    dismiss_popups(page, config, timeout_ms=_option(options, "pre_action_wait_ms"))
    for action in identity.get("login") or []:
        if action.get("type") == "goto":
            on_site_url(resolve_secrets(action.get("url")), config, page, what="a login step's address")
        refuse_typing_off_site(page, action, config, everything=True)
        # DEC-29: a sign-in is blocked from writing like exploring, except what its own steps send: the browser
        # following a form post or a provider's auto-submitting form (a navigation), and the calls a submit step
        # (click, key press, fill with submit) makes. A script's background call at any other time stays blocked.
        submitting = _submits(action)

        def own_submission(request, submitting=submitting):
            return submitting or request.is_navigation_request()

        with ActivityWatch(page, block_writes=True, allow_write=own_submission) as watch:
            perform(page, action, config.get("inputs"), _option(options, "action_timeout_ms"))
            settle(page, watch, options)
        _say_blocked(watch)


def sign_in(config, name, headed=True, browser=None, wait_minutes=None):
    """
    Signs in as identity `name` and saves the session to session_file():
    the identity's login steps when it has them (and its secrets can be
    read; "${totp:NAME}" types the authenticator code), else a person signs
    in in the browser window (MFA, captcha) within wait_minutes
    (sign_in_wait_minutes). Returns the session file. Nothing secret is printed.
    """

    from playwright.sync_api import sync_playwright

    identity = identity_config(config, name)
    wait_minutes = sign_in_wait_minutes(config, identity, wait_minutes)
    use_credentials(config)
    options = {k: v for k, v in (config.get("limits") or {}).items() if k in SETTLE_DEFAULTS}
    automatic = bool(identity.get("login")) and secrets_available(identity.get("login"))
    if not automatic and not headed:
        raise RuntimeError(f"identity {name!r}: no login steps that can run - sign in with a visible browser (--headed)")
    playwright = None
    if browser is None:
        playwright = sync_playwright().start()
        launched = playwright.chromium.launch(headless=not headed)
    else:
        launched = browser
    try:
        context = launched.new_context(viewport=config.get("viewport") or {"width": 1440, "height": 900},
                                       user_agent=browser_user_agent(launched, config))
        page = context.new_page()
        if automatic:
            log(f"sign in as {name}: running the login steps")
            run_login(page, config, identity, options)
            done = signed_in(page, identity.get("signed_in"), SIGNED_IN_WAIT_MS * 2)
        else:
            page.goto(on_site_url(identity.get("login_url") or config["start_url"], config, what="the login page"),
                      wait_until=NAVIGATION_READY)
            log(f"sign in as {name} in the browser window (waiting up to {wait_minutes:g} min) ...")
            done = signed_in(page, identity.get("signed_in") or {"cookie": "__never__"}, wait_minutes * 60000)
        if not done:
            raise RuntimeError(f"identity {name!r}: the signed-in check {identity.get('signed_in')} never showed")
        target = write_session(session_file(config, name), browser_storage(context))
        context.close()
        log(f"session for {name} saved -> {target}")
        return target
    finally:
        if playwright is not None:
            launched.close()
            playwright.stop()
