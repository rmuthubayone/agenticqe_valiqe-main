"""
Usage and quotas per project (GAP-24): what each project's model calls cost, and a monthly limit.

The ledger keeps one model_calls row per agent per test per job (build) and per triage question. Their jobs say
which project they belong to. This module reads them, nothing is sampled or guessed:

    usage(project, days)   model calls, tokens in and out, seconds and the estimated cost - local model and Claude
                           apart - by day and by stage; calls without a token count are listed, never guessed
    status(project)        this month against the project's limits (Claude's calls and tokens only: the local model is free): ok, warning, reached, lifted
    check(kind, project)   raises QuotaReached for a job that asks the model once a limit is reached, when the job's
                           estimated use (the median of the project's recent finished jobs of its kind, per test)
                           does not fit what is left of the month, or while Claude's plan limit, which a job has
                           reported, holds and the job's routing needs Claude (DEC-33 follow-up). Checked once, before
                           a job starts: never per model call. A run or a scenario run that would heal is not
                           refused: it goes ahead without healing (QuotaReached.off_reason is the page's note)
    set_quota / lift       a platform administrator's (lift: also a project administrator's own project, when the
                           setting usage.project_admins_lift allows); a lifted limit stays lifted until the month ends

Prices are Platform settings (usage.prices): "name=in/out" in US dollars per million tokens, a row's model name
containing name; the longest name wins. A row with a cost of its own keeps it. Claude without a price is unpriced
(counted, no cost). The local model costs nothing unless a price is listed for it.
Limits are Platform settings (usage.default_calls, usage.default_tokens: 0 none, usage.warn_percent) and a
project's own (set_quota), kept with the lifts in data/usage.json.

Usage:
    Usage(settings, store, projects).usage("alpha", days=30); .status("alpha"); .check("build", "alpha")
"""

import re
import statistics
import time

from qeip.config import read_json, update_json
from qeip.db import at_least

MODEL_KINDS = ("build", "triage", "api_cases", "learning")  # what always asks the model: refused once a limit is reached (a run that heals
                                   # with a model says so: check(uses_model=True); GAP-56)
BACKENDS = ("local", "claude")
ROW_LIMIT = 200000
CLAUDE_HINTS = ("claude", "sonnet", "opus", "haiku")


QUOTA_OFF = "the project's model limit is reached"      # why a run that would heal goes ahead without healing
ESTIMATE_JOBS = 20      # the recent finished jobs of a kind whose use an estimate is taken from
ESTIMATE_MIN = 3        # fewer than this many with a recorded use: no estimate, only the limit-reached check
CLAUDE_NOUN = {"build": "build", "triage": "question"}      # what the plan-limit message calls a job; others: "job"
HISTORY_KINDS = ("build", "api_cases", "learning")          # the kinds with finished jobs to estimate from (triage: none)


class QuotaReached(ValueError):
    """The project's monthly limit is reached: the job is refused (an administrator can lift the limit)."""

    def __init__(self, project, text, off_reason=QUOTA_OFF):
        super().__init__({"quota": text})
        self.project = project
        self.off_reason = off_reason        # what a run that goes ahead without healing says (the page's note)


def month_of(at):
    return time.strftime("%Y-%m", time.localtime(at))


def month_start(at):
    t = time.localtime(at)
    return time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))


# Claude's prompt cache is priced against the input price: a read costs a tenth, a write a quarter more.
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25


def parse_prices(text):
    """'sonnet=3/15; opus=15/75' -> {name: (in, out)}; a part that is not name=in/out is left out."""
    out = {}
    for part in re.split(r"[;,\n]+", str(text or "")):
        m = re.fullmatch(r"\s*([^=\s][^=]*?)\s*=\s*([\d.]+)\s*/\s*([\d.]+)\s*", part)
        if m:
            out[m.group(1).lower()] = (float(m.group(2)), float(m.group(3)))
    return out


def backend_of(row):
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    if detail.get("backend") in BACKENDS:
        return detail["backend"]
    name = f"{row.get('model') or ''} {row.get('agent') or ''}".lower()
    return "claude" if any(h in name for h in CLAUDE_HINTS) else "local"


