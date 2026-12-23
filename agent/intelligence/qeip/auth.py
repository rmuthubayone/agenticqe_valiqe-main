"""
Sign-in, users and access (4.7.8): who did what, and who may do it.

Off until the first platform administrator is created (Administration ›
Users): until then the platform is open on this machine as before and every
action is "local". Once a user exists every /api/ call needs a signed-in
session, except what permissions.py marks "open".

Sign-in never goes off by losing users (SEC-67): the first user sets a flag kept in the database (meta
auth_required). While it is set and the users document holds nobody (emptied or missing) every request is refused,
except creating a new first platform administrator from the server's own machine (SETUP_ROUTES); an unreadable users document
that cannot be read refuses every request; the last platform administrator can be neither deleted nor demoted.
While sign-in is off, only a request from this machine is answered (its Host names this machine and its address
is a loopback one, or the address a trusted proxy forwards): checked on every request, not only at start-up.

Users: the "users" document in the database (state_docs; before ARC-50 data/users.json),
    {name: {salt, hash, source, platform_admin, disabled, must_change, display, email,
            created_at, created_by, last_login}}
Passwords are checked by an identity provider (identity.py; today the local
one); they are never stored or logged. A new user, or one whose password an
administrator reset, chooses their own password at the next sign-in.

Access: a platform administrator may do everything in every project. Anyone
else holds one role per project (projects.py) and may do what that role's
permissions allow (roles.py, permissions.py), together with what the roles of
their groups in that project allow (groups.py, while auth.groups is on). The request's project is the
X-QEIP-Project header, else the session's last project, else the person's
first project.

Sessions: a random token in an HttpOnly, SameSite=Strict cookie; only its
hash is stored (store.py sessions), so a restart keeps people signed in.
A session ends after auth.session_hours, or after auth.idle_minutes without a
request the person made (background polls, X-QEIP-Background, do not count).
Ten wrong passwords for a name lock it for 5 minutes.

Two-step sign-in (GAP-25, auth.mfa): a person who set up an authenticator app (mfa.py) gives its code, or one of
their recovery codes, after the password; a code works once. auth.mfa_required makes it a must for everyone or the
holders of auth.mfa_roles: until they set it up only their own account opens. A company sign-in (oidc.py) asks
the code too (company_code), unless an administrator trusts the company sign-in's own second step
(auth.oidc_trust_mfa, off by default); then people who sign in only through the company need no VALIQE code.

Password reset (GAP-25, auth.password_reset): a person gives their name or email; when it is an enabled account
with a password and an email, a one-time link (a random token; only its hash is kept, the password_resets document in the database)
goes to that email and works for auth.reset_minutes. The answer is the same whether or not an account matched (no
account enumeration). Using the link sets the new password and ends the person's sessions. The link starts with
the address an administrator set for links (Notifications); with none set, no link is sent and the person is told
an administrator must set it (never the request's own Host, which whoever asks controls).

The signed-in name is the actor of every audit row and job of that request
(ACTOR, a context variable read by store.py); PROJECT is the request's project.

Usage:
    auth = Auth(paths, settings, store, roles, projects)
    auth.create_user("vignesh", "a long password", platform_admin=True)
    token, max_age = auth.login("vignesh", "a long password")
    user = auth.check("POST", "/api/e2e/scenarios/{name}/run", {"name": "x"}, cookie_header, headers)
"""

import contextvars
import hashlib
import os
import re
import secrets
import shutil
import threading
import time

from qeip import mfa
from qeip.config import read_json, write_json
from qeip.identity import LocalProvider
from qeip.store import StateConflict
from qeip.permissions import JOB_PERM_DEFAULT, JOB_PERMS, OLD_ROLES, PERMISSION_IDS, permission_label, rule_for
from qeip.projects import DEFAULT

ACTOR = contextvars.ContextVar("qeip_actor", default="local")
PROJECT = contextvars.ContextVar("qeip_project", default=None)
COOKIE = "qeip_session"
PROJECT_HEADER = "X-QEIP-Project"
BACKGROUND_HEADER = "X-QEIP-Background"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-@]{1,63}")
LOCK_AFTER = 10               # wrong passwords for one name from one address, then that pair waits LOCK_S
ADDRESS_LOCK_AFTER = 30       # wrong passwords from one address, any names, then that address waits LOCK_S
LOCK_S = 300
from qeip.audit_feed import UNKNOWN_NAME   # noqa: E402  what a failed sign-in's row says for a name that is no account (SEC-112)
FAILED_ACTIONS = ("sign_in_failed", "password_reset_asked")     # their rows outside the chain: own retention
MAX_FAIL_ENTRIES = 10_000     # the failure counters are pruned beyond this (names are the caller's choice)
TOUCH_S = 30                   # last_seen is written at most this often per session
RESET_ASKS = 3                 # reset links one name or email may ask for per LOCK_S ...
RESET_ASKS_ADDRESS = 20        # ... and one address, any names
RESET_SAID = ("If that name or email belongs to an account with an email address, a link to choose a new password "
              "is on its way. It works once, for a short time.")
RESET_NO_ADDRESS = ("password reset links need the address people open VALIQE at: a platform administrator sets it "
                    "(Administration › Notifications › Links in the messages)")
PUBLIC = ("display", "email", "platform_admin", "disabled", "must_change", "source", "created_at", "created_by",
          "last_login", "mfa", "external_id", "company_link", "company_subject", "archived", "archived_at",
          "archived_by")
# A person's own choices, kept with their account (name -> default). job_end_notice: tell them when a job they
# started or watch ends while they are on another screen (FEA-11, ui/js/jobnotice.js).
PREFERENCES = {"job_end_notice": True}
COMPANY_STEP_S = 300           # a company sign-in waiting for VALIQE's two-step code must get it within this
COMPANY_STEP_TRIES = 5         # wrong codes before that sign-in starts again at the company
COMPANY_ONLY = ("oidc", "scim")    # sources whose people sign in only through the company (no password here)
REQUIRED_KEY = "auth_required"     # database meta: sign-in was turned on (SEC-67); losing the users never turns it off
# What a person at the server's own machine may still do when sign-in is on but no users are left: see the users
# screen and create a new first platform administrator.
RESETS_DOC = "password_resets"  # {token hash: {user, expires}} (ARC-50; was the password_resets document in the database)
MFA_DOC = "mfa_secrets"         # {user: {secret, pending, recovery, last_step}} (ARC-50; was data/mfa.secrets.json); never sent out
USERS_DOC = "users"            # the database document holding {name: record} (ARC-50; was data/users.json)
SETUP_ROUTES = {("GET", "/api/session"), ("GET", "/api/users"), ("POST", "/api/users")}
UNREADABLE = ("the list of users (the users document in the database) cannot be read: every request is refused until it is restored "
              "from a backup")
