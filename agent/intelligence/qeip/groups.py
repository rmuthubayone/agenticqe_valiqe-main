"""
Groups (GAP-25): people who share roles. A group has members and a role per project; in a project a person may do
what their own role there and the roles of their groups allow together (auth.py). A platform administrator turns
this on (Platform settings › Sign-in › Groups give rights, auth.groups); while it is off groups are kept, and
filled by directory sync, but give no rights.

the "groups" document in the database (before ARC-50 data/groups.json):
    {"<id>": {"name", "description", "members": [user], "roles": {project id: role id},
              "external": [group name], "external_id", "created_at", "created_by"}}
external: the company directory's group names whose people join this group at a company sign-in (oidc.py);
external_id: the directory's id of a group it keeps here (SCIM, scim.py).

Every change is audited: group_created, group_changed, group_deleted, group_member_added, group_member_removed,
group_role_set, group_role_removed.

Usage:
    groups = Groups(paths, store, roles, projects, settings)
    gid = groups.create("Testers")["id"]
    groups.add_member(gid, "ann"); groups.set_role(gid, "default", "executor")
    groups.roles_of("ann", "default")            # ["executor"] while auth.groups is on
"""

import re
import threading
import time

from qeip.store import StateDoc
from qeip.name_words import words

NAME_LEN = (2, 60)
MAX_EXTERNAL = 50


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")[:40] or "group"


