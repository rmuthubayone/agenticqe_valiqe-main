"""Secrets and sessions: references, sign-in values, one-time codes, redaction."""

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from pathlib import Path
import secret_values
from safe_files import write_text as write_safely
from workspace import output_dir
from crawl_words import check_languages


# ============================================================
# Signed-in crawls: secrets and identities
# ============================================================
#
# Credentials live in a git-ignored JSON file the config names
# ("credentials_file", relative to the config file):
#     {"user": "qa@example.com", "password": "...", "registered": {"email": "..."}}
# Actions name them as ${secret:user} / ${secret:registered.email} (or
# ${env:NAME}); the value is read only when the action runs (perform). What
# the crawl writes keeps the reference: a value shown on a page (the
# signed-in user's email in the header) is replaced by it too (redact).
#
# An identity (config "identities") is a user the crawl signs in as:
#     "identities": {"registered": {
#         "login_url": "https://.../login",            (default start_url)
#         "login": [actions],                          (none: a person signs in)
#         "signed_in": {"text": "My Account"} | {"selector": css} | {"url": regex} | {"cookie": name},
#         "deny_actions": ["change password"],         (added to the config's)
#         "screenshots": false}}                       (no screenshots, no error HTML)
# crawler.py --sign-in NAME saves its browser session (cookies, storage)
# to sessions_dir()/<app>_<name>.json (git-ignored); pages, journeys or the
# whole run ("identity" / --identity) then crawl from it. Without a saved
# session, a page signs in with the login steps itself (and saves it).

#
# An authenticator code (MFA): a login step's value "${totp:NAME}" is the
# current code of the TOTP secret NAME in the credentials file (RFC 6238:
# base32 secret, 6 digits, 30 s; "NAME.digits" / "NAME.period" in the same
# file change them). The secret is hidden like any other; the code is never
# kept. A saved session is reused by every crawl of the same application and
# identity until it expires: its timed cookies all past, or older than the
# identity's "session_max_hours" (SESSION_MAX_HOURS by default; 0: no limit; the
# platform's housekeeping deletes session files that old). The folder it is in gets its own
# .gitignore (never committed); reports name the file, never its content.
# A page that shows the identity's login_url, or answers HTTP 401, where a
# page was asked for is signed out: signed in again once, then opened again.
# One page of a run signs an identity in at a time (all workers); the later
# pages use that new session, and a run signs in at most the identity's
# "max_sign_ins_per_run" times (MAX_SIGN_INS_PER_RUN), then stops saying why.
# "sign_in_wait_minutes" (config, identity, or --sign-in-wait-minutes): how
# long a person has to sign in in the browser window (SSO, a code by phone).

SECRET_REF_RE = re.compile(r"\$\{(env|secret|totp):([\w.-]+)\}")


def sessions_dir():
    """Where saved browser sessions are kept: the workspace's output/sessions (agent/, or the project's own), found when called."""
    return output_dir(__file__) / "sessions"


MIN_REDACTED_LENGTH = secret_values.MIN_REDACTED_LENGTH   # shorter: hidden only as a field's whole value
HASH_ROUTE_PAGES = 5          # pages with '#' links route learning probes at most, while none shows a route
SIGNED_IN_WAIT_MS = 5000      # how long a page may take to show the signed-in check
# A saved session older than this is not used (identity "session_max_hours"; 0: no limit): a session made only of
# session cookies never expires by its cookies (GAP-75).
SESSION_MAX_HOURS = 24
# Sign-ins one crawl run makes per identity when its session runs out (identity "max_sign_ins_per_run"): an
# application that allows one session per user ends the others' sessions at each one (BUG-93).
MAX_SIGN_INS_PER_RUN = 3
SIGN_IN_LOCK_S = 600          # how long a page waits while another page of the run signs the identity in
SIGN_IN_WAIT_MINUTES = 5      # --sign-in: how long a person has to sign in
TOTP_DIGITS = 6
TOTP_PERIOD_S = 30

_SECRETS = secret_values.SECRETS   # this process: name -> value (credentials file, ${env:...} used)


class MissingSecret(RuntimeError):
    pass


class RobotsDisallowed(RuntimeError):
    """The site's robots.txt does not allow crawling the start page (and the config does not say it is the
    client's own test environment)."""


def _flat_secrets(data, prefix=""):
    flat = {}
    for key, value in (data or {}).items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flat_secrets(value, name + "."))
        elif not str(key).startswith("//"):
            flat[name] = str(value)
    return flat


def _git_ignored(path):
    """True / False: git ignores the file; None: not in a git work tree (or no git)."""

    from qe_common import in_git_work_tree, warn_secrets_file_readable
    if not in_git_work_tree(path):      # an installed copy has no .git: nothing to ask, no process to start (SEC-115)
        warn_secrets_file_readable(path)
        return None
    try:
        result = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=str(Path(path).parent),
                                capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(result.returncode)


