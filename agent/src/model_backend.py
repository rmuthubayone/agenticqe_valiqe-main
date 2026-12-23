"""
Which model each agent activity uses: the local model (Ollama) or Claude,
and Claude when the local model could not answer (escalation).

The choice is agent/model_config.json (QE_MODEL_CONFIG names another
file), one entry per activity:

    "activities": {
        "test_case":  {"use": "claude"},
        "plan":       {"use": "local", "escalate_to": "claude"},
        "locator":    {"use": "local", "escalate_to": "claude"},
        "task_names": {"use": "local"},
        "triage":     {"use": "local", "escalate_to": "claude"},
        "supervisor": {"use": "claude"},
        "concrete_steps": {"use": "claude"},
        "page_types": {"use": "local"},
        "page_names": {"use": "claude"}
    }

    use          "local" (Ollama, the agent's own model) or "claude"
    escalate_to  "claude": the local model's last try goes to Claude when
                 its earlier tries failed (what "failed" means is the
                 agent's: a rejected plan, no accepted element ...)
    model        Claude model for this activity (default: claude.model)

Claude is called through the Claude Code CLI (claude -p), logged in with
the user's Claude plan (Pro / Team): no API key. ANTHROPIC_API_KEY is
removed from the CLI's environment unless claude.use_api_key is true, so
a key set by something else is never billed by mistake. The CLI runs
with no tools, no MCP servers, no settings and no session kept: Claude
answers the prompt and nothing else, as JSON of the call's schema.

Instead of the CLI, Claude can be reached through the Claude API (DEP-04): claude.backend "api" (default "cli").
The key is read from the environment variable claude.api_key_env (ANTHROPIC_API_KEY), else from the git-ignored
agent/model_config.secrets.json ({"anthropic_api_key": ...}); it is sent only as the x-api-key header. The model of an
activity is a Claude Code alias ("sonnet"): claude.api_models maps it to the API's model id. The fixed system part is
sent with cache_control (prompt caching); usage, retries, the breaker and secret masking are as for the CLI.
The local model on another machine is only local.url.

Each call has a time limit (timeout_s) and a bounded retry (ARC-15), per backend in the same file:
    retries         further tries after a call that got no answer at all - the CLI or the model
                    server could not be reached (default 1); an answer that is wrong is the agent's
                    to try again, by its own rules
    retry_timeouts  true: a call that ran past timeout_s is tried again too (default false: a model
                    that hung once mostly hangs again, and the build's stage limit is the bound)
    retry_wait_s    seconds between tries (default 2)
A circuit breaker guards the local model (one per process): after breaker_timeouts timeouts in a row (default 3) its
further calls fail at once with a clear message for breaker_cooldown_s seconds (default 60), then one trial call is
made - an answer closes the breaker, another timeout opens it again. A stage no longer waits timeout_s for every
call of a model that hung. The local model's name and address (local.model, local.url) and what it is told to keep
loaded after a call (local.keep_alive, default 0: unloaded) are set here only; every agent reads them.
Every call that failed - a timeout, no answer, an error answer, an answer that is not JSON - is in the
usage log (model_usage.py) with done_reason "error", its seconds and the tokens it spent when known:
a build's cost counts it (ARC-16).

Secret values never reach Claude: claude_generate sends each prompt through secret_values.mask_prompt (the one
shared secret rule, the known credentials and QE_SECRET_* values) and puts them back in the answer.

Every answer is returned in the shape of Ollama's /api/generate answer
("response", "prompt_eval_count", "eval_count", "total_duration"), with
"backend": "claude", so the agents' parsing and the token log
(model_usage.py) are the same for both.

Usage:
    python agent\\src\\model_backend.py          the activities and where Claude is found
    python agent\\src\\model_backend.py --ask    one small Claude call (checks the login)
"""

import copy
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zoneinfo
from pathlib import Path

import model_usage
import prompts
import secret_values
import state_home


# ============================================================
# Configuration
# ============================================================

CONFIG_ENV = "QE_MODEL_CONFIG"

LOCAL = "local"
CLAUDE = "claude"
BACKENDS = (LOCAL, CLAUDE)

ACTIVITIES = {
    "test_case": "a written manual test case turned into the pipeline's test case JSON (test_case_writer.py)",
    "plan": "the capability plan of the test case's steps (local_Agent.py)",
    "locator": "the element each step acts on (locator_agent.py)",
    "task_names": "the names of the generated task keywords (keyword_groups.py)",
    "triage": "the cause of a failed test (platform: qeip/triage_agent.py)",
    "supervisor": "checks and fixes of the expand, plan, locate, pages, generate and run stages (supervisor.py)",
    "concrete_steps": "an abstract test case's steps rewritten as concrete steps from the crawled pages (concrete_steps.py)",
    "page_types": "the names of a crawl's page types, after the crawl (page_names.py)",
    "page_names": "the names of a crawl's pages, 100 a call, after the crawl (page_names.py)",
    "gap_pages": "Identify pages: the crawled page of a step in no page the route reaches (orchestrator.py)",
}

