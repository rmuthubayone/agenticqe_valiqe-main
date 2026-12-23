"""
Access tokens (GAP-16): how a CI pipeline (any build server) uses the API without a person's password.

A signed-in person makes a token for one project, with the permissions they choose from their own there (never
more), a name and an expiry (1 to MAX_DAYS days). The token is shown once; only its SHA-256 is kept, in
the "access_tokens" document in the database (before ARC-50 data/access_tokens.secrets.json), out of every export. Each token keeps when it was last used; its
owner, or a platform administrator, revokes it. Making and revoking are audited.

A request with "Authorization: Bearer <token>" is the token's owner in the token's project, with the token's
permissions that the owner still holds there (auth.Auth.token_context): a person who lost a role, or was disabled,
takes their tokens' rights with them. A token opens project routes only - never the person's own account, other
tokens, or the platform screens - and only the API (it is not a sign-in for the pages).

A permission VALIQE gained after a token was made (permissions.ADDED; a token keeps the permission catalog it was
made under, "catalog", 1 for tokens older than that field) is one its owner could not give it then: the tokens
screen marks it while the owner holds it in the token's project, and the owner adds it to the live token (add,
audited) without making a new one - never one they do not hold, never one the catalog had when it was made (GAP-42).

Usage:
    tokens = AccessTokens(paths.data, store)
    token, row = tokens.create("ann", "default", ["exec.run", "exec.view"], "nightly ci", days=90,
                               allowed={"exec.run", "exec.view"})
    tokens.find(token)        # the live row, else None (expired, revoked or unknown); tokens.touch(row["id"])
    tokens.list(owner="ann"); tokens.revoke(row["id"])
    tokens.could_add(row, allowed); tokens.add(row["id"], "ann", ["exec.logs"], allowed)     # GAP-42
"""

import hashlib
import hmac
import re
import secrets
import threading
import time
from pathlib import Path

from qeip.store import StateConflict, StateDoc
from qeip.permissions import ADDED, CATALOG, SPLIT

PREFIX = "vqe_"
MAX_DAYS = 365
DEFAULT_DAYS = 90
NAME = re.compile(r"^[^\x00-\x1f<>]{1,80}$")
TOUCH_S = 60                 # last_used is written at most this often per token
PUBLIC = ("id", "name", "owner", "project", "permissions", "created_at", "expires_at", "last_used", "revoked_at",
          "revoked_by")


def _hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def looks_like(token):
    """A bearer value that is an access token (the other bearer tokens - a deploy webhook's, a directory's - are not)."""
    return isinstance(token, str) and token.startswith(PREFIX)