def use_credentials(config):
    """
    Loads the config's credentials file into this process (_SECRETS).
    Refuses a file git does not ignore (it would be committed). No file
    named: nothing to load.
    """

    check_languages(config)      # a language with no word lists is said in the log (the words: call_words)
    # The ${env:...} values the config names are known before anything is written: a page that starts from a
    # saved session never types them, but may show them.
    secret_values.load_env_references(config)
    name = config.get("credentials_file")
    if not name:
        return
    path = Path(name)
    if not path.is_absolute():
        path = Path(config.get("_config_dir") or ".") / path
    if not path.exists():
        raise MissingSecret(f"credentials file {path} not found")
    if _git_ignored(path) is False:
        raise MissingSecret(f"credentials file {path} is not git-ignored: add it to .gitignore first")
    _SECRETS.update(_flat_secrets(json.loads(path.read_text(encoding="utf-8"))))


def resolve_secrets(value):
    """'${secret:user}' / '${env:NAME}' -> the value (only for performing an action)."""

    if not isinstance(value, str) or "${" not in value:
        return value

    def one(match):
        kind, name = match.groups()
        if kind == "totp":
            if name not in _SECRETS:
                raise MissingSecret(f"authenticator secret {name!r} is not in the credentials file")
            try:
                code = totp_code(_SECRETS[name], digits=int(_SECRETS.get(f"{name}.digits") or TOTP_DIGITS),
                                 period=int(_SECRETS.get(f"{name}.period") or TOTP_PERIOD_S))
            except (ValueError, TypeError):
                # binascii.Error is a ValueError: the secret is named, never shown.
                raise MissingSecret(f"authenticator secret {name!r} is not a base32 key") from None
            # Every code typed is hidden like a secret in what is written (a scan of the field, a log): SEC-60.
            secret_values.remember(f"totp:{name}#{code}", code)
            return code
        if kind == "env":
            if name not in os.environ:
                raise MissingSecret(f"environment variable {name} is not set")
            _SECRETS[f"env:{name}"] = os.environ[name]
            return os.environ[name]
        if name not in _SECRETS:
            raise MissingSecret(f"secret {name!r} is not in the credentials file")
        return _SECRETS[name]

    return SECRET_REF_RE.sub(one, value)


def totp_code(secret, at=None, digits=TOTP_DIGITS, period=TOTP_PERIOD_S):
    """The authenticator code of a base32 TOTP secret at time `at` (now): RFC 6238, HMAC-SHA1."""

    key = re.sub(r"[\s-]", "", str(secret)).upper()
    key = base64.b32decode(key + "=" * (-len(key) % 8))
    counter = int((time.time() if at is None else at) // period)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return str(number % 10 ** digits).zfill(digits)


def session_expired(storage, saved_at=None, max_hours=None, now=None):
    """
    Why a saved session cannot be used any more, or None: every cookie
    with an expiry time is past, or it was saved (saved_at, epoch seconds)
    more than max_hours ago.
    """

    now = time.time() if now is None else now
    if max_hours and saved_at is not None and now - saved_at > float(max_hours) * 3600:
        return f"saved more than {max_hours} h ago"
    timed = [c for c in (storage or {}).get("cookies") or [] if float(c.get("expires") or -1) > 0]
    if timed and all(float(c["expires"]) <= now for c in timed):
        return "its cookies have expired"
    return None


def write_session(path, storage):
    """Saves a browser session; its folder gets a .gitignore ignoring everything in it (never committed)."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# saved browser sessions (crawler.py): never committed\n*\n", encoding="utf-8")
    else:
        # A folder whose .gitignore was there before (a sessions_dir the project chose, SEC-60): the session file
        # gets '*' added when it does not ignore everything.
        lines = [line.strip() for line in ignore.read_text(encoding="utf-8", errors="replace").splitlines()]
        if "*" not in lines and "/*" not in lines:
            # NEW-34: '*' is added, so a file saved under another name or in a sub-folder is ignored too.
            text = ignore.read_text(encoding="utf-8", errors="replace")
            ignore.write_text(text + ("" if text.endswith("\n") or not text else "\n")
                              + "# saved browser sessions (crawler.py): never committed\n*\n",
                              encoding="utf-8")
    if _git_ignored(path) is False:
        # Still not ignored (a rule that brings it back, or the file is tracked): not written at all.
        raise RuntimeError(f"the session file {path.name} would not be git-ignored in its folder: not saved - "
                           "choose a sessions_dir git ignores")
    write_safely(path, json.dumps(storage))     # one rename: a reader never sees half a file
    return path


def sign_in_wait_minutes(config, identity=None, given=None):
    """How long a person has to sign in: given (--sign-in-wait-minutes), the identity's, the config's, else 5."""

    for value in (given, (identity or {}).get("sign_in_wait_minutes"), config.get("sign_in_wait_minutes")):
        if value not in (None, ""):
            return float(value)
    return SIGN_IN_WAIT_MINUTES


def secrets_available(actions):
    """Whether every ${secret:...} / ${env:...} the actions name can be read."""

    try:
        for action in actions or []:
            for key in ("value", "url"):
                resolve_secrets(action.get(key))
    except MissingSecret:
        return False
    return True


def redact(data):
    """data with every secret value in its strings replaced by its reference (secret_values.redact: also
    URL-encoded, HTML-escaped and in any letter case)."""

    return secret_values.redact(data)