DEFAULT_CONFIG = {
    "claude": {
        "command": "",
        "model": "sonnet",
        "timeout_s": 600,
        "retries": 1,
        "retry_timeouts": False,
        "retry_wait_s": 2,
        "use_api_key": False,
        "backend": "cli",               # "cli" (Claude Code, the user's plan) or "api" (the Claude API, DEP-04)
        "api_url": "https://api.anthropic.com/v1/messages",
        "api_key_env": "ANTHROPIC_API_KEY",              # the environment variable holding the API key
        "api_key_file": "model_config.secrets.json",     # else this git-ignored file ({"anthropic_api_key": ...})
        "api_models": {"sonnet": "claude-sonnet-5-5"},   # an activity's model alias -> the API's model id
        "api_max_tokens": 8192,
        "breaker_timeouts": 3,
        "breaker_cooldown_s": 60,
        "limit_wait_s": 1800,           # DEC-04: plan limit reached and no reset time given: wait this long, then try again
        "limit_max_wait_s": 43200,      # a reset further away than this is not waited for: the call fails
    },
    "local": {
        "url": "http://127.0.0.1:11434/api/generate",       # not localhost: it may resolve to IPv6 (no Ollama there)
        "model": "qwen2.5-coder:3b",
        "embed_model": "nomic-embed-text",     # the embedding model of the reference reader (/api/embed)
        "timeout_s": 600,
        "retries": 1,
        "retry_timeouts": False,
        "retry_wait_s": 2,
        "keep_alive": 0,                # what Ollama is told to keep the model loaded after a call (0: unload)
        "breaker_timeouts": 3,          # timeouts in a row after which local calls fail fast (0: no breaker)
        "breaker_cooldown_s": 60,       # seconds they fail fast, then one trial call
    },
    "activities": {name: {"use": LOCAL} for name in ACTIVITIES},
}

# Where the VS Code extension keeps its Claude Code CLI (newest first).
EXTENSION_GLOB = "anthropic.claude-code-*"
EXTENSION_BINARY = ("resources", "native-binary")

SYSTEM_PROMPT = prompts.text("model_system")

API_KEY_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


# ============================================================
# The choice per activity
# ============================================================

def config_file():
    return Path(os.environ.get(CONFIG_ENV) or state_home.model_config_file())


def load_config(path=None):
    """The configuration with every default filled in; a missing or broken file gives the defaults."""

    config = copy.deepcopy(DEFAULT_CONFIG)
    path = Path(path) if path else config_file()

    if not path.exists():
        return config

    try:
        read = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"  (model config {path} not read: {error}; every activity uses the local model)",
              file=sys.stderr)
        return config

    for section in ("claude", "local"):
        config[section].update({k: v for k, v in (read.get(section) or {}).items() if not k.startswith("_")})

    for name, entry in (read.get("activities") or {}).items():
        if name.startswith("_") or not isinstance(entry, dict):
            continue
        config["activities"].setdefault(name, {"use": LOCAL}).update(entry)

    return config


def local_model(config=None):
    """The local model's name: the one place it is set (the config's local.model)."""

    return (config or load_config())["local"]["model"]


def local_url(config=None):
    """The local model's address: the one place it is set (the config's local.url)."""

    return (config or load_config())["local"]["url"]


def embed_model(config=None):
    """The embedding model's name (the config's local.embed_model)."""

    return (config or load_config())["local"]["embed_model"]


def local_api_url(path, config=None):
    """The local server's address of another of its calls (path "/api/tags", "/api/embed"): the host of the config's
    local.url, so no caller spells the address."""

    from urllib.parse import urlparse

    parsed = urlparse(local_url(config))
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def activity(name, config=None):
    """{"use", "escalate_to", "model"} of an activity; an unknown backend is the local model."""

    config = config or load_config()
    entry = dict(config["activities"].get(name) or {"use": LOCAL})
    use = str(entry.get("use") or LOCAL).lower()
    escalate = str(entry.get("escalate_to") or "").lower() or None

    if use not in BACKENDS:
        print(f"  (model config: {name}.use {use!r} is not one of {BACKENDS}; local used)", file=sys.stderr)
        use = LOCAL

    if escalate not in (None, CLAUDE) or use == CLAUDE:
        escalate = None

    return {**entry, "use": use, "escalate_to": escalate,
            "model": entry.get("model") or config["claude"].get("model")}


