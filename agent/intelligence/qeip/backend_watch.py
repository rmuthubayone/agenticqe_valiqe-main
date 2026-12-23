"""
A look at the model backends on a timer (GAP-107): the local model server and Claude. A nightly build that finds the
local model gone, or Claude not signed in, fails at 3 am with its cause only in that job's log; this finds out first.

Every `monitor.backend_minutes` (default 10, 0: off) the same two checks the health detail runs are repeated
(qeip/service_health.py: the local model answers; the Claude Code command or an API key is there). Claude is only
looked for, never called, so the look costs no tokens. When a backend's state changes (and the first time it is seen
down) an event is recorded in the feed (backend_down / backend_up) and the alert goes to every project that said yes
to "Model service unavailable" for email, webhook or chat (qeip/alerts.py; nothing is sent by default). The last
state is kept in the database, so a restart does not repeat an alert.

    GET /api/backends     the last look: [{id, name, status, detail, since}]
"""

import json
import time

from qeip import service_health

CHECKS = (("model", service_health._model), ("claude", service_health._claude))
META = "backend_state"
GOOD = "OK"


class BackendWatch:
    def __init__(self, platform):
        self.p = platform
        self.last_run = 0.0
        self.rows = []

    def minutes(self):
        try:
            return max(0, int(self.p.settings.get("monitor.backend_minutes") or 0))
        except (TypeError, ValueError):
            return 0

    def tick(self, now=None):
        """Called often (the scheduler's loop); looks when the interval has passed. Returns the rows or None."""
        now = time.time() if now is None else now
        minutes = self.minutes()
        if not minutes or now - self.last_run < minutes * 60:
            return None
        return self.check(now)

    def _saved(self):
        try:
            value = json.loads(self.p.store.meta_get(META) or "{}")
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    def check(self, now=None):
        now = time.time() if now is None else now
        self.last_run = now
        saved, rows = self._saved(), []
        for cid, fn in CHECKS:
            try:
                c = fn(self.p)
            except Exception as exc:                  # noqa: BLE001 - a look never stops the scheduler
                c = {"id": cid, "name": cid, "status": "WARN", "detail": f"not checked: {type(exc).__name__}"}
            if str(c.get("detail", "")).startswith("not checked"):
                before = saved.get(cid) or {}                 # no answer about it: the last known state stands
                rows.append({**c, "status": before.get("status", c["status"]), "since": before.get("since", now)})
                continue
            before = saved.get(cid)
            up = c["status"] == GOOD
            if before is None or (before["status"] == GOOD) != up:
                since = now
                if before is not None or not up:          # a first look that finds it fine says nothing
                    self._changed(c, up)
            else:
                since = before.get("since", now)
            saved[cid] = {"status": c["status"], "since": since}
            rows.append({**c, "since": since})
        self.p.store.meta_set(META, json.dumps(saved))
        self.rows = rows
        return rows

    def _changed(self, c, up):
        label = c["name"]
        kind = "backend_up" if up else "backend_down"
        text = f"{label} is available again" if up else f"{label} is not available: {c['detail']}"
        self.p.store.event(kind, text, severity="info" if up else "warn", ref={"backend": c["id"]})
        alerts = getattr(self.p, "alerts", None)
        if alerts is not None:
            try:
                alerts.platform_event("backend_down", f"[VALIQE] {text}", [text,
                                      "Builds and agent steps that need it will fail or fall back until it is back."],
                                      {"backend": c["id"], "available": up, "detail": c["detail"]})
            except Exception:                         # noqa: BLE001 - an alert never stops the look
                pass
