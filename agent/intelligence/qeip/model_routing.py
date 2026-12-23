"""
Model routing (4.7.2 / 4.7.3): which model each agent activity uses, read
from agent/model_config.json through the pipeline's own model_backend.py
(read only), with the local model each activity really calls.

The local model is set in several places; each row names its source:
    plan        Agent configuration > Planner, MODEL (local_Agent.py)
    locator     Agent configuration > Locator, MODEL (locator_agent.py)
    task_names  keyword_groups.py MODEL
    triage      Platform settings > Failure triage, triage.model
    others      model_config.json local.model

Never returns secret values: whether an API key variable is set is a yes / no.

Usage:
    r = ModelRouting(paths, agent_cfg, settings)
    r.describe()        # {file, claude, local, activities, warnings, error}
    r.agent_backend("planner")
"""

import os
from pathlib import Path

from qeip.agent_config import read_constants


# Where an activity's local model is set: (agent id of Agent configuration, its parameter) or another source.
LOCAL_SOURCES = {
    "plan": ("agent", "planner", "MODEL"),
    "locator": ("agent", "locator", "MODEL"),
    "task_names": ("constant", "keyword_groups.py", "MODEL"),
    "triage": ("setting", "triage.model", None),
}

# The Agent configuration tab whose agent runs an activity.
AGENT_ACTIVITY = {"planner": "plan", "locator": "locator", "supervisor": "supervisor"}

# The activities of the job kinds that call only their own (the other kinds - a build, a learning replay - use the rest).
KIND_ACTIVITIES = {"triage": ("triage",), "api_cases": ("api_cases",)}