def backend_for(name, escalated=False, config=None):
    """The backend of an activity's call: its escalation's when escalated (and it has one)."""

    entry = activity(name, config)

    return entry["escalate_to"] if escalated and entry["escalate_to"] else entry["use"]


def escalates(name, config=None):
    return activity(name, config)["escalate_to"] == CLAUDE


# ============================================================
# Claude (Claude Code CLI, the user's plan)
# ============================================================

class ClaudeError(ValueError):
    """Claude gave no usable answer (a ValueError: the agents treat it as a failed model call)."""


MAX_LIMIT_WAITS = 4          # DEC-04: waits in a row for one call, then the call fails


class ClaudeLimitReached(ClaudeError):
    """DEC-04: the Claude plan's usage limit is reached. resets_at: epoch seconds Claude gave for the reset, or None.
    claude_generate waits for the reset and asks again; only this call waits, the local model is not involved."""

    def __init__(self, message, resets_at=None):
        super().__init__(message)
        self.resets_at = resets_at


# Claude's own plan-limit wording only: "Prompt too long: token limit reached" or a plain rate limit is not this.
_LIMIT_TEXT = re.compile(r"hit your (?:usage )?limit|usage limit reached|5-hour limit|weekly limit", re.I)
_RESET_EPOCH = re.compile(r"\|\s*(\d{9,11})\b")
_RESET_CLOCK = re.compile(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)?(?:\s*\(([^)]+)\))?", re.I)


def _reset_zone(name):
    """The zone Claude names in brackets after the reset time, or None (the machine's own time)."""
    try:
        return zoneinfo.ZoneInfo(name.strip()) if name else None
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _reset_epoch(found, now):
    """The next time the clock reading of a "resets 3pm" / "resets 15:00 (Zone)" match comes, as epoch seconds."""
    hour, minute, ampm = int(found.group(1)), int(found.group(2) or 0), (found.group(3) or "").lower()
    if ampm:
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    zone = _reset_zone(found.group(4))
    local = datetime.datetime.fromtimestamp(now, zone)         # zone None: the machine's local time
    at = local.replace(hour=hour % 24, minute=minute % 60, second=0, microsecond=0)
    if at.timestamp() <= now:
        at = (at.replace(tzinfo=None) + datetime.timedelta(days=1)).replace(tzinfo=zone)
    return at.timestamp()


def plan_limit(text, now=None):
    """The one place that decides "this is the plan's limit" (DEC-04): (True, reset epoch or None) for an answer's
    text such as "Claude AI usage limit reached|1760000000" or "You've hit your limit - resets 3pm (America/Chicago)";
    (False, None) for anything else."""
    text = str(text or "")
    if not _LIMIT_TEXT.search(text):
        return False, None
    found = _RESET_EPOCH.search(text)
    if found:
        return True, float(found.group(1))
    found = _RESET_CLOCK.search(text)
    if found and (found.group(3) or found.group(2)):          # "3pm" or "15:00", not a bare number
        return True, _reset_epoch(found, now or time.time())
    return True, None


def limit_message(resets_at):
    """What a person sees while a call waits."""
    return "Claude limit reached, resumes at " + time.strftime("%H:%M", time.localtime(resets_at))


def wait_for_plan_reset(hit, settings, sleep=time.sleep, clock=time.time):
    """Waits out the plan limit (DEC-04), then returns so the same call is asked again, from where it stopped.
    Until the reset time Claude gave (plus half a minute), else claude.limit_wait_s; a reset further away than
    claude.limit_max_wait_s is not waited for (hit is raised). The hit is first written to the job's folder as a
    lasting record (QE_JOB_DIR/claude_limit_hit.json: kept after the job ends, so the platform learns of a limit
    even when nothing waits for it); the wait itself is a marker (claude_limit.json) the portal shows as "resumes
    at" and that goes when the wait ends. Both are said in the log."""
    now = clock()
    guess = not hit.resets_at           # Claude gave no reset time: the configured wait is a guess
    until = (hit.resets_at + 30) if hit.resets_at else now + float(settings.get("limit_wait_s") or 1800)
    message = limit_message(until)
    folder = os.environ.get("QE_JOB_DIR")
    record = {"until": until, "message": message, "since": now, "guess": guess}
    try:
        if folder:
            (Path(folder) / HIT_FILE).write_text(json.dumps(record), encoding="utf-8")
    except OSError:
        pass                            # a record that cannot be written never hides the limit itself
    if until - now > float(settings.get("limit_max_wait_s") or 43200):
        raise hit
    marker = Path(folder) / LIMIT_FILE if folder else None
    print(f"  {message}", flush=True)
    try:
        if marker:
            marker.write_text(json.dumps(record), encoding="utf-8")
        while clock() < until:
            sleep(min(30.0, max(0.0, until - clock())))
    finally:
        if marker:
            marker.unlink(missing_ok=True)