NO_USERS_LEFT = ("sign-in is on but no users are left (the users document in the database is empty or missing): restore it from a "
                 "backup, or create a new first platform administrator at the VALIQE server's own machine "
                 "(Administration › Users)")
OFF_AWAY = ("sign-in is off, so VALIQE answers only on the server's own machine: create the first platform "
            "administrator there (Administration › Users) to open it to other computers")


class AuthError(Exception):
    def __init__(self, status, message, detail=None):
        super().__init__(message)
        self.status, self.message, self.detail = status, message, detail


class CompanyCodeNeeded(AuthError):
    """A company sign-in that needs VALIQE's two-step code next (Auth.company_code with this ticket)."""

    def __init__(self, ticket):
        super().__init__(401, "enter the code from your authenticator app", {"mfa": "code"})
        self.ticket = ticket


def _bearer(headers):
    """The Authorization: Bearer value of a request ("" when none)."""
    given = str((headers or {}).get("Authorization") or "")
    return given[7:].strip() if given[:7].lower() == "bearer " else ""


def _token_hash(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


class Auth:
    def __init__(self, paths, settings, store, roles, projects, provider=None):
        self.paths, self.settings, self.store = paths, settings, store
        self.roles, self.projects = roles, projects
        self.provider = provider or LocalProvider()
        self.groups = None        # groups.Groups (api.Platform): a person's groups add their roles (GAP-25)
        self.tokens = None        # access_tokens.AccessTokens (api.Platform): a CI pipeline's bearer token (GAP-16)
        self.mailer = None        # (to, subject, lines) -> sends an email (alerts.Alerts.mail): reset links
        self.link_base = None     # () -> the portal's address for links in emails
        self.background = True    # reset emails are sent in the background (tests: False)
        self.resets_file = paths.data / "password_resets.json"     # before ARC-50; now the RESETS_DOC document
        self.mfa_file = paths.data / "mfa.secrets.json"            # before ARC-50; now the MFA_DOC document
        self._asked = {}          # reset asks: key -> [times]
        self.file = paths.data / "users.json"     # before ARC-50 the users lived here; now they are the "users" document
        self._seen = threading.local()            # the version of the users document this thread last read
        self._lock = threading.Lock()
        self._fails = {}          # (name, address) or ("", address) -> [count, first failure time]
        self._company_steps = {}  # ticket hash -> company sign-in waiting for its two-step code (company_code)
        self._required = False    # REQUIRED_KEY seen set (it is never cleared)
        try:
            self._migrate()
            if self._users():
                self._mark_required()     # an installation that had users before the flag existed
        except (ValueError, OSError) as exc:      # unreadable: check() refuses every request until it is restored
            store.event("users_unreadable", f"Sign-in: {exc}", severity="error")

    # ============================================================
    # Users
    # ============================================================

    def _users(self):
        """{name: record}; ValueError (or OSError) when the users document cannot be read or is not a list of users."""
        epoch = self.store.epoch
        try:
            users, version = self.store.doc_get(USERS_DOC, {})
        except ValueError as exc:
            raise ValueError(f"the users document in the database is not readable ({exc})")
        users = users or {}
        if not isinstance(users, dict) or not all(isinstance(u, dict) for u in users.values()):
            raise ValueError("the users document in the database is not a list of users")
        self._seen.read = (epoch, version)
        return users

    def _save_users(self, users):
        """Write the users in one transaction; StateConflict when another writer changed them since this thread
        read them (ARC-50)."""
        epoch, version = getattr(self._seen, "read", (self.store.epoch, None))
        if epoch != self.store.epoch:
            raise StateConflict("the users were restored since they were read")
        self._seen.read = (epoch, self.store.doc_put(USERS_DOC, users, expect=version))

    def required(self):
        """Sign-in was turned on once (the first user was created): it stays on whatever happens to the users document."""
        if not self._required:
            self._required = self.store.meta_get(REQUIRED_KEY) == "1"
        return self._required

    def _mark_required(self):
        if not self.required():
            self.store.meta_set(REQUIRED_KEY, "1")
            self._required = True

    def has_users(self):
        """Somebody can sign in, or may: False only when the users document is readable and holds nobody (the first
        platform administrator may be created). Unreadable counts as True (nothing opens)."""
        try:
            return bool(self._users())
        except (ValueError, OSError):
            return True

    def _migrate(self):
        """Users of the old sign-in (one role for the whole platform) become members of the Default project."""
        users = self._users()
        old = {n: u for n, u in users.items() if "role" in u}
        if not old:
            return
        write_json(self.file.with_name("users.json.migrated"), users)
        moved = {}
        for name, u in old.items():
            role = u.pop("role")
            u.setdefault("source", "local")
            u["platform_admin"] = role == "admin"
            u.setdefault("disabled", False)
            u.setdefault("must_change", False)
            moved[name] = {"was": role, "platform_admin": role == "admin", DEFAULT: OLD_ROLES.get(role, "viewer")}
            self.projects.set_member(DEFAULT, name, moved[name][DEFAULT])
        self._save_users(users)
        self.store.audit("users_migrated", "users", after=moved)

    def enabled(self):
        """Sign-in is on: users exist, or existed (required), or the users document cannot be read."""
        return self.has_users() or self.required()

    def from_here(self, headers, client=None):
        """The request comes from the server's own machine: its Host names this machine and its address is a
        loopback one (behind a trusted proxy, the address it forwards). client None: a call made inside the
        portal (its Host is still checked)."""
        from qeip.at_server import client_address, trusted_proxies
        from qeip.web import LOCAL_HOSTS, host_name
        headers = headers or {}
        host = headers.get("Host") or ""
        if host and host_name(host) not in LOCAL_HOSTS:
            return False
        if client is None:
            return True
        asked = type("Asked", (), {"client": str(client), "headers": headers})()
        ip = client_address(asked, trusted_proxies(self.settings))
        return bool(ip is not None and ip.is_loopback)

    def address_of(self, client, headers=None):
        """The address wrong passwords and reset links are counted by (SEC-76): the person's own, as a trusted proxy
        (Platform settings > Portal > Trusted proxies) forwards it, so the people behind one gateway are not one
        address; the connection's own when that cannot be told (forwarding headers nobody trusts say nothing)."""
        from qeip.at_server import client_address, trusted_proxies
        asked = type("Asked", (), {"client": str(client or ""), "headers": headers or {}})()
        ip = client_address(asked, trusted_proxies(self.settings))
        return str(ip) if ip is not None else str(client or "")

    oidc = None                   # oidc.Oidc (api.Platform): the company sign-in, when set up

    def sign_in_options(self):
        """What the sign-in screen offers besides name and password."""
        company = self.oidc is not None and self.oidc.enabled()
        return {"reset": bool(self.settings.get("auth.password_reset")), "mfa": self.mfa_on(),
                "company": company, "company_label": self.oidc.label() if company else "",
                "password": self.password_login_on()}

    def password_login_on(self):
        """Whether name-and-password sign-in works (auth.password_login, default on). Turning it off counts only
        while the company sign-in is on, so a mistake cannot lock everyone out; QE_ALLOW_PASSWORD_LOGIN=1 in the
        server's environment turns it back on without the portal (the way back in)."""
        if self.settings.get("auth.password_login") is not False:
            return True
        if os.environ.get("QE_ALLOW_PASSWORD_LOGIN") == "1":
            return True
        return not (self.oidc is not None and self.oidc.enabled())

    def _public(self, name, u, logins=None):
        out = {"name": name, **{k: u.get(k) for k in PUBLIC}, "projects": self.projects.memberships(name)}
        at = (logins if logins is not None else self.store.logins()).get(name)
        if at:
            out["last_login"] = at       # the database's; a file's older value shows until the next sign-in
        if self.groups is not None:
            out["groups"] = [g["id"] for g in self.groups.of_user(name)]
        return out

    @staticmethod
    def _inactive(u):
        """True: this account cannot sign in or act (disabled, or archived: GAP-90). The one place that decides."""
        return bool(u.get("disabled") or u.get("archived"))

    @staticmethod
    def _inactive_why(u):
        """Why an inactive account is refused, in a word: "archived" or "disabled" (one place, GAP-90)."""
        return "archived" if u.get("archived") else "disabled"

    def _inactive_message(self, u):
        return f"this account is {self._inactive_why(u)}: ask a platform administrator"

    def members_with_archived(self, gid, wanted):
        """GAP-90: a group edit never drops an archived person (the pickers hide them, so an edit does not send
        them): the members sent plus the group's archived members. The one place both the Users screen and the
        directory (SCIM) use."""
        now = (self.groups.get(gid) or {}).get("members") or []
        kept = [m for m in now if (self._users().get(m) or {}).get("archived")]
        return sorted({str(m) for m in wanted or []} | set(kept))

    def users(self, archived=False):
        """The people, archived ones left out unless archived (the Users screen's toggle; pickers never ask)."""
        logins = self.store.logins()
        seen = self.store.session_activity()
        idle = self.session_limits()["idle_minutes"] * 60
        now = time.time()
        out = []
        for n, u in sorted(self._users().items()):
            if not (archived or not u.get("archived")):
                continue
            row = self._public(n, u, logins)
            count, last = seen.get(n, (0, None))
            row["signed_in"] = bool(count) and not (idle and now - last > idle)     # USR-C: a live, not idle session
            if last:
                row["last_active"] = last       # written at most every TOUCH_S per session, never on every request
            out.append(row)
        return out

    def get_user(self, name):
        u = self._users().get(name)
        return self._public(name, u) if u else None

    def _check_password(self, password):
        least = int(self.settings.get("auth.min_password") or 8)
        if not isinstance(password, str) or len(password) < least:
            raise ValueError({"password": f"at least {least} characters"})
        if self.settings.get("auth.password_mix") and not (re.search(r"[^\W\d_]", password) and re.search(r"\d", password)):
            raise ValueError({"password": "letters and digits (Platform settings › Sign-in)"})

    @staticmethod
    def _admins(users, skip=None):
        return [n for n, u in users.items() if u.get("platform_admin") and not Auth._inactive(u) and n != skip]

    def create_user(self, name, password, platform_admin=False, display="", email="", project=None, role=None,
                    temporary=True):
        errors = {}
        if not isinstance(name, str) or not NAME.fullmatch(name):
            errors["name"] = "2-64 letters, digits, . _ - @"
        if role is not None and not self.roles.exists(role):
            errors["role"] = "choose a role"
        if project is not None and not self.projects.get(project):
            errors["project"] = "choose a project"
        try:
            self._check_password(password)
        except ValueError as exc:
            errors.update(exc.args[0])
        if errors:
            raise ValueError(errors)
        with self._lock:
            users = self._users()
            if name in users:
                raise ValueError({"name": "that user exists"})
            first = not users
            if first and not platform_admin:
                raise ValueError({"platform_admin": "the first user is a platform administrator"})
            from_actor = ACTOR.get()
            users[name] = {**self.provider.new_secret(password), "source": self.provider.name,
                           "platform_admin": bool(platform_admin), "disabled": False,
                           "must_change": bool(temporary) and not first,
                           "display": str(display or "")[:80], "email": str(email or "")[:120],
                           "created_at": time.time(), "created_by": from_actor, "last_login": None}
            self._save_users(users)
            self._mark_required()
        self.store.audit("user_created", name, after={"platform_admin": bool(platform_admin), "project": project,
                                                      "role": role})
        if project and role:
            self.projects.set_member(project, name, role)
        return self.get_user(name)

    def preferences(self, name, u=None):
        """The person's own choices (PREFERENCES), their defaults where not chosen."""
        u = u if u is not None else (self._users().get(name) or {})
        kept = u.get("preferences") or {}
        return {k: bool(kept.get(k, d)) for k, d in PREFERENCES.items()}

    def set_preferences(self, name, given):
        """The person changes their own choices: {name: true | false} of PREFERENCES; ValueError({name: why}) for
        an unknown name or a value that is not true or false; KeyError for no such account."""
        if not isinstance(given, dict) or not given:
            raise ValueError({"preferences": "expected {name: true or false}"})
        bad = {k: "no such choice" for k in given if k not in PREFERENCES}
        bad.update({k: "true or false" for k, v in given.items() if k in PREFERENCES and not isinstance(v, bool)})
        if bad:
            raise ValueError(bad)
        with self._lock:
            users = self._users()
            if name not in users:
                raise KeyError(name)
            users[name]["preferences"] = {**(users[name].get("preferences") or {}), **given}
            self._save_users(users)
            return self.preferences(name, users[name])

    def update_user(self, name, display=None, email=None, platform_admin=None, disabled=None, password=None,
                    by=None, mfa_reset=False, external_id=None, company_link=None):
        """An administrator's change; a new password here is temporary (the person changes it at sign-in).
        company_link: a platform administrator's account may be matched by its email at a company sign-in
        (company_sign_in); False also unlinks the company account it is linked to."""
        if password is not None:
            self._check_password(password)
        with self._lock:
            users = self._users()
            if name not in users:
                raise KeyError(name)
            u = users[name]
            before = {k: u.get(k) for k in ("display", "email", "platform_admin", "disabled", "external_id",
                                            "company_link", "company_subject")}
            if (platform_admin is False or disabled) and not self._admins(users, skip=name) and \
                    u.get("platform_admin") and not self._inactive(u):
                raise ValueError({"platform_admin": "the last platform administrator stays one"})
            if disabled and by == name:
                raise ValueError({"disabled": "you cannot disable yourself"})
            if display is not None:
                u["display"] = str(display)[:80]
            if email is not None:
                u["email"] = str(email)[:120]
            if external_id is not None:
                u["external_id"] = str(external_id)[:200]
            if platform_admin is not None:
                u["platform_admin"] = bool(platform_admin)
            if disabled is not None:
                u["disabled"] = bool(disabled)
            if company_link is not None:
                u["company_link"] = bool(company_link)
                if not company_link:
                    u.pop("company_subject", None)
            if password is not None:
                u.update(self.provider.new_secret(password))
                u["must_change"] = by != name
            self._save_users(users)
        if mfa_reset:
            self._mfa_drop(name)
        if disabled or password is not None or mfa_reset:
            self.store.session_drop(user=name)
        after = {k: u.get(k) for k in before}
        self.store.audit("user_changed", name, before={k: v for k, v in before.items() if after[k] != v},
                         after={**{k: v for k, v in after.items() if before[k] != v},
                                **({"password_reset": True} if password is not None else {}),
                                **({"mfa_reset": True} if mfa_reset else {})})
        return self.get_user(name)

    def change_password(self, name, current, password, keep_token=None):
        """The person's own change: the current password, then a new one; other sessions end."""
        users = self._users()
        if name not in users or not self.provider.verify(users[name], current):
            raise ValueError({"current": "that is not your current password"})
        self._check_password(password)
        if self.provider.verify(users[name], password):
            raise ValueError({"password": "choose a password other than the current one"})
        with self._lock:
            users = self._users()
            users[name].update(self.provider.new_secret(password))
            users[name]["must_change"] = False
            self._save_users(users)
        self.store.session_drop(user=name, keep=_token_hash(keep_token) if keep_token else None)
        self.store.audit("password_changed", name, actor=name)

    def sign_out_everywhere(self, name):
        """USR-C: end every session of the person (a lost laptop, a leaver, a shared machine): their open pages get
        the sign-in screen at the next request. Access tokens (CI, the local program) are separate and stay: they are
        revoked from the person's Access tokens, or end with a disable or an archive. The count of ended sessions.
        KeyError: no such user."""
        if name not in self._users():
            raise KeyError(name)
        ended = self.store.session_activity().get(name, (0, None))[0]
        self.store.session_drop(user=name)
        self.store.audit("signed_out_everywhere", name, after={"sessions": ended})
        return ended

    def archive_user(self, name, by=None):
        """GAP-90: an administrator archives a person instead of deleting them. They cannot sign in, and their
        sessions, access tokens and password-reset links stop working; they leave the Users list (unless archived
        people are shown) and the pickers. Everything they did and own stays, and so do their project memberships
        (kept for Restore). The last platform administrator and the person's own account cannot be archived.
        KeyError: no such user."""
        with self._lock:
            users = self._users()
            if name not in users:
                raise KeyError(name)
            if by == name:
                raise ValueError({"name": "you cannot archive yourself"})
            if users[name].get("platform_admin") and not self._inactive(users[name]) and not self._admins(users, skip=name):
                raise ValueError({"name": "make another user a platform administrator first"})
            if users[name].get("archived"):
                return self.get_user(name)
            users[name].update(archived=True, archived_at=time.time(), archived_by=by)
            self._save_users(users)
            self._resets_change(lambda resets: self._without(resets, lambda r: r.get("user") == name))
        self.store.session_drop(user=name)
        self.store.audit("user_archived", name, after={"archived": True})
        return self.get_user(name)

    def restore_user(self, name):
        """A person archived earlier signs in again (as they were: a disabled account stays disabled).
        Their sessions and reset links ended at the archive and stay ended."""
        with self._lock:
            users = self._users()
            if name not in users:
                raise KeyError(name)
            if not users[name].get("archived"):
                return self.get_user(name)
            for k in ("archived", "archived_at", "archived_by"):
                users[name].pop(k, None)
            self._save_users(users)
        self.store.audit("user_restored", name, after={"archived": False})
        return self.get_user(name)

    # ============================================================
    # Two-step sign-in (GAP-25)
    # ============================================================

    def mfa_on(self):
        return bool(self.settings.get("auth.mfa"))

    def mfa_required(self, name, u=None):
        """True when the person must use two-step sign-in (auth.mfa_required)."""
        u = u if u is not None else self._users().get(name)
        if not u or not self.mfa_on():
            return False
        if self.settings.get("auth.oidc_trust_mfa") and u.get("source") in COMPANY_ONLY:
            return False                     # only the company's sign-in, whose own second step is trusted
        mode =self.settings.get("auth.mfa_required") or "nobody"
        if mode == "everyone":
            return True
        if mode != "roles":
            return False
        wanted = set(self.settings.get("auth.mfa_roles") or [])
        held = {r for p in self.my_projects(name) for r in p["roles"]}
        return bool(held & wanted) or (bool(u.get("platform_admin")) and "platform_admin" in wanted)

    @staticmethod
    def _without(data, drop):
        """data with the entries whose record drop() accepts removed (in place)."""
        for key in [k for k, r in data.items() if drop(r)]:
            del data[key]

    def _resets_change(self, change):
        """change(resets) in one database transaction (ARC-50)."""
        return self.store.doc_update(RESETS_DOC, change, {})

    def _mfa_all(self):
        data = self.store.doc_get(MFA_DOC, {})[0]
        return data if isinstance(data, dict) else {}

    def _mfa_change(self, change):
        """change(secrets) in one database transaction; a ValueError it raises writes nothing (ARC-50)."""
        return self.store.doc_update(MFA_DOC, change, {})

    def _mfa_set_flag(self, name, on):
        users = self._users()
        if name in users:
            users[name]["mfa"] = bool(on)
            self._save_users(users)

    def _mfa_drop(self, name):
        with self._lock:
            self._mfa_change(lambda data: (data.pop(name, None), None)[1])
            self._mfa_set_flag(name, False)

    def _mfa_accept(self, name, code):
        """True for the person's current code (once) or an unused recovery code (used up)."""
        outcome = {}

        def use(data):
            rec = data.get(name) or {}
            step = mfa.check(rec.get("secret"), code, after_step=rec.get("last_step"))
            if step is not None:
                rec["last_step"] = step
                data[name] = rec
                outcome["ok"] = True
                return
            hashed = mfa.hash_code(code)
            if not code or hashed not in (rec.get("recovery") or []):
                return
            rec["recovery"] = [h for h in rec["recovery"] if h != hashed]
            data[name] = rec
            outcome["ok"], outcome["left"] = True, len(rec["recovery"])
        with self._lock:
            self._mfa_change(use)
        if not outcome.get("ok"):
            return False
        if "left" not in outcome:
            return True
        left = outcome["left"]
        self.store.audit("mfa_recovery_used", name, after={"left": left}, actor=name)
        return True

    def mfa_status(self, name):
        u = self._users().get(name) or {}
        rec = self._mfa_all().get(name) or {}
        return {"on": self.mfa_on(), "enabled": bool(u.get("mfa")), "required": self.mfa_required(name, u),
                "recovery_left": len(rec.get("recovery") or [])}

    def mfa_setup(self, name):
        """A new secret for the person's app (kept pending until a code of it confirms it)."""
        if not self.mfa_on():
            raise ValueError({"mfa": "two-step sign-in is off: ask a platform administrator"})
        secret = mfa.new_secret()
        with self._lock:
            self._mfa_change(lambda data: data.setdefault(name, {}).__setitem__("pending", secret))
        return {"secret": secret, "uri": mfa.uri(secret, name)}

    def mfa_enable(self, name, code):
        """The app's first code confirms it: two-step sign-in is on for the person; their recovery codes."""
        codes = mfa.recovery_codes()

        def enable(data):
            rec = data.get(name) or {}
            step = mfa.check(rec.get("pending"), code)
            if step is None:
                raise ValueError({"code": "that is not the app's current code"})
            data[name] = {"secret": rec["pending"], "last_step": step, "recovery": [mfa.hash_code(c) for c in codes]}
        with self._lock:
            self._mfa_change(enable)
            self._mfa_set_flag(name, True)
        self.store.audit("mfa_enabled", name, actor=name)
        return codes

    def mfa_disable(self, name, password):
        users = self._users()
        if name not in users or not self.provider.verify(users[name], password):
            raise ValueError({"password": "that is not your current password"})
        if self.mfa_required(name, users[name]):
            raise ValueError({"mfa": "two-step sign-in is required for you"})
        self._mfa_drop(name)
        self.store.audit("mfa_disabled", name, actor=name)

    def mfa_new_recovery(self, name, code):
        if not self._users().get(name, {}).get("mfa"):
            raise ValueError({"mfa": "set up two-step sign-in first"})
        codes = mfa.recovery_codes()

        def renew(data):
            rec = data.get(name) or {}
            step = mfa.check(rec.get("secret"), code, after_step=rec.get("last_step"))
            if step is None:
                raise ValueError({"code": "that is not the app's current code"})
            rec.update(last_step=step, recovery=[mfa.hash_code(c) for c in codes])
            data[name] = rec
        with self._lock:
            self._mfa_change(renew)
        self.store.audit("mfa_recovery_renewed", name, actor=name)
        return codes

    # ============================================================
    # Password reset (GAP-25)
    # ============================================================

    def _reset_allowed(self, key, limit, now):
        times = [t for t in self._asked.get(key, []) if now - t < LOCK_S]
        self._asked[key] = times + [now]
        if len(self._asked) > MAX_FAIL_ENTRIES:
            self._asked = {k: v for k, v in self._asked.items() if v and now - v[-1] < LOCK_S}
        return len(times) < limit

    def request_reset(self, who, address=""):
        """Sends a one-time link to the account's email when name or email matches an enabled account with a
        password; says the same (RESET_SAID) either way. AuthError 404 while password reset is off, 409 while no
        link address is set: the link is built only from the address an administrator set (link_base), never
        from the request's Host or forwarding headers, which whoever asks controls."""
        if not self.settings.get("auth.password_reset") or not self.enabled():
            raise AuthError(404, "password reset is off: ask a platform administrator")
        base = str((self.link_base() if self.link_base else "") or "").strip()
        if not base:
            raise AuthError(409, RESET_NO_ADDRESS)
        now, who = time.time(), str(who or "").strip()[:120]
        with self._lock:
            if (not who or not self._reset_allowed(("who", who.lower()), RESET_ASKS, now) or
                not self._reset_allowed(("address", address or ""), RESET_ASKS_ADDRESS, now)):
                return RESET_SAID
        users = self._users()
        name = who if who in users else None
        if name is None:
            found = [n for n, u in users.items() if (u.get("email") or "").lower() == who.lower()]
            name = found[0] if len(found) == 1 else None
        u = users.get(name) if name else None
        if not u or self._inactive(u) or not u.get("email") or not u.get("salt"):
            self._audit_failed("password_reset_asked", None, {"matched": False}, actor="anonymous")
            return RESET_SAID
        token = secrets.token_urlsafe(32)
        minutes = int(self.settings.get("auth.reset_minutes") or 30)
        with self._lock:
            def add(resets):
                self._without(resets, lambda r: r.get("expires", 0) <= now or r.get("user") == name)   # one live link per person
                resets[_token_hash(token)] = {"user": name, "expires": now + minutes * 60}
            self._resets_change(add)
        self.store.audit("password_reset_asked", name, after={"matched": True}, actor="anonymous")
        lines = [f"Someone asked to reset the password of the BayOne VALIQE account {name}.",
                 f"Open this link within {minutes} minutes to choose a new password (it works once):",
                 f"{base.rstrip('/')}/#/reset/{token}", "",
                 "If it was not you, ignore this message: your password stays as it is."]

        def send():
            try:
                if not self.mailer:
                    raise RuntimeError("no mail server")
                self.mailer([u["email"]], "[VALIQE] Choose a new password", lines)
            except Exception as error:  # noqa: BLE001 - the answer never says whether a link went out
                self.store.event("reset_mail_failed", f"password reset link for {name}: {type(error).__name__}",
                                 severity="warn")
        if self.background:
            threading.Thread(target=send, daemon=True, name="password-reset").start()
        else:
            send()
        return RESET_SAID

    def reset_password(self, token, password):
        """The new password of the link's person; the link is used up and their sessions end. ValueError."""
        if not self.settings.get("auth.password_reset"):
            raise ValueError({"token": "password reset is off: ask a platform administrator"})
        now, key = time.time(), _token_hash(token or "")
        with self._lock:
            entry = (self.store.doc_get(RESETS_DOC, {})[0] or {}).get(key)
            if not token or not entry or entry.get("expires", 0) <= now:
                raise ValueError({"token": "this link has expired or was used: ask for a new one"})
        self._check_password(password)
        name = entry["user"]
        with self._lock:
            users = self._users()
            if name not in users or self._inactive(users[name]):
                raise ValueError({"token": "this link has expired or was used: ask for a new one"})
            users[name].update(self.provider.new_secret(password))
            users[name]["must_change"] = False
            self._save_users(users)
            self._resets_change(lambda resets: self._without(
                resets, lambda r: r.get("user") == name or r.get("expires", 0) <= now))
            self._fails = {k: v for k, v in self._fails.items() if k[0] != name}
        self.store.session_drop(user=name)
        self.store.audit("password_reset", name, actor=name)
        return name

    # ============================================================
    # Sessions
    # ============================================================

    def _locked(self, key, limit, now):
        fails = self._fails.get(key)
        return bool(fails) and fails[0] >= limit and now - fails[1] < LOCK_S

    def _count_failure(self, key, now):
        fails = self._fails.get(key)
        if fails and now - fails[1] >= LOCK_S:
            fails = None
        self._fails[key] = [(fails[0] if fails else 0) + 1, fails[1] if fails else now]
        if len(self._fails) > MAX_FAIL_ENTRIES:
            for k in [k for k, v in self._fails.items() if now - v[1] >= LOCK_S]:
                self._fails.pop(k, None)

    def _audit_failed(self, action, known, after=None, actor=None):
        """A failed sign-in (or an unmatched reset ask) in the audit (SEC-112): the account's name only when it is
        one (known), else UNKNOWN_NAME, never what was typed nor the caller's address; outside the audit chain,
        removed after retention.failed_sign_in_days (housekeeping.py)."""
        target = known if known else UNKNOWN_NAME
        self.store.audit(action, target, after=after, actor=actor or target, chained=False)

    def login(self, name, password, address="", code=None):
        """A session token for a right name and password. Wrong passwords are counted per name and address
        (a stranger cannot lock someone out from elsewhere) and per address over all names."""
        if not self.password_login_on():
            raise AuthError(403, "name and password sign-in is turned off: use the company sign-in")
        now = time.time()
        key, by_address = (str(name)[:64], address or ""), ("", address or "")
        with self._lock:
            if self._locked(key, LOCK_AFTER, now) or self._locked(by_address, ADDRESS_LOCK_AFTER, now):
                raise AuthError(429, "too many wrong passwords: try again in a few minutes")
        user = self._users().get(name) if isinstance(name, str) else None
        if not user or not self.provider.verify(user, password):
            with self._lock:
                self._count_failure(key, now)
                self._count_failure(by_address, now)
            time.sleep(0.5)
            self._audit_failed("sign_in_failed", name if user else None)
            raise AuthError(401, "wrong name or password")
        if self._inactive(user):
            self._audit_failed("sign_in_failed", name, {"why": self._inactive_why(user)})
            raise AuthError(403, self._inactive_message(user))
        if self.mfa_on() and user.get("mfa"):
            if not code:
                raise AuthError(401, "enter the code from your authenticator app", {"mfa": "code"})
            if not self._mfa_accept(name, code):
                with self._lock:
                    self._count_failure(key, now)
                    self._count_failure(by_address, now)
                self._audit_failed("sign_in_failed", name, {"why": "code"})
                raise AuthError(401, "wrong code: give the app's current code or a recovery code", {"mfa": "code"})
        with self._lock:
            self._fails.pop(key, None)
        if getattr(self.provider, "needs_rehash", None) and self.provider.needs_rehash(user):
            with self._lock:
                users = self._users()
                if name in users:
                    users[name].update(self.provider.new_secret(password))
                    self._save_users(users)
        return self._start_session(name)

    def session_limits(self):
        """How long a sign-in lasts: {"hours", "idle_minutes"} (0: never idle out). The one place that reads the two
        settings; the sign-in, the idle check and the Users screen all use it."""
        return {"hours": float(self.settings.get("auth.session_hours") or 12),
                "idle_minutes": float(self.settings.get("auth.idle_minutes") or 0)}

    def _start_session(self, name, via=None):
        """A new session of the person: (token, max_age); its hash is kept, the sign-in audited."""
        now = time.time()
        token = secrets.token_urlsafe(32)
        hours = self.session_limits()["hours"]
        self.store.session_add(_token_hash(token), name, None, now + hours * 3600)
        self.store.login_set(name, now)         # a small row in the database: sign-in writes no file (ARC-72)
        self.store.audit("signed_in", name, after={"via": via} if via else None, actor=name)
        return token, int(hours * 3600)

    # ============================================================
    # People from the company's directory (GAP-25: oidc.py, scim.py)
    # ============================================================

    def add_external_user(self, name, source, display="", email="", external_id="", disabled=False):
        """A user the company's sign-in or directory brings: no password (they sign in through the company), no
        project rights. ValueError {field: problem}."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError({"name": "2-64 letters, digits, . _ - @"})
        with self._lock:
            users = self._users()
            if not users:
                raise ValueError({"name": "create the first platform administrator first"})
            if name in users:
                raise ValueError({"name": "that user exists"})
            users[name] = {"source": source, "platform_admin": False, "disabled": bool(disabled),
                           "must_change": False, "display": str(display or "")[:80], "email": str(email or "")[:120],
                           "external_id": str(external_id or "")[:200], "created_at": time.time(),
                           "created_by": ACTOR.get(), "last_login": None}
            self._save_users(users)
        self.store.audit("user_created", name, after={"source": source, "email": email or None,
                                                      "disabled": bool(disabled) or None})
        return self.get_user(name)

    def by_email(self, email):
        """Names of the users with this email (any case)."""
        email = str(email or "").strip().lower()
        return [n for n, u in self._users().items() if email and (u.get("email") or "").strip().lower() == email]

    def _company_refused(self, who, why, message):
        known = None
        try:
            known = who if isinstance(who, str) and who in self._users() else None
        except (ValueError, OSError):
            pass
        self._audit_failed("sign_in_failed", known, {"why": why, "via": "oidc"})
        raise AuthError(403, message)

    def _company_match(self, email, verified, subject):
        """The existing user a company sign-in is, or None (a new person): the user linked to that company account
        (subject); else the one user with that email, when the company verified it, never a platform
        administrator unless an administrator allowed the link (company_link). AuthError."""
        users = self._users()
        linked = [n for n, u in users.items() if subject and u.get("company_subject") == subject]
        if linked:
            return linked[0]
        found = self.by_email(email)
        if len(found) > 1:
            self._company_refused(email, "several users have this email",
                                  "more than one user has this email: ask a platform administrator")
        if not found:
            return None
        name, u = found[0], users[found[0]]
        if u.get("company_subject"):
            self._company_refused(name, "linked to another company account",
                                  "this account is linked to another company account: ask a platform administrator")
        if not verified:
            self._company_refused(name, "email not verified",
                                  "the company sign-in has not verified this email address: ask a platform "
                                  "administrator")
        if u.get("platform_admin") and not u.get("company_link"):
            self._company_refused(name, "platform administrator not linked",
                                  "a platform administrator signs in with the company account only once another "
                                  "platform administrator allows it (Administration › Users)")
        return name

    def _company_link(self, name, subject):
        if not subject:
            return
        with self._lock:
            users = self._users()
            if name in users and users[name].get("company_subject") != subject:
                users[name]["company_subject"] = subject
                self._save_users(users)
                linked = True
            else:
                linked = False
        if linked:
            self.store.audit("company_account_linked", name, actor=name)

    def company_code_needed(self, name, u=None):
        """True when a company sign-in of this person must give VALIQE's two-step code too: they set it up and
        no administrator trusts the company sign-in's own second step (auth.oidc_trust_mfa)."""
        u = u if u is not None else self._users().get(name) or {}
        return self.mfa_on() and bool(u.get("mfa")) and not self.settings.get("auth.oidc_trust_mfa")

    def company_sign_in(self, email, display="", directory_groups=None, verified=False, subject=""):
        """A session for the person the company's sign-in vouched for (oidc.py): the user linked to that company
        account, or with that verified email (_company_match), made on the first sign-in; directory groups set
        their membership of the groups that map them. (token, max_age, name); CompanyCodeNeeded when VALIQE's
        two-step code must follow (company_code); AuthError."""
        if not self.enabled():
            raise AuthError(403, "sign-in is not set up yet: create the first platform administrator")
        name = self._company_match(email, verified, subject)
        if name is None and not verified:      # SEC-57: whoever owns an unverified address is not that person
            self._company_refused(email, "email not verified",
                                  "the company sign-in has not verified this email address, so no account is made "
                                  "from it: ask a platform administrator")
        if name is None:
            name = email if NAME.fullmatch(email) else re.sub(r"[^A-Za-z0-9_.\-@]", "_", email)[:64]
            if self._users().get(name):
                raise AuthError(403, f"a user named {name} exists with another email: ask a platform administrator")
            try:
                self.add_external_user(name, "oidc", display=display, email=email)
            except ValueError as exc:
                raise AuthError(403, "this person cannot be added: " + "; ".join(exc.args[0].values()))
        user = self._users().get(name) or {}
        if self._inactive(user):
            self._company_refused(name, self._inactive_why(user), self._inactive_message(user))
        self._company_link(name, subject)
        if self.company_code_needed(name, user):
            ticket, now = secrets.token_urlsafe(32), time.time()
            with self._lock:
                self._company_steps = {k: v for k, v in self._company_steps.items() if now - v["at"] < COMPANY_STEP_S}
                self._company_steps[_token_hash(ticket)] = {"name": name, "groups": directory_groups, "at": now,
                                                           "tries": 0}
            raise CompanyCodeNeeded(ticket)
        return self._company_finish(name, directory_groups)

    def company_step_open(self, ticket):
        """True while a company sign-in waits for this ticket's two-step code."""
        step = self._company_steps.get(_token_hash(ticket or ""))
        return bool(ticket) and bool(step) and time.time() - step["at"] < COMPANY_STEP_S

    def company_code(self, ticket, code):
        """The second step of a company sign-in (company_sign_in raised CompanyCodeNeeded with this ticket): the
        authenticator app's code or a recovery code. (token, max_age, name); AuthError."""
        key = _token_hash(ticket or "")
        with self._lock:
            step = self._company_steps.get(key) if ticket else None
            if step and time.time() - step["at"] >= COMPANY_STEP_S:
                self._company_steps.pop(key, None)
                step = None
        if not step:
            raise AuthError(401, "this sign-in expired: sign in with the company account again")
        name = step["name"]
        gone = self._users().get(name) or {}
        if self._inactive(gone):
            self._company_refused(name, self._inactive_why(gone), self._inactive_message(gone))
        if not code or not self._mfa_accept(name, code):
            with self._lock:
                step["tries"] += 1
                if step["tries"] >= COMPANY_STEP_TRIES:
                    self._company_steps.pop(key, None)
            self._audit_failed("sign_in_failed", name, {"why": "code", "via": "oidc"})
            raise AuthError(401, "wrong code: give the app's current code or a recovery code", {"mfa": "code"})
        with self._lock:
            if self._company_steps.pop(key, None) is None:          # used meanwhile by another request
                raise AuthError(401, "this sign-in expired: sign in with the company account again")
        return self._company_finish(name, step["groups"])

    def _company_finish(self, name, directory_groups):
        if directory_groups is not None and self.groups is not None:
            said = {g.lower() for g in directory_groups}
            mark = ACTOR.set(name)
            try:
                for g in self.groups.list():
                    mapped = {x.lower() for x in g["external"]}
                    if not mapped:
                        continue
                    if mapped & said and name not in g["members"]:
                        self.groups.add_member(g["id"], name)
                    elif not (mapped & said) and name in g["members"]:
                        self.groups.remove_member(g["id"], name)
            finally:
                ACTOR.reset(mark)
        token, max_age = self._start_session(name, via="oidc")
        return token, max_age, name

    def logout(self, token):
        s = self.store.session_get(_token_hash(token or ""))
        if s:
            self.store.session_drop(_token_hash(token))
            self.store.audit("signed_out", s["user"], actor=s["user"])

    def _session(self, token, background=False):
        """The live session of a token (None when missing, expired or idle too long); records the activity."""
        if not token:
            return None
        return self.session_by_key(_token_hash(token), background)

    def session_key(self, cookie_header):
        """The kept key (hash) of the request's session cookie, None without one: what a results link is bound to
        (result_links.py) without holding the session's own token."""
        token = self.token_of(cookie_header)
        return _token_hash(token) if token else None

    def session_by_key(self, key, background=False):
        """The live session kept under key (None when missing, expired or idle too long); records the activity
        unless background."""
        s = self.store.session_get(key)
        now = time.time()
        if not s:
            return None
        idle = self.session_limits()["idle_minutes"] * 60
        if s["expires"] < now or (idle and now - s["last_seen"] > idle):
            self.store.session_drop(key)
            return None
        if not background and now - s["last_seen"] > TOUCH_S:
            self.store.session_update(key, last_seen=now)
        return s

    def set_project(self, token, pid):
        s = self._session(token)
        if s:
            self.store.session_update(_token_hash(token), project=pid)

    @staticmethod
    def token_of(cookie_header):
        for part in str(cookie_header or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    # ============================================================
    # Access
    # ============================================================

    def my_projects(self, name, platform_admin=False):
        """[{id, name, role, roles}] of the projects the person may open: their own role there (role) and their
        groups' roles (roles holds both, own first); a platform administrator: every project."""
        via = self.groups.projects_of(name) if self.groups is not None else {}
        out = []
        for p in self.projects.list():
            own = p["members"].get(name)
            roles = ([own] if own else []) + [r for r in via.get(p["id"], []) if r != own]
            if platform_admin or roles:
                out.append({"id": p["id"], "name": p["name"], "role": own or (roles[0] if roles else None),
                            "roles": roles})
        return out

    def roles_in(self, name, pid):
        """The person's roles in a project: their own and their groups' (none in an archived project)."""
        project = self.projects.get(pid)
        if not project or project.get("archived"):
            return []
        own = project["members"].get(name)
        via = self.groups.roles_of(name, pid) if self.groups is not None else []
        return ([own] if own else []) + [r for r in via if r != own]

    def permissions_of(self, roles):
        perms = set()
        for role in roles or []:
            perms |= self.roles.permissions(role)
        return perms

    def context(self, name, asked=None, session_project=None):
        """The person in a project: {name, display, platform_admin, must_change, project, project_name, role,
        roles, role_name, perms, projects}. project is None when they may open no project (or not the one asked
        for). perms: what their own role and their groups' roles there allow together."""
        u = self._users().get(name)
        if not u or self._inactive(u):
            return None
        admin = bool(u.get("platform_admin"))
        mine = self.my_projects(name, admin)
        ids = [p["id"] for p in mine]
        if asked:
            pid = asked if asked in ids else None
        else:
            pid = session_project if session_project in ids else (ids[0] if ids else None)
        project = next((p for p in mine if p["id"] == pid), None)
        roles = project["roles"] if project else []
        perms = set(PERMISSION_IDS) if admin and project else self.permissions_of(roles)
        names = [(self.roles.get(r) or {}).get("name") or r for r in roles]
        return {"name": name, "display": u.get("display") or "", "platform_admin": admin,
                "must_change": bool(u.get("must_change")), "project": pid,
                "mfa": bool(u.get("mfa")), "mfa_on": self.mfa_on(),
                "must_mfa": self.mfa_required(name, u) and not u.get("mfa"),
                "project_name": project["name"] if project else None,
                "role": project["role"] if project else None, "roles": roles,
                "role_name": " + ".join(names) if names else ("Platform administrator" if admin else None),
                "perms": sorted(perms), "projects": mine, "asked": asked,
                "persona": self._persona_name(pid, name),
                "preferences": self.preferences(name, u)}

    def _persona_name(self, pid, name):
        """The name of the persona the person holds in the project (the side bar leaves out what a persona does not
        use); None: none, or no project."""
        persona = self.projects.persona_of(pid, name) if pid else None
        return persona["name"] if persona else None

    def local_context(self, asked=None):
        """Sign-in off: "local" may do everything; asked, when it names a project, is the request's project."""
        mine = [{"id": p["id"], "name": p["name"], "role": None} for p in self.projects.list()]
        project = next((p for p in mine if p["id"] == asked), None)
        return {"name": "local", "display": "", "platform_admin": True, "must_change": False,
                "project": project["id"] if project else None, "project_name": project["name"] if project else None,
                "role": None, "role_name": None, "perms": list(PERMISSION_IDS), "projects": mine, "asked": asked,
                "local": True}

    def token_context(self, token, project=None):
        """The access token's owner in the token's project with the token's permissions that the owner still holds
        there (GAP-16); None for a token that is unknown, revoked or expired, or whose owner has lost the project.
        project: the project a request names (another project than the token's: None)."""
        row = self.tokens.find(token) if self.tokens is not None else None
        if row is None or (project and project != row["project"]):
            return None
        user = self.context(row["owner"], row["project"])
        if not user or user["project"] != row["project"]:
            return None
        self.tokens.touch(row["id"])
        return {**user, "perms": sorted(set(user["perms"]) & set(row["permissions"])), "platform_admin": False,
                "must_change": False, "must_mfa": False, "token": {"id": row["id"], "name": row["name"]}}

    def _token_user(self, token, asked, need):
        """check() for a request carrying a bearer token and no session: project routes only."""
        if self.tokens is None or not self.tokens.find(token):
            raise AuthError(401, "the access token is not valid: unknown, expired or revoked")
        user = self.token_context(token, asked)
        if user is None:
            if asked and asked != self.tokens.find(token)["project"]:
                raise AuthError(403, "the access token is for another project", {"project": "other"})
            raise AuthError(401, "the access token's owner no longer has access to its project")
        if need in ("signed", "platform"):
            raise AuthError(403, "an access token opens project actions only: sign in for this",
                            {"token": "not here"})
        return user

    def check(self, method, pattern, params, cookie_header, headers=None, client=None):
        """The signed-in person in the request's project ({name, project, perms, ...}); None while sign-in is off.
        AuthError 401 (not signed in) / 403 (not allowed) / 503 (the users document lost or unreadable) otherwise.
        client: the request's own address (None: a call made inside the portal)."""
        headers = headers or {}
        try:
            users = self._users()
        except (ValueError, OSError):
            raise AuthError(503, UNREADABLE, {"users": "unreadable"})
        if not users:
            here = self.from_here(headers, client)
            if self.required():
                if here and (method, pattern) in SETUP_ROUTES:
                    return None
                raise AuthError(503, NO_USERS_LEFT, {"users": "none"})
            if not here:
                raise AuthError(403, OFF_AWAY, {"sign_in": "off"})
            # Sign-in off: open as before on this machine; a project chosen in the header scopes the request.
            return self.local_context(headers.get(PROJECT_HEADER)) if headers.get(PROJECT_HEADER) else None
        need = rule_for(method, pattern)
        s = self._session(self.token_of(cookie_header), background=bool(headers.get(BACKGROUND_HEADER)))
        user = self.context(s["user"], headers.get(PROJECT_HEADER), s["project"]) if s else None
        if need == "open":
            return user
        if user is None and _bearer(headers):
            user = self._token_user(_bearer(headers), headers.get(PROJECT_HEADER), need)
        if user is None:
            raise AuthError(401, "sign in first")
        if need is None:
            raise AuthError(403, f"no permission rule for {method} {pattern}")
        if need == "signed":
            return user
        if user["must_change"]:
            raise AuthError(403, "choose a new password first", {"password": "change"})
        if user.get("must_mfa"):
            raise AuthError(403, "set up two-step sign-in first (your menu › Two-step sign-in)", {"mfa": "setup"})
        if need == "platform":
            if not user["platform_admin"]:
                raise AuthError(403, "only platform administrators may do this")
            return user
        if user["project"] is None:
            if user["asked"]:
                raise AuthError(403, f"you have no access to project {user['asked']}", {"project": "no access"})
            raise AuthError(403, "you are not a member of any project yet: ask a platform administrator",
                            {"project": "none"})
        if need == "member":
            return user
        perms = set(user["perms"])
        if params.get("pid") and params["pid"] != user["project"] and not user["platform_admin"]:
            # an access token holds nothing in another project than its own (GAP-16)
            perms = set() if user.get("token") else self.permissions_of(self.roles_in(user["name"], params["pid"]))
        if need == "job":
            job = self.store.get_job(params.get("job_id") or "")
            need = JOB_PERMS.get(job["kind"], JOB_PERM_DEFAULT) if job else "member"
            if need == "member":
                return user
        if need not in perms:
            raise AuthError(403, f"needs the permission “{permission_label(need)}”", {"permission": need})
        return user