class ModelRouting:
    def __init__(self, paths, agent_cfg, settings):
        self.paths = paths
        self.agent_cfg = agent_cfg
        self.settings = settings

    def _backend(self):
        """The pipeline's model_backend module; (None, why) when it cannot be loaded."""
        path = self.paths.src / "model_backend.py"
        if not path.exists():
            return None, f"{self.paths.rel(path)} not found"
        from qeip.commands import load_pipeline_module
        try:
            return load_pipeline_module(path), None
        except (OSError, ImportError, SyntaxError) as exc:
            return None, f"model_backend.py not loaded: {exc}"

    @staticmethod
    def _read_wait(path):
        """{"message", "until", "since", "guess"} of a claude_limit.json (a wait) or claude_limit_hit.json (a hit): the
        one reading of both; None when unreadable. guess: Claude gave no reset time, the wait is the configured one."""
        import json
        try:
            wait = json.loads(Path(path).read_text(encoding="utf-8"))
            return {"message": str(wait["message"]), "until": float(wait["until"]),
                    "since": float(wait.get("since") or 0) or None, "guess": bool(wait.get("guess"))}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def claude_wait(self, job):
        """DEC-04: {"message", "until"} while the job waits for the Claude plan's limit to reset (the pipeline writes
        claude_limit.json in the job's own folder; model_backend names it), else None. For the job page only."""
        import time
        backend, _why = self._backend()
        if backend is None or job.get("status") != "RUNNING":
            return None
        wait = self._read_wait(Path(self.paths.data) / "work" / job["id"] / backend.LIMIT_FILE)
        if wait is None or wait["until"] + 3600 < time.time():          # left behind by a job that died
            return None
        return {"message": wait["message"], "until": wait["until"]}

    def claude_waits(self):
        """Every plan limit a job reported that has not reached its reset time yet (Usage.claude_waits_hook): the waits
        (claude_limit.json) and the lasting hits (claude_limit_hit.json, written even when the reset is too far to
        wait for), read from the job folders by the one _read_wait. Usage keeps what it finds, so a limit is not lost
        when housekeeping removes the folder."""
        import time
        backend, _why = self._backend()
        work = Path(self.paths.data) / "work"
        if backend is None or not work.is_dir():
            return []
        now = time.time()
        found = (self._read_wait(f) for name in (backend.LIMIT_FILE, backend.HIT_FILE) for f in work.glob(f"*/{name}"))
        return [{**w, "since": w["since"] or now} for w in found if w and w["until"] > now]

    def uses_claude(self, kind):
        """Whether the routing (model_config.json, as the pipeline's model_backend reads it) sends an activity of a job
        kind to Claude, as its first choice or its escalation. A kind whose activities all stay on the local model needs
        no Claude. The kind's activities: KIND_ACTIVITIES, else every activity but those of the other kinds."""
        backend, _why = self._backend()
        if backend is None:
            return False
        config = backend.load_config()
        names = KIND_ACTIVITIES.get(kind) or [n for n in dict.fromkeys([*backend.ACTIVITIES, *config["activities"]])
                                              if not any(n in v for v in KIND_ACTIVITIES.values())]
        return any(backend.CLAUDE in (e["use"], e["escalate_to"]) for e in (backend.activity(n, config) for n in names))

    def _local_model(self, name, config):
        """(model, where it is set) of an activity's local calls."""
        kind, a, b = LOCAL_SOURCES.get(name, ("config", None, None))
        if kind == "agent":
            return self.agent_cfg.effective(a).get(b), f"Agent configuration › {a.title()} ({b})"
        if kind == "constant":
            return read_constants(self.paths.src / a, {b}).get(b), f"{a} {b}"
        if kind == "setting":
            return self.settings.get(a), f"Platform settings › Failure triage ({a})"
        return config["local"].get("model"), "model_config.json local.model"

    def describe(self):
        backend, error = self._backend()
        out = {"file": None, "exists": False, "error": error, "claude": None, "local": None,
               "activities": [], "warnings": []}
        if backend is None:
            return out
        config = backend.load_config()
        path = backend.config_file()
        claude = config["claude"]
        executable = backend.find_claude(claude.get("command") or "")
        out.update({
            "file": self.paths.rel(path), "exists": path.exists(),
            "claude": {"cli": executable, "found": bool(executable), "command": claude.get("command") or "",
                       "model": claude.get("model"), "timeout_s": claude.get("timeout_s"),
                       "use_api_key": bool(claude.get("use_api_key")),
                       "api_key_set": any(os.environ.get(v) for v in backend.API_KEY_VARIABLES)},
            "local": {"url": config["local"].get("url"), "model": config["local"].get("model")},
        })
        names = list(backend.ACTIVITIES) + [n for n in config["activities"] if n not in backend.ACTIVITIES]
        uses_claude = False
        locals_ = {}
        for name in names:
            entry = backend.activity(name, config)
            row = {"activity": name, "about": backend.ACTIVITIES.get(name, ""), "use": entry["use"],
                   "escalate_to": entry["escalate_to"], "claude_model": None, "local_model": None,
                   "local_source": None}
            if backend.CLAUDE in (entry["use"], entry["escalate_to"]):
                row["claude_model"] = entry["model"]
                uses_claude = True
            if entry["use"] == backend.LOCAL:
                row["local_model"], row["local_source"] = self._local_model(name, config)
                if name == "triage" and not self.settings.get("triage.use_model"):
                    row["note"] = "triage.use_model is off: rules only"
                locals_.setdefault(row["local_model"], []).append(name)
            out["activities"].append(row)
        if uses_claude and not executable:
            out["warnings"].append("Activities use Claude but the Claude Code CLI was not found "
                                   "(claude on PATH or the VS Code extension's).")
        if out["claude"]["api_key_set"] and out["claude"]["use_api_key"]:
            out["warnings"].append("claude.use_api_key is true and an API key variable is set: "
                                   "Claude calls are billed to that key, not your Claude plan.")
        if len(locals_) > 1:
            out["warnings"].append("The local activities use different models: " + "; ".join(
                f"{m or '(none)'} for {', '.join(n)}" for m, n in locals_.items()) + ".")
        return out

    def agent_backend(self, agent_id, routing=None):
        """{activity, use, escalate_to, claude_model, local_model} of an Agent configuration tab; None if it calls no model."""
        name = AGENT_ACTIVITY.get(agent_id)
        if not name:
            return None
        routing = routing or self.describe()
        return next((r for r in routing["activities"] if r["activity"] == name), None)