LIMIT_FILE = "claude_limit.json"             # while a call waits for the reset
HIT_FILE = "claude_limit_hit.json"          # kept: the plan limit was reached (the platform reads it)


def version_key(path):
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(path))

    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def find_claude(command=""):
    """The Claude Code CLI: claude.command, else claude on PATH, else the VS Code extension's; None if none."""

    if command:
        found = shutil.which(command) or (command if Path(command).exists() else None)
        return found

    found = shutil.which("claude")

    if found:
        return found

    extensions = Path.home() / ".vscode" / "extensions"
    name = "claude.exe" if os.name == "nt" else "claude"
    binaries = [folder.joinpath(*EXTENSION_BINARY, name) for folder in extensions.glob(EXTENSION_GLOB)]
    binaries = sorted((b for b in binaries if b.exists()), key=version_key, reverse=True)

    return str(binaries[0]) if binaries else None


def claude_environment(use_api_key=False):
    env = dict(os.environ)

    if not use_api_key:
        for variable in API_KEY_VARIABLES:
            env.pop(variable, None)

    return env


def claude_command(executable, schema, model):
    command = [
        executable, "-p",
        "--output-format", "json",
        "--model", model,
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",
        "--strict-mcp-config",
        "--setting-sources", "",
        "--no-session-persistence",
    ]

    if isinstance(schema, dict):
        command += ["--json-schema", json.dumps(schema)]

    return command


def answer_text(reply):
    """The JSON text of Claude's answer: its structured output, else its text without code fences."""

    if reply.get("structured_output") is not None:
        return json.dumps(reply["structured_output"], ensure_ascii=False)

    text = str(reply.get("result") or "").strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    text = fenced.group(1) if fenced else text

    try:
        json.loads(text)
    except ValueError as error:
        raise ClaudeError(f"Claude did not answer JSON: {text[:200]!r}") from error

    return text