class Groups:
    def __init__(self, paths, store, roles, projects, settings=None):
        self.store, self.roles, self.projects, self.settings = store, roles, projects, settings
        self.doc = StateDoc(store, "groups")      # ARC-50; was data/groups.json
        self._lock = threading.RLock()

    def enabled(self):
        return bool(self.settings.get("auth.groups")) if self.settings is not None else True

    def _all(self):
        try:
            data = self.doc.read()
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _shown(gid, g):
        return {"id": gid, "name": g.get("name", gid), "description": g.get("description", ""),
                "members": sorted(g.get("members") or []), "roles": dict(g.get("roles") or {}),
                "external": list(g.get("external") or []), "external_id": g.get("external_id") or "",
                "created_at": g.get("created_at"), "created_by": g.get("created_by")}

    def list(self):
        return [self._shown(gid, g) for gid, g in sorted(self._all().items(), key=lambda kv: kv[1]["name"].lower())]

    def get(self, gid):
        g = self._all().get(gid)
        return self._shown(gid, g) if g else None

    def find(self, name=None, external_id=None):
        """The group of that name (any case) or directory id; None."""
        for gid, g in self._all().items():
            if name is not None and str(g.get("name", "")).lower() == str(name).lower():
                return self._shown(gid, g)
            if external_id and g.get("external_id") == external_id:
                return self._shown(gid, g)
        return None

    # ---------------- what people get ----------------

    def of_user(self, user):
        """The groups the person is in (whether or not groups give rights now)."""
        return [self._shown(gid, g) for gid, g in sorted(self._all().items()) if user in (g.get("members") or [])]

    def projects_of(self, user):
        """{project id: [role ids]} the person's groups give (nothing while groups are off)."""
        if not self.enabled():
            return {}
        out = {}
        for g in self.of_user(user):
            for pid, role in g["roles"].items():
                if self.roles.exists(role) and role not in out.setdefault(pid, []):
                    out[pid].append(role)
        return out

    def roles_of(self, user, pid):
        return self.projects_of(user).get(pid, [])

    def role_in_use(self, role_id):
        return sum(1 for g in self._all().values() for r in (g.get("roles") or {}).values() if r == role_id)

    # ---------------- changes ----------------

    def _check(self, name, own=None, groups=None):
        name = str(name or "").strip()
        if not NAME_LEN[0] <= len(name) <= NAME_LEN[1]:
            raise ValueError({"name": f"{NAME_LEN[0]}-{NAME_LEN[1]} characters"})
        for gid, g in (groups or {}).items():
            if gid != own and str(g.get("name", "")).lower() == name.lower():
                raise ValueError({"name": "a group of that name exists"})
        return name

    @staticmethod
    def _external(value):
        items = value if isinstance(value, list) else re.split(r"[,;\n]+", str(value or ""))
        out = []
        for item in (str(i).strip()[:200] for i in items):
            if item and item not in out:
                out.append(item)
        if len(out) > MAX_EXTERNAL:
            raise ValueError({"external": f"at most {MAX_EXTERNAL} directory groups"})
        return out

    def create(self, name, description="", external=None, external_id="", members=()):
        from qeip.auth import ACTOR
        with self._lock:
            groups = self._all()
            name = self._check(name, groups=groups)
            gid = words().with_word(_slug(name), lambda c: c in groups, sep="_")   # names differ in case or punctuation only: the id takes a word
            groups[gid] = {"name": name, "description": str(description or "")[:300],
                           "members": sorted({str(m) for m in members}), "roles": {},
                           "external": self._external(external), "external_id": str(external_id or "")[:200],
                           "created_at": time.time(), "created_by": ACTOR.get()}
            self.doc.write(groups)
        self.store.audit("group_created", gid, after={k: v for k, v in groups[gid].items()
                                                      if k not in ("created_at", "created_by") and v})
        return self.get(gid)

    def _change(self, gid, fn, action, target=None):
        with self._lock:
            groups = self._all()
            if gid not in groups:
                raise KeyError(gid)
            g = groups[gid]
            before = {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
                      for k, v in g.items()}
            fn(g, groups)
            self.doc.write(groups)
        changed = {k: g.get(k) for k in g if g.get(k) != before.get(k)}
        if changed:
            self.store.audit(action, target or gid, before={k: before.get(k) for k in changed}, after=changed)
        return self.get(gid)

    def update(self, gid, name=None, description=None, external=None, external_id=None):
        def change(g, groups):
            if name is not None:
                g["name"] = self._check(name, own=gid, groups=groups)
            if description is not None:
                g["description"] = str(description)[:300]
            if external is not None:
                g["external"] = self._external(external)
            if external_id is not None:
                g["external_id"] = str(external_id)[:200]
        return self._change(gid, change, "group_changed")

    def set_members(self, gid, members):
        """The group's members are these (the audit names who joined and who left)."""
        wanted = sorted({str(m) for m in members or []})
        with self._lock:
            now = set(self.get(gid)["members"]) if self.get(gid) else None
            if now is None:
                raise KeyError(gid)
            for user in sorted(set(wanted) - now):
                self.add_member(gid, user)
            for user in sorted(now - set(wanted)):
                self.remove_member(gid, user)
        return self.get(gid)

    def add_member(self, gid, user):
        def change(g, groups):
            g["members"] = sorted(set(g.get("members") or []) | {str(user)})
        return self._change(gid, change, "group_member_added", f"{gid}/{user}")

    def remove_member(self, gid, user):
        def change(g, groups):
            g["members"] = [m for m in g.get("members") or [] if m != user]
        return self._change(gid, change, "group_member_removed", f"{gid}/{user}")

    def set_role(self, gid, pid, role):
        problems = {}
        if not self.roles.exists(role):
            problems["role"] = "choose a role"
        if not self.projects.get(pid):
            problems["project"] = "choose a project"
        if problems:
            raise ValueError(problems)

        def change(g, groups):
            g["roles"] = {**(g.get("roles") or {}), pid: role}
        return self._change(gid, change, "group_role_set", f"{gid}/{pid}")

    def remove_role(self, gid, pid):
        def change(g, groups):
            g["roles"] = {k: v for k, v in (g.get("roles") or {}).items() if k != pid}
        return self._change(gid, change, "group_role_removed", f"{gid}/{pid}")

    def delete(self, gid):
        with self._lock:
            groups = self._all()
            if gid not in groups:
                raise KeyError(gid)
            gone = groups.pop(gid)
            self.doc.write(groups)
        self.store.audit("group_deleted", gid, before={"name": gone.get("name"), "members": gone.get("members"),
                                                       "roles": gone.get("roles")})

    def remove_user(self, user):
        """A deleted user leaves every group."""
        for g in self.of_user(user):
            self.remove_member(g["id"], user)