def usage_rows(ledger_rows):
    """The ledger's model_calls rows as usage rows: stage, model, backend, calls, failed calls, seconds, tokens
    (None: not counted), cache tokens, cost. The one reading of the ledger: the Usage screen and the Build trend
    both take their figures through it. "recorded": the row holds a build's recorded usage (calls, failed calls,
    tokens, seconds of each call's own log line); older rows were made from stage metadata and cannot be trusted
    for failed calls."""
    out = []
    for r in ledger_rows:
        detail = r.get("detail") if isinstance(r.get("detail"), dict) else {}
        p, o = detail.get("prompt_tokens"), detail.get("output_tokens")
        known = isinstance(p, (int, float)) or isinstance(o, (int, float))
        cost = detail.get("cost_usd")
        cache = tuple(int(detail.get(k)) if isinstance(detail.get(k), (int, float)) else 0
                      for k in ("cache_read_tokens", "cache_write_tokens"))
        out.append({"at": r["recorded_at"], "job": r.get("job_id"), "stage": r.get("agent") or "?",
                    "model": r.get("model") or "", "backend": backend_of(r), "calls": int(r.get("calls") or 0),
                    "failed": int(r.get("failed_calls") or 0), "recorded": bool(detail.get("recorded")),
                    "seconds": float(r.get("seconds") or 0),
                    "tokens": (int(p or 0), int(o or 0)) if known else None, "cache": cache,
                    "cost_usd": cost if isinstance(cost, (int, float)) else None})
    return out


def _blank():
    return {"calls": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0, "cost": 0.0,
            "unpriced_calls": 0, "calls_without_tokens": 0}


def _add(total, row, cost):
    total["calls"] += row["calls"]
    total["failed"] += row.get("failed") or 0
    total["seconds"] += row["seconds"]
    if row["tokens"] is None:
        total["calls_without_tokens"] += row["calls"]
    else:
        total["prompt_tokens"] += row["tokens"][0]
        total["output_tokens"] += row["tokens"][1]
    if cost is None:
        total["unpriced_calls"] += row["calls"]
    else:
        total["cost"] += cost


def _round(total):
    total["seconds"] = round(total["seconds"], 1)
    total["cost"] = round(total["cost"], 4)
    total["tokens"] = total["prompt_tokens"] + total["output_tokens"]
    return total