def as_ollama_result(reply, model):
    """Claude Code's JSON result in the shape of an Ollama /api/generate answer."""

    usage = reply.get("usage") or {}
    prompt_tokens = sum(int(usage.get(field) or 0) for field in
                        ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    # Claude Code may call a small model of its own too: the model is the one asked for, else the largest.
    models = reply.get("modelUsage") or {}
    used = next((name for name in models if str(model).lower() in name.lower()), None) or max(
        models, key=lambda name: (models[name] or {}).get("outputTokens") or 0, default=None)

    return {
        "backend": CLAUDE,
        "model": used or model,
        "response": answer_text(reply),
        "prompt_eval_count": prompt_tokens,
        # the cache's share of the prompt tokens, apart: it is priced differently (BUG-90)
        "cache_read_tokens": int(usage.get("cache_read_input_tokens") or 0),
        "cache_write_tokens": int(usage.get("cache_creation_input_tokens") or 0),
        "eval_count": int(usage.get("output_tokens") or 0),
        "total_duration": int((reply.get("duration_ms") or 0) * 1e6),
        "done_reason": "stop",
        "cost_usd": reply.get("total_cost_usd"),
    }


def claude_backend(config=None):
    """"cli" (default) or "api": how Claude is reached (claude.backend)."""
    value = str(((config or load_config())["claude"]).get("backend") or "cli").lower()
    return value if value in ("cli", "api") else "cli"


def claude_generate(prompt, schema, activity_name, config=None, run=subprocess.run, post=None, sleep=time.sleep,
                    clock=time.time):
    """
    One Claude call for an activity: the answer as an Ollama-shaped result
    (see the module docstring). schema: the JSON schema of the answer
    (a dict), or anything else for free JSON. Raises ClaudeError. When the plan's usage limit is reached the call
    waits for the reset and is asked again (DEC-04); sleep and clock are for tests.
    """

    config = config or load_config()
    waits = 0
    while True:
        try:
            return _claude_generate_once(prompt, schema, activity_name, config, run, post)
        except ClaudeLimitReached as hit:
            waits += 1
            if waits > MAX_LIMIT_WAITS:          # a limit that is still there after every wait: stop, never wait for ever
                raise
            wait_for_plan_reset(hit, config["claude"], sleep, clock)


def _claude_generate_once(prompt, schema, activity_name, config, run, post):
    if claude_backend(config) == "api":
        return api_generate(prompt, schema, activity_name, config, post=post)
    settings = config["claude"]
    model = activity(activity_name, config)["model"]
    executable = find_claude(settings.get("command") or "")
    # The one redaction point (SEC-69): every Claude call of every agent comes here. Secret values (the shared
    # rule, known credentials, QE_SECRET_*) go as placeholders; the answer gets them back.
    sent = prompts.claim(prompt)          # the registry prompt this call sends, if any (ARC-52)
    prompt, hidden = secret_values.mask_prompt(prompt)

    if not executable:
        raise ClaudeError("the Claude Code CLI was not found (install it, or set claude.command in "
                          f"{config_file().name})")

    started = time.time()

    def failed(message, reply=None):
        _log_failed_call(activity_name, model, started, message, reply, prompt=prompt, sent=sent)
        return ClaudeError(message)

    def call():
        nonlocal started
        started = time.time()
        try:
            return run(
                claude_command(executable, schema, model),
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_of(settings),
                env=claude_environment(bool(settings.get("use_api_key"))),
                cwd=tempfile.gettempdir(),       # no project's CLAUDE.md is read
            )
        except subprocess.TimeoutExpired as error:
            raise NoAnswer(failed(f"Claude did not answer in {timeout_of(settings)}s"), timed_out=True) from error
        except OSError as error:
            raise NoAnswer(failed(f"Claude Code could not start: {error}")) from error

    completed = with_retries(call, settings)

    try:
        reply = json.loads(completed.stdout or "")
    except ValueError as error:
        message = (completed.stderr or completed.stdout or "").strip()[-400:]
        limit, resets_at = plan_limit(message)
        if limit:
            raise ClaudeLimitReached(str(failed(f"Claude plan limit reached: {message}")), resets_at) from error
        raise failed(f"Claude Code failed (exit {completed.returncode}): {message}") from error

    if reply.get("is_error") or reply.get("subtype") != "success":
        limit, resets_at = plan_limit(reply.get("result") or reply.get("subtype"))
        if limit:
            raise ClaudeLimitReached(str(failed(f"Claude plan limit reached: {str(reply.get('result'))[:300]}", reply)),
                                     resets_at)
        raise failed(f"Claude answered with an error: {str(reply.get('result') or reply.get('subtype'))[:400]}",
                     reply)

    reply.setdefault("duration_ms", round((time.time() - started) * 1000))

    try:
        result = as_ollama_result(reply, model)
        result["response"] = secret_values.restore_answer(result["response"], hidden)
        result["prompt_hash"] = model_usage.prompt_hash(prompt)      # of the masked prompt, never its text
        result.update(sent)
        return result
    except ClaudeError as error:          # an answer that is not JSON: its tokens were spent all the same
        raise failed(str(error), reply) from error


# ---------------- Claude API (DEP-04): claude.backend "api" ----------------

API_VERSION = "2023-06-01"
API_RETRY_STATUS = (408, 429, 500, 502, 503, 504, 529)     # answers that are tried again (no answer at all)


def api_key(settings):
    """The API key: the environment variable (claude.api_key_env), else the git-ignored secrets file
    (claude.api_key_file, relative to the model config; key "anthropic_api_key"). Never logged or put in a message."""
    value = os.environ.get(settings.get("api_key_env") or "ANTHROPIC_API_KEY", "").strip()
    if value:
        return value
    name = settings.get("api_key_file") or ""
    if name:
        path = Path(name)
        path = path if path.is_absolute() else config_file().parent / path
        try:
            value = str(json.loads(path.read_text(encoding="utf-8")).get("anthropic_api_key") or "").strip()
        except (OSError, ValueError, AttributeError):
            value = ""
    return value


def api_model(alias, settings):
    """The API's model id for an activity's model: a mapped alias, or an id given as it is."""
    mapped = (settings.get("api_models") or {}).get(str(alias))
    if mapped:
        return mapped
    if re.search(r"\d", str(alias)):
        return str(alias)
    raise ClaudeError(f"claude.api_models has no API model id for {alias!r} (model config)")


def api_request(prompt, schema, model, settings):
    """The request body: the fixed instructions as the system part, marked for prompt caching; the prompt and
    the answer's schema as the one user message."""
    ask = prompt
    if isinstance(schema, dict):
        ask += "\n\nAnswer with one JSON document only, matching this JSON schema:\n" + json.dumps(schema)
    else:
        ask += "\n\nAnswer with one JSON document only."
    return {"model": model, "max_tokens": int(settings.get("api_max_tokens") or 8192),
            "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": ask}]}


def api_post(url, headers, body, timeout):
    """(status, JSON answer) of one POST, with the standard library; the answer {} when it is not JSON."""
    import urllib.error
    import urllib.request
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:      # noqa: S310 - the configured API
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    try:
        return status, json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return status, {}