class AccessTokens:
    FILE = "access_tokens.secrets.json"      # before ARC-50 the tokens were kept here

    def __init__(self, data_dir, store):
        self.file = Path(data_dir) / self.FILE
        self.doc = StateDoc(store, "access_tokens")      # the database document (ARC-50)
        self._lock = threading.Lock()

    def _all(self):
        data = self.doc.read()
        return data if isinstance(data, dict) else {}

    @staticmethod
    def public(row, now=None):
        now = now or time.time()
        out = {k: row.get(k) for k in PUBLIC}
        out["state"] = "revoked" if row.get("revoked_at") else ("expired" if row["expires_at"] <= now else "active")
        return out

    def create(self, owner, project, permissions, name, days=DEFAULT_DAYS, allowed=()):
        """A new token: (the token, shown once; its public row). ValueError {field: why} for a bad name, expiry
        or permission, or one the owner does not hold there (allowed)."""
        name = str(name or "").strip()
        if not NAME.match(name):
            raise ValueError({"name": "a name of 1 to 80 characters, so you know which pipeline uses it"})
        try:
            days = int(days if days not in (None, "") else DEFAULT_DAYS)
        except (TypeError, ValueError):
            raise ValueError({"days": "a number of days"})
        if not 1 <= days <= MAX_DAYS:
            raise ValueError({"days": f"from 1 to {MAX_DAYS} days"})
        perms = sorted({str(x) for x in permissions}) if isinstance(permissions, list) else []
        if not perms:
            raise ValueError({"permissions": "choose what the token may do"})
        beyond = [x for x in perms if x not in set(allowed)]
        if beyond:
            raise ValueError({"permissions": f"you do not hold these in that project: {', '.join(beyond)}"})
        token = PREFIX + secrets.token_urlsafe(32)
        now = time.time()
        row = {"id": secrets.token_hex(6), "name": name, "owner": owner, "project": project, "permissions": perms,
               "hash": _hash(token), "created_at": now, "expires_at": now + days * 86400, "last_used": None,
               "revoked_at": None, "revoked_by": None, "catalog": CATALOG}
        with self._lock:
            data = self._all()
            data[row["id"]] = row
            self.doc.write(data)
        return token, self.public(row, now)

    def list(self, owner=None):
        """Public rows, newest first: the owner's, or every token (owner None)."""
        now = time.time()
        rows = [r for r in self._all().values() if owner is None or r.get("owner") == owner]
        return [self.public(r, now) for r in sorted(rows, key=lambda r: r["created_at"], reverse=True)]

    def get(self, tid):
        row = self._all().get(tid)
        return self.public(row) if row else None

    def raw(self, tid):
        """The token's row without its hash (its catalog too), or None."""
        row = self._all().get(tid)
        return {k: v for k, v in row.items() if k != "hash"} if row else None

    def revoke(self, tid, by):
        """Revokes the token (KeyError: none such); its public row. Revoking twice keeps the first."""
        with self._lock:
            data = self._all()
            row = data.get(tid)
            if row is None:
                raise KeyError(tid)
            if not row.get("revoked_at"):
                row.update(revoked_at=time.time(), revoked_by=by)
                self.doc.write(data)
        return self.public(row)

    @staticmethod
    def could_add(row, allowed):
        """The permissions added to VALIQE since the token was made that it lacks and its owner holds now (allowed:
        the owner's permissions in the token's project), in catalog order; [] for a token not active."""
        if row is None or row.get("revoked_at") or row["expires_at"] <= time.time():
            return []
        made = int(row.get("catalog") or 1)
        held, allowed = set(row.get("permissions") or ()), set(allowed or ())
        return [perm for catalog, added in sorted(ADDED.items()) if catalog > made
                for perm, part_of in added.items() if perm not in held and perm in allowed
                and (perm not in SPLIT or held & set(part_of))]

    def add(self, tid, owner, permissions, allowed):
        """Adds to the owner's active token permissions could_add offers (GAP-42): (its public row, the ones
        added). KeyError: no such token of the owner's; ValueError {field: why}: not active, nothing chosen, or one
        that is not on offer (the owner does not hold it, or the token could have had it when it was made)."""
        wanted = sorted({str(x) for x in permissions}) if isinstance(permissions, list) else []
        with self._lock:
            data = self._all()
            row = data.get(tid)
            if row is None or row.get("owner") != owner:
                raise KeyError(tid)
            if row.get("revoked_at") or row["expires_at"] <= time.time():
                raise ValueError({"token": "the token is revoked or expired: make a new one"})
            offer = self.could_add(row, allowed)
            if not wanted:
                raise ValueError({"permissions": "choose the permissions to add"})
            beyond = [x for x in wanted if x not in offer]
            if beyond:
                raise ValueError({"permissions": "only a permission added since the token was made, that you hold "
                                                 f"in its project: not {', '.join(beyond)}"})
            row["permissions"] = sorted(set(row["permissions"]) | set(wanted))
            self.doc.write(data)
        return self.public(row), wanted

    def find(self, token):
        """The live row of a token (never its hash out of here), else None: unknown, revoked or expired."""
        if not looks_like(token):
            return None
        digest = _hash(token)
        now = time.time()
        for row in self._all().values():
            if hmac.compare_digest(row.get("hash", ""), digest):
                if row.get("revoked_at") or row["expires_at"] <= now:
                    return None
                return {k: v for k, v in row.items() if k != "hash"}
        return None

    def touch(self, tid):
        """Records a use (at most every TOUCH_S)."""
        now = time.time()
        with self._lock:
            data = self._all()
            row = data.get(tid)
            if row and now - (row.get("last_used") or 0) > TOUCH_S:
                row["last_used"] = now
                try:
                    self.doc.write(data)
                except StateConflict:        # another writer changed the tokens: the next use records it
                    pass
