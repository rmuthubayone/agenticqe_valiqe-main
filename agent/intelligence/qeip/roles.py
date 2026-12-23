"""
Roles: named sets of project permissions (permissions.py).

The ready-made roles (Project admin, Test engineer, Executor, Viewer) come
from permissions.BUILTIN_ROLES and cannot be changed or deleted; copy one to
make a custom role. Custom roles are kept in the database (the "roles" document; before ARC-50 data/roles.json):
    {"<id>": {"name", "description", "permissions": [...], "created_at", "created_by"}}
A role still held by a member of some project cannot be deleted.

Usage:
    roles = Roles(paths, store)
    roles.create("Scenario author", "", ["asb.view", "asb.scenario", "asb.run"])
    roles.permissions("scenario_author")       # set of permission ids
"""

import re
import threading
import time

from qeip.store import StateDoc
from qeip.name_words import words
from qeip.permissions import ADDED, BUILTIN_ROLES, CATALOG, PERMISSION_IDS


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")[:40]


class Roles:
    def __init__(self, paths, store):
        self.store = store
        self.doc = StateDoc(store, "roles")      # the custom roles (ARC-50; was data/roles.json)
        self._lock = threading.Lock()

    def _custom(self):
        return self.doc.read()

    @staticmethod
    def _caught_up(role):
        """A custom role saved before permissions were added (permissions.ADDED) holds each one that came with a
        permission it holds, as saved roles did before; a role saved since holds what it was given."""
        perms = list(role.get("permissions") or [])
        for catalog, added in sorted(ADDED.items()):
            if int(role.get("catalog") or 1) >= catalog:
                continue
            for perm, implied in added.items():
                if perm not in perms and any(p in perms for p in implied):
                    perms.append(perm)
        return {**role, "permissions": [p for p in PERMISSION_IDS if p in perms]}

    def get(self, role_id):
        if role_id in BUILTIN_ROLES:
            return {"id": role_id, "builtin": True, **BUILTIN_ROLES[role_id]}
        role = self._custom().get(role_id)
        return {"id": role_id, "builtin": False, **self._caught_up(role)} if role else None

    def list(self):
        out = [self.get(r) for r in BUILTIN_ROLES]
        out += [{"id": r, "builtin": False, **self._caught_up(v)} for r, v in sorted(self._custom().items(), key=lambda kv: kv[1]["name"].lower())]
        return out

    def exists(self, role_id):
        return self.get(role_id) is not None

    def permissions(self, role_id):
        role = self.get(role_id)
        return set(role["permissions"]) & set(PERMISSION_IDS) if role else set()

    # ---------------- changes ----------------

    def _check(self, name, permissions, own_id=None):
        errors = {}
        name = str(name or "").strip()
        if not 2 <= len(name) <= 60:
            errors["name"] = "2-60 characters"
        elif any(r["name"].lower() == name.lower() and r["id"] != own_id for r in self.list()):
            errors["name"] = "a role with that name exists"
        if not isinstance(permissions, list) or any(p not in PERMISSION_IDS for p in permissions):
            errors["permissions"] = "choose from the permission list"
        if errors:
            raise ValueError(errors)
        return name

    def create(self, name, description, permissions):
        name = self._check(name, permissions)
        with self._lock:
            custom = self._custom()
            role_id = words().with_word(_slug(name) or "role", lambda c: c in custom or c in BUILTIN_ROLES, sep="_")
            custom[role_id] = {"name": name, "description": str(description or "")[:300],
                               "permissions": [p for p in PERMISSION_IDS if p in permissions],
                               "created_at": time.time(), "catalog": CATALOG}
            self.doc.write(custom)
        self.store.audit("role_created", role_id, after=custom[role_id])
        return self.get(role_id)

    def update(self, role_id, name=None, description=None, permissions=None):
        if role_id in BUILTIN_ROLES:
            raise ValueError({"role": "a ready-made role cannot be changed: copy it"})
        with self._lock:
            custom = self._custom()
            if role_id not in custom:
                raise KeyError(role_id)
            before = dict(custom[role_id])
            role = custom[role_id] = self._caught_up(custom[role_id])
            name = self._check(role["name"] if name is None else name,
                               role["permissions"] if permissions is None else permissions, own_id=role_id)
            role["name"] = name
            if description is not None:
                role["description"] = str(description)[:300]
            if permissions is not None:
                role["permissions"] = [p for p in PERMISSION_IDS if p in permissions]
            role["catalog"] = CATALOG
            self.doc.write(custom)
        self.store.audit("role_changed", role_id, before=before, after=role)
        return self.get(role_id)

    def delete(self, role_id, in_use):
        """in_use: how many memberships hold the role (projects.py)."""
        if role_id in BUILTIN_ROLES:
            raise ValueError({"role": "a ready-made role cannot be deleted"})
        if in_use:
            raise ValueError({"role": f"{in_use} member(s) hold this role: give them another role first"})
        with self._lock:
            custom = self._custom()
            if role_id not in custom:
                raise KeyError(role_id)
            before = custom.pop(role_id)
            self.doc.write(custom)
        self.store.audit("role_deleted", role_id, before=before)