def api_answer(reply):
    """The JSON text of an API answer: its text blocks without code fences (ClaudeError if not JSON)."""
    text = "".join(b.get("text", "") for b in reply.get("content") or [] if b.get("type") == "text").strip()
    return answer_text({"result": text})


def api_generate(prompt, schema, activity_name, config, post=None):
    """One call on the Claude API, answered in the same Ollama shape as claude_generate (tokens, cache tokens,
    seconds); the same masking, time limit, retries and breaker. post(url, headers, body, timeout) ->
    (status, answer dict). Raises ClaudeError."""
    settings = config["claude"]
    model = api_model(activity(activity_name, config)["model"], settings)
    sent = prompts.claim(prompt)
    prompt, hidden = secret_values.mask_prompt(prompt)
    key = api_key(settings)
    started = time.time()

    def failed(message, reply=None):
        _log_failed_call(activity_name, model, started, message, reply, prompt=prompt, sent=sent)
        return ClaudeError(message)

    if not key:
        raise failed(f"no Claude API key: set the {settings.get('api_key_env') or 'ANTHROPIC_API_KEY'} environment "
                     f"variable, or anthropic_api_key in {settings.get('api_key_file') or 'a secrets file'}")
    headers = {"x-api-key": key, "anthropic-version": API_VERSION, "content-type": "application/json"}
    body = api_request(prompt, schema, model, settings)

    def call():
        nonlocal started
        started = time.time()
        try:
            API_BREAKER.before(settings)
        except LocalError as refused:
            raise failed(str(refused)) from None
        try:
            status, reply = (post or api_post)(settings.get("api_url") or DEFAULT_CONFIG["claude"]["api_url"],
                                               headers, body, timeout_of(settings))
        except Exception as error:      # noqa: BLE001 - timeouts and connection errors of the HTTP layer
            timed_out = "timeout" in type(error).__name__.lower() or isinstance(error, TimeoutError)
            if timed_out:
                API_BREAKER.timed_out(settings)
            else:
                API_BREAKER.failed_otherwise()
            message = (f"the Claude API did not answer in {timeout_of(settings)}s" if timed_out
                       else f"the Claude API could not be reached: {type(error).__name__}")
            raise NoAnswer(failed(message), timed_out=timed_out) from error
        if status in API_RETRY_STATUS:
            API_BREAKER.failed_otherwise()
            raise NoAnswer(failed(f"the Claude API answered {status}"))
        API_BREAKER.answered()
        return status, reply

    status, reply = with_retries(call, settings)
    if status != 200 or reply.get("type") == "error":
        detail = str((reply.get("error") or {}).get("message") or "")[:300]
        raise failed(f"the Claude API answered {status}: {detail}")
    usage = reply.get("usage") or {}
    try:
        text = api_answer(reply)
    except ClaudeError as error:
        raise failed(str(error), {"usage": usage}) from error
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    result = {
        "backend": CLAUDE, "model": reply.get("model") or model,
        "response": secret_values.restore_answer(text, hidden),
        "prompt_eval_count": int(usage.get("input_tokens") or 0) + cache_read + cache_write,
        "cache_read_tokens": cache_read, "cache_write_tokens": cache_write,
        "eval_count": int(usage.get("output_tokens") or 0),
        "total_duration": int((time.time() - started) * 1e9),
        "done_reason": "stop", "cost_usd": None,
        "prompt_hash": model_usage.prompt_hash(prompt),
    }
    result.update(sent)
    return result


class NoAnswer(Exception):
    """A call that got no answer at all (with_retries tries it again): error, the exception to raise after the
    last try; timed_out: it ran past its time limit."""

    def __init__(self, error, timed_out=False):
        super().__init__(str(error))
        self.error, self.timed_out = error, timed_out


def timeout_of(settings):
    return int(settings.get("timeout_s") or 600)


def with_retries(call, settings, sleep=None):
    """
    call() tried 1 + retries times while it gets no answer (NoAnswer) - a timeout only with retry_timeouts -
    waiting retry_wait_s between tries; the last NoAnswer's error is raised. Each failed try is logged by call.
    """

    retries = settings.get("retries")
    tries = 1 + max(0, int(1 if retries is None else retries))
    for attempt in range(1, tries + 1):
        try:
            return call()
        except NoAnswer as no_answer:
            if attempt == tries or (no_answer.timed_out and not settings.get("retry_timeouts")):
                raise no_answer.error from no_answer.__cause__
            (sleep or time.sleep)(float(settings.get("retry_wait_s") or 0))