class Usage:
    FILE = "usage.json"

    def __init__(self, settings, store, projects=None):
        self.settings, self.store, self.projects = settings, store, projects
        self.file = settings.paths.data / self.FILE
        self.live_hook = None       # (project) -> rows of the builds running now, not yet in the ledger (NEW-26)
        self.claude_waits_hook = None    # () -> [{message, until, since}] of the jobs now waiting for Claude's plan reset
        self.needs_claude_hook = None    # (kind) -> whether the model routing sends the kind's activities to Claude

    # ---------------- the rows ----------------

    def _rows(self, project, since=None):
        where = {"recorded_at": at_least(since)} if since else None
        out = usage_rows(self.store.job_rows("model_calls", project, where, order="id", limit=ROW_LIMIT))
        if self.live_hook:
            try:
                out += [r for r in self.live_hook(project) if since is None or r["at"] >= since]
            except Exception:           # a broken look at running builds never hides the ledger
                pass
        return out

    def prices(self):
        return parse_prices(self.settings.get("usage.prices"))

    @staticmethod
    def _cost(row, prices):
        if row["cost_usd"] is not None:
            return float(row["cost_usd"])
        name = row["model"].lower()
        hit = max((k for k in prices if k in name), key=len, default=None)
        if hit is None:
            return 0.0 if row["backend"] == "local" else None
        if row["tokens"] is None:
            return None
        p, o = row["tokens"]
        read, write = (row.get("cache") or (0, 0))
        fresh = max(p - read - write, 0)          # prompt tokens the cache did not serve or store (BUG-90)
        priced_in = fresh + read * CACHE_READ_FACTOR + write * CACHE_WRITE_FACTOR
        return (priced_in * prices[hit][0] + o * prices[hit][1]) / 1e6

    # ---------------- the view ----------------

    def usage(self, project, days=30, now=None):
        now = now or time.time()
        prices = self.prices()
        rows = self._rows(project, now - days * 86400 if days else None)
        total = {b: _blank() for b in BACKENDS}
        by_day, by_stage = {}, {}
        for r in rows:
            cost = self._cost(r, prices)
            _add(total[r["backend"]], r, cost)
            day = by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(r["at"])), {b: _blank() for b in BACKENDS})
            _add(day[r["backend"]], r, cost)
            _add(by_stage.setdefault((r["stage"], r["backend"]), _blank()), r, cost)
        everything = _blank()
        for b in BACKENDS:
            for k in everything:
                everything[k] += total[b][k]
        return {"project": project, "days": days,
                "total": {**{b: _round(total[b]) for b in BACKENDS}, "all": _round(everything)},
                "by_day": [{"day": d, **{b: _round(v[b]) for b in BACKENDS}} for d, v in sorted(by_day.items())],
                "by_stage": [{"stage": s, "backend": b, **_round(v)} for (s, b), v in sorted(by_stage.items())],
                "prices": {k: {"in": v[0], "out": v[1]} for k, v in sorted(prices.items())},
                "quota": self.status(project, now)}

    # ---------------- limits ----------------

    def _state(self):
        data = read_json(self.file, {}) or {}
        return data if isinstance(data, dict) else {}

    def limits(self, project):
        own = (self._state().get("quotas") or {}).get(project) or {}
        out = {}
        for key, setting in (("calls", "usage.default_calls"), ("tokens", "usage.default_tokens")):
            value = own.get(key) if own.get(key) is not None else self.settings.get(setting)
            out[key] = int(value) if value else 0
        warn = own.get("warn_percent") if own.get("warn_percent") is not None else self.settings.get("usage.warn_percent")
        out["warn_percent"] = int(warn or 80)
        out["own"] = sorted(k for k in ("calls", "tokens", "warn_percent") if own.get(k) is not None)
        return out

    def status(self, project, now=None):
        now = now or time.time()
        limits = self.limits(project)
        used = {"calls": 0, "tokens": 0}
        for r in self._rows(project, month_start(now)):
            if r["backend"] != "claude":        # owner, 29 Nov: a limit counts Claude only; the local model is free
                continue
            used["calls"] += r["calls"]
            used["tokens"] += sum(r["tokens"]) if r["tokens"] else 0
        lifted = (self._state().get("lifted") or {}).get(project)
        lifted = lifted if lifted and lifted.get("month") == month_of(now) else None
        parts, state = [], "ok"
        for key in ("calls", "tokens"):
            if not limits[key]:
                continue
            pct = round(100.0 * used[key] / limits[key], 1)
            level = "reached" if used[key] >= limits[key] else "warning" if pct >= limits["warn_percent"] else "ok"
            parts.append({"measure": key, "used": used[key], "limit": limits[key], "percent": pct, "state": level})
            if level == "reached" or (level == "warning" and state == "ok"):
                state = level
        return {"month": month_of(now), "limits": limits, "used": used, "measures": parts, "state": state,
                "lifted": lifted, "refused": state == "reached" and not lifted}

    @staticmethod
    def _text(project, status):
        hit = [m for m in status["measures"] if m["state"] == "reached"] or status["measures"]
        said = ", ".join(f"{m['used']} of {m['limit']} {m['measure']}" for m in hit)
        return (f"this month's model use of project {project} is at its limit ({said}); "
                f"an administrator can lift the limit")

    def check(self, kind, project, now=None, uses_model=False, units=1):
        """QuotaReached for a job or question that asks the model (a build, a triage question, a run or scenario
        that calls one: uses_model) when, in this order: the project's limit is reached (and not lifted); the job's
        estimated use (units tests of its kind) does not fit what is left of the month; Claude's plan limit holds and
        the job needs Claude. The one decision every job start goes through; a project reaching its warning share, or
        its limit, is told once a month to the events. The returned status holds "estimate" for a job of a kind with
        history: {"possible": False} when there were too few earlier jobs."""
        project = project or "default"
        status = self.status(project, now)
        self._notify(project, status)
        if not (uses_model or kind in MODEL_KINDS):
            return status
        noun = CLAUDE_NOUN.get(kind, "job")
        estimate = None
        limited = any(status["limits"][k] for k in ("calls", "tokens"))
        if kind in HISTORY_KINDS and limited and not status["refused"] and not status["lifted"]:
            estimate = status["estimate"] = self.estimate(kind, project, units() if callable(units) else units)
            for m in status["measures"]:
                need, left = (estimate.get(m["measure"]) or 0), m["limit"] - m["used"]
                if estimate["possible"] and need > left:
                    raise QuotaReached(project, f"Not enough model use left for this {noun}: about {need} {m['measure']} "
                                                f"needed, {max(left, 0)} left this month (limit {m['limit']}). "
                                                "An administrator can lift the limit.")
        if status["refused"]:
            raise QuotaReached(project, self._text(project, status))
        held = self.claude_limit(now)               # the cheap look first: the routing is only read when a limit holds
        if held and self.needs_claude(kind, uses_model):
            reason, advice = self._claude_text(held, now)
            raise QuotaReached(project, f"{reason} The {noun} can start after that. {advice}", off_reason=reason)
        return status

    # ---------------- the estimate ----------------

    def estimate(self, kind, project, units=1):
        """What a job of this kind with units tests (build) will use, from the project's recent finished jobs of the
        kind: the median per test of Claude's calls and tokens (in plus out: the limits' own measure; the local model
        is free and never counts, so a job that used only it needs nothing from the limit) times units, rounded up. {"possible": False, "jobs": n} when fewer than
        ESTIMATE_MIN jobs have a recorded use."""
        jobs = self.store.list_jobs(kind=kind, status="DONE", limit=ESTIMATE_JOBS, project=project)
        sizes = {j["id"]: (len((j.get("summary") or {}).get("tests") or []) if kind == "build" else 1) for j in jobs}
        sizes = {i: n for i, n in sizes.items() if n}
        rows = self.store.job_rows("model_calls", project, {"job_id": list(sizes)}, order="id", limit=ROW_LIMIT) if sizes else []
        per = {r["job_id"]: {"calls": 0, "tokens": 0} for r in rows if r["job_id"] in sizes}     # a job with rows, even local only
        for r in usage_rows(rows):
            if r["job"] in sizes and r["backend"] == "claude":      # the limits' own measure: Claude only
                one = per[r["job"]]
                one["calls"] += r["calls"]
                one["tokens"] += sum(r["tokens"]) if r["tokens"] else 0
        if len(per) < ESTIMATE_MIN:
            return {"possible": False, "jobs": len(per),
                    "note": f"too few earlier {CLAUDE_NOUN.get(kind, 'job')}s to estimate how much this one needs"}
        out = {"possible": True, "jobs": len(per), "units": units}
        for key in ("calls", "tokens"):
            out[key] = int(-(-statistics.median(v[key] / sizes[i] for i, v in per.items()) * units // 1))
        return out

    # ---------------- Claude's own plan limit ----------------

    def claude_limit(self, now=None):
        """{"message", "since", "until", "guess"} while Claude's plan limit, which a job reported (DEC-04: the pipeline
        writes claude_limit.json / claude_limit_hit.json in the job's folder, ModelRouting reads them:
        claude_waits_hook), still holds: remembered here, by this one writer, for the whole platform until its reset
        time (the job folder may go). None otherwise. Claude cannot be asked for the balance in
        advance: only a limit already reported is known."""
        now = now or time.time()
        found = max(self.claude_waits_hook() if self.claude_waits_hook else [], key=lambda w: w["until"], default=None)
        if found:
            self.remember_claude_limit(found)
        held = self._state().get("claude_limit")
        return held if isinstance(held, dict) and float(held.get("until") or 0) > now else None

    def remember_claude_limit(self, wait):
        """Keep a reported plan limit (wait: {"message", "until", "since", "guess"}) until its reset; a later reset
        wins. A limit reported before an administrator cleared it is not kept again. Called by the check only."""
        def later(data):
            kept = data.get("claude_limit")
            return (float(wait.get("since") or 0) > float(data.get("claude_limit_cleared") or 0)
                    and (not isinstance(kept, dict) or float(kept.get("until") or 0) < float(wait["until"])))

        def change(data):
            if later(data):
                data["claude_limit"] = {"message": wait["message"], "until": float(wait["until"]),
                                        "since": float(wait.get("since") or time.time()), "guess": bool(wait.get("guess"))}
        if later(self._state()):
            update_json(self.file, change, {})

    def clear_claude_limit(self, now=None):
        """A platform administrator's: forget the remembered plan limit (it holds nothing back any more, whatever the
        job folders still say about earlier hits). True when there was one."""
        now = now or time.time()
        had = {}

        def change(data):
            had["held"] = isinstance(data.get("claude_limit"), dict)
            data.pop("claude_limit", None)
            data["claude_limit_cleared"] = now
        update_json(self.file, change, {})
        return had["held"]

    @staticmethod
    def _claude_text(held, now=None):
        """(what happened, what VALIQE can and cannot know); the date too when it is not today, "about" when the reset
        time was a guess (Claude gave none)."""
        now = now or time.time()

        def clock(at):
            same = time.strftime("%Y-%m-%d", time.localtime(at)) == time.strftime("%Y-%m-%d", time.localtime(now))
            return time.strftime("%H:%M" if same else "%a %d %b %H:%M", time.localtime(at))
        about = "about " if held.get("guess") else ""
        return (f"Claude's plan limit was reached at {clock(held['since'])}; it resets at {about}{clock(held['until'])}.",
                "VALIQE cannot ask Claude for the balance in advance, so this only knows a limit Claude has already reported.")

    def needs_claude(self, kind, uses_model=False):
        """Whether the job would call Claude: a run that heals does (its Claude layer); a model job when the model
        routing (needs_claude_hook: ModelRouting.uses_claude) sends one of its activities to Claude."""
        if uses_model and kind not in MODEL_KINDS:
            return True
        return bool(self.needs_claude_hook(kind)) if self.needs_claude_hook else False

    def _notify(self, project, status):
        level = status["state"]
        if level == "ok":
            return
        sent = {}

        def change(data):
            seen = data.setdefault("notified", {}).get(project) or {}
            if seen.get("month") == status["month"] and seen.get("level") in ("reached", level):
                return
            data["notified"][project] = {"month": status["month"], "level": level}
            sent["go"] = True
        update_json(self.file, change, {})
        if sent:
            text = "at its limit" if level == "reached" else f"at {status['limits']['warn_percent']} percent of its limit"
            try:
                self.store.event("quota_" + level, f"project {project}: this month's model use is {text}",
                                 severity="warn" if level == "warning" else "error", ref={"project": project})
            except Exception:           # a broken event never stops a job
                pass

    # ---------------- changing them ----------------

    def set_quota(self, project, changes):
        """changes {calls, tokens, warn_percent: number | None (back to the platform's)}; the new limits."""
        errors, clean = {}, {}
        for key in ("calls", "tokens", "warn_percent"):
            if key not in changes:
                continue
            v = changes[key]
            if v in (None, ""):
                clean[key] = None
            elif isinstance(v, bool) or not isinstance(v, int) or v < 0 or (key == "warn_percent" and not 1 <= v <= 100):
                errors[key] = "a whole number (percent: 1 to 100; 0: no limit)"
            else:
                clean[key] = v
        if errors:
            raise ValueError(errors)

        def change(data):
            own = data.setdefault("quotas", {}).setdefault(project, {})
            for k, v in clean.items():
                if v is None:
                    own.pop(k, None)
                else:
                    own[k] = v
        update_json(self.file, change, {})
        return self.limits(project)

    def lift(self, project, by, now=None):
        """The limit does not refuse until the month ends."""
        now = now or time.time()

        def change(data):
            data.setdefault("lifted", {})[project] = {"month": month_of(now), "by": by, "at": now}
        update_json(self.file, change, {})
        return self.status(project, now)

    def unlift(self, project, now=None):
        def change(data):
            (data.get("lifted") or {}).pop(project, None)
        update_json(self.file, change, {})
        return self.status(project, now)

    def all(self, days=30, now=None):
        """Every project: its totals and its limit state (platform administrators)."""
        out = []
        for p in (self.projects.list() if self.projects else []):
            u = self.usage(p["id"], days, now)
            out.append({"project": p["id"], "name": p.get("name"), "total": u["total"], "quota": u["quota"]})
        return out