def _log_failed_call(activity_name, model, started, message, reply=None, backend=CLAUDE, prompt=None, sent=None):
    """A failed model call in the model usage log (done_reason "error"): its seconds, and its tokens and cost
    when the backend reported them. Never raises."""

    try:
        import model_usage
        usage = (reply or {}).get("usage") or {}
        if "prompt_eval_count" in (reply or {}):         # an Ollama answer (a cut-off one spent its tokens)
            usage = {"input_tokens": reply.get("prompt_eval_count"), "output_tokens": reply.get("eval_count")}
        result = {
            "backend": backend, "model": model, "done_reason": "error",
            "prompt_eval_count": sum(int(usage.get(f) or 0) for f in
                                     ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            "eval_count": int(usage.get("output_tokens") or 0),
            "total_duration": int((time.time() - started) * 1e9),
            "prompt_hash": model_usage.prompt_hash(prompt),
            **(sent or {}),
        }
        model_usage.record(result, activity_name, purpose=f"failed: {message[:120]}")
    except Exception:                     # noqa: BLE001 - logging never stops an agent
        pass


# ============================================================
# Local model (for an agent with no Ollama call of its own)
# ============================================================

class LocalError(ValueError):
    """The local model gave no usable answer (a ValueError: the agents treat it as a failed model call)."""


class Breaker:
    """The circuit breaker of the local model: consecutive timeouts open it; while open a call fails at once."""

    def __init__(self, clock=time.monotonic, label="the local model"):
        self.clock = clock
        self.label = label
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.timeouts, self.open_until, self.trial = 0, 0.0, False

    @staticmethod
    def setting(local, name, default):
        value = local.get(name)
        return default if value is None else value

    def before(self, local):
        """Lets a call through, or raises LocalError saying why not (open; or a trial call is out)."""

        limit = int(self.setting(local, "breaker_timeouts", 3))
        with self.lock:
            if limit <= 0 or self.timeouts < limit:
                return
            wait = self.open_until - self.clock()
            if wait > 0:
                raise LocalError(f"{self.label} is skipped for {int(wait) + 1}s more: it timed out {self.timeouts} "
                                 f"times in a row (model config breaker_timeouts); then one trial call is made")
            if self.trial:
                raise LocalError(f"{self.label} is skipped: its trial call after the time-outs has not answered yet")
            self.trial = True

    def timed_out(self, local):
        with self.lock:
            self.timeouts += 1
            self.trial = False
            limit = int(self.setting(local, "breaker_timeouts", 3))
            if limit > 0 and self.timeouts >= limit:
                self.open_until = self.clock() + float(self.setting(local, "breaker_cooldown_s", 60))

    def failed_otherwise(self):
        with self.lock:
            self.trial = False

    def answered(self):
        with self.lock:
            self.reset()


BREAKER = Breaker()
API_BREAKER = Breaker(label="the Claude API")        # DEP-04: its own, so a hung API never skips the local model


def keep_alive(config=None):
    """What the local model is told to keep it loaded after a call (the config's local.keep_alive; 0: unload)."""

    value = ((config or load_config()).get("local") or {}).get("keep_alive")
    return 0 if value is None else value


def local_unload(post, url, model, config=None):
    """Unloads the model (and with it a cache another client left) under the same time limit and breaker as a call."""

    local = (config or load_config()).get("local") or {}
    BREAKER.before(local)
    try:
        post(url, json={"model": model, "keep_alive": 0}, timeout=timeout_of(local)).raise_for_status()
    except Exception as error:          # noqa: BLE001 - the HTTP library's timeout / connection errors
        if "timeout" in type(error).__name__.lower():
            BREAKER.timed_out(local)
        else:
            BREAKER.failed_otherwise()
        raise
    BREAKER.answered()


def _post_guarded(post, url, body, local, failed):
    """One post under the breaker: its response, or NoAnswer (a timeout, no connection, a 5xx answer); LocalError
    at once while the breaker is open."""

    try:
        BREAKER.before(local)
    except LocalError as refused:
        raise failed(str(refused)) from None
    try:
        response = post(url, json=body, timeout=timeout_of(local))
    except Exception as error:          # noqa: BLE001 - the HTTP library's timeout / connection errors
        timed_out = "timeout" in type(error).__name__.lower()
        if timed_out:
            BREAKER.timed_out(local)
        else:
            BREAKER.failed_otherwise()
        message = (f"the local model did not answer in {timeout_of(local)}s" if timed_out
                   else f"the local model could not be reached: {error}")
        raise NoAnswer(failed(message), timed_out=timed_out) from error
    status = getattr(response, "status_code", 200)
    if isinstance(status, int) and status >= 500:
        BREAKER.failed_otherwise()
        raise NoAnswer(failed(f"the local model's server answered {status}"))
    BREAKER.answered()
    return response


def local_generate(prompt, schema, config=None, num_ctx=8192, post=None, activity_name=None):
    """
    One Ollama call at temperature 0, the model unloaded after: its /api/generate answer. Tried again (retries)
    when the server could not be reached; a failed call is logged (_log_failed_call) and raises LocalError.
    """

    config = config or load_config()
    local = config.get("local") or {}
    model = local.get("model") or "qwen2.5-coder:3b"

    if post is None:
        import requests
        post = requests.post

    # The one redaction point for the local model (NEW-17), as for Claude: placeholders go, the answer gets them back.
    sent = prompts.claim(prompt)
    prompt, hidden = secret_values.mask_prompt(prompt)
    started = time.time()

    def failed(message, reply=None):
        _log_failed_call(activity_name or LOCAL, model, started, message, reply, backend=LOCAL, prompt=prompt,
                         sent=sent)
        return LocalError(message)

    def call():
        nonlocal started
        started = time.time()
        return _post_guarded(
            post, local.get("url") or "http://127.0.0.1:11434/api/generate",
            {"model": model, "prompt": prompt, "stream": False,
             "format": schema if isinstance(schema, dict) else "json", "keep_alive": keep_alive(config),
             "options": {"temperature": 0, "seed": 0, "num_ctx": num_ctx}},
            local, failed)

    response = with_retries(call, local)
    try:
        response.raise_for_status()
        result = response.json()
    except Exception as error:          # noqa: BLE001 - an error status, an answer that is not JSON
        raise failed(f"the local model gave no answer: {error}") from error

    if result.get("done_reason") == "length":
        raise failed(f"the local model's answer was cut off (num_ctx={num_ctx})", result)

    if hidden and isinstance(result.get("response"), str):
        result["response"] = secret_values.restore_answer(result["response"], hidden)

    result["prompt_hash"] = model_usage.prompt_hash(prompt)
    result.update(sent)

    return result


def ollama_call(post, url, body, activity_name, config=None):
    """
    One Ollama call made by an agent with its own request (the plan and locator agents), under the same time
    limit and bounded retry as local_generate (the "local" settings of the model config), a failed call logged
    with its stage and seconds (ARC-15, ARC-16). Returns the JSON answer; raises LocalError (a ValueError).
    post: requests.post or a session's post.
    """

    local = (config or load_config()).get("local") or {}
    model = body.get("model") or local.get("model") or ""
    sent = prompts.claim(body.get("prompt"))
    if isinstance(body.get("prompt"), str):
        body = {**body, "prompt": secret_values.mask_prompt(body["prompt"])[0]}

    started = time.time()

    def failed(message, reply=None):
        _log_failed_call(activity_name, model, started, message, reply, backend=LOCAL, prompt=body.get("prompt"),
                         sent=sent)
        return LocalError(message)

    def call():
        nonlocal started
        started = time.time()
        return _post_guarded(post, url, body, local, failed)

    response = with_retries(call, local)
    try:
        response.raise_for_status()
        result = response.json()
        if isinstance(result, dict):
            result["prompt_hash"] = model_usage.prompt_hash(body.get("prompt"))
            result.update(sent)
        return result
    except Exception as error:          # noqa: BLE001 - an error status, an answer that is not JSON
        raise failed(f"the local model gave no answer: {error}") from error


def generate(prompt, schema, activity_name, escalated=False, config=None):
    """One call of an activity on its configured backend (see backend_for)."""

    if backend_for(activity_name, escalated, config) == CLAUDE:
        return claude_generate(prompt, schema, activity_name, config)

    return local_generate(prompt, schema, config, activity_name=activity_name)


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config = load_config()

    print(f"Model config : {config_file()}{'' if config_file().exists() else ' (missing: defaults)'}")
    print(f"Claude Code  : {find_claude(config['claude'].get('command') or '') or 'not found'}")
    print(f"Claude model : {config['claude'].get('model')}"
          f"{' (API key allowed)' if config['claude'].get('use_api_key') else ' (your Claude plan, no API key)'}")
    print()

    for name, about in ACTIVITIES.items():
        entry = activity(name, config)
        escalation = f", then {entry['escalate_to']}" if entry["escalate_to"] else ""
        model = f" ({entry['model']})" if CLAUDE in (entry["use"], entry["escalate_to"]) else ""
        print(f"  {name:<11} {entry['use']}{escalation}{model}  - {about}")

    if "--ask" in argv:
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
        result = claude_generate('Answer {"ok": true}.', schema, "test_case", config)
        print()
        print(f"Claude answered {result['response']} ({result['model']}, {result['prompt_eval_count']} prompt + "
              f"{result['eval_count']} output tokens, {result['total_duration'] / 1e9:.1f}s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
