"""
Claude through the Claude API (the official `anthropic` SDK): for a run
where nobody is signed in to Claude Code - CI, a shared runner, a
client's environment. Two layers, the API twins of the CLI ones:

    anthropic         one prompt, a JSON answer held to the schema
                      (as "claude": the best candidates are shown, it picks one)
    anthropic_tools   Claude working through selfheal's tools (as
                      "claude_mcp": find_elements, element_details,
                      propose / give_up - and do_step / finish for a
                      missing step a person described), the tool calls
                      answered in this process: no CLI, no MCP server

Both are off until a settings file puts them in the chain. The SDK is
an extra: pip install "selfheal[anthropic]".

Settings (config "providers" > "anthropic" / "anthropic_tools"):
    platform    "anthropic" (default: the Claude API), "bedrock", "vertex" or "foundry"
    model       claude-opus-5-5 (default); on Bedrock the id takes its prefix (anthropic.claude-opus-5-5)
    effort      low | medium | high | xhigh | max; empty: the model's own default
    max_tokens  16000
    timeout_s   120 (one request); anthropic_tools: 90 for the whole heal
    base_url    another address for the Claude API (a gateway); empty: the SDK's
    region, project_id, resource
                Bedrock: region; Vertex: project_id and region; Foundry: resource
    fallbacks   true (default): a request the model declines is run again on the fallback model Anthropic
                routes it to (the Claude API only; a model that has no fallback is asked without it)
    anthropic_tools also: max_turns, max_proposals, max_calls_per_test, max_calls_per_run,
                max_tokens_per_run, trail - as claude_mcp's

Credentials are the SDK's own and never in selfheal's settings: the
Claude API reads ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN, or a
profile of `ant auth login`); Bedrock, Vertex and Foundry use the
cloud's (AWS credentials, Google ADC, ANTHROPIC_FOUNDRY_API_KEY).

Usage:
    answer, usage = AnthropicApi(settings).ask(prompt, schema)
    result = AnthropicTools(settings).solve(case, check, act=None)     # as ClaudeMcp.solve
"""

import copy
import json
import time

from selfheal.models import mcp_tools
from selfheal.models.base import SYSTEM_PROMPT, ModelError, Provider, json_answer


# ============================================================
# Configuration
# ============================================================

DEFAULT_MODEL = "claude-opus-5-5"
PLATFORMS = ("anthropic", "bedrock", "vertex", "foundry")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# The models a declined request can be run again for by the API itself (fallbacks: "default").
FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
SHORT_RESULT = 200
INSTALL = 'the anthropic package is not installed: pip install "selfheal[anthropic]"'


# ============================================================
# The client and one request
# ============================================================

def sdk():
    """The anthropic module, or None when it is not installed."""

    try:
        import anthropic
    except ImportError:
        return None
    return anthropic


def client_for(settings):
    """The SDK's client for the platform set (see the module docstring). Raises ModelError."""

    anthropic = sdk()
    if anthropic is None:
        raise ModelError(INSTALL)
    platform = settings.get("platform") or "anthropic"
    timeout = float(settings.get("timeout_s") or 120)
    try:
        if platform == "bedrock":
            return anthropic.AnthropicBedrockMantle(aws_region=settings.get("region"), timeout=timeout)
        if platform == "vertex":
            return anthropic.AnthropicVertex(project_id=settings.get("project_id"), region=settings.get("region"),
                                             timeout=timeout)
        if platform == "foundry":
            return anthropic.AnthropicFoundry(resource=settings.get("resource"), timeout=timeout)
        if platform != "anthropic":
            raise ModelError(f"platform {platform!r}: one of {', '.join(PLATFORMS)}")
        extra = {"base_url": settings["base_url"]} if settings.get("base_url") else {}
        return anthropic.Anthropic(timeout=timeout, **extra)
    except ModelError:
        raise
    except Exception as error:              # no credentials, an extra of the SDK not installed, a missing setting
        raise ModelError(f"the {platform} client could not be made: {error}") from error


def closed(schema):
    """The schema as the API takes it for a JSON answer: no other properties allowed in its objects."""

    schema = copy.deepcopy(schema)

    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node.setdefault("additionalProperties", False)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(schema)
    return schema


def tokens_of(response):
    """(prompt tokens - cached ones included, output tokens) of a response."""

    usage = getattr(response, "usage", None)
    prompt = sum(int(getattr(usage, field, 0) or 0) for field in
                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return prompt, int(getattr(usage, "output_tokens", 0) or 0)


class Api(Provider):
    """What both layers share: the settings, the client and one request."""

    def __init__(self, settings, client=None):
        super().__init__(settings)
        self.client = client                # a test gives its own

    def model(self):
        return self.settings.get("model") or DEFAULT_MODEL

    def available(self):
        if self.client is not None:
            return None
        if sdk() is None:
            return INSTALL
        try:
            client_for(self.settings)
        except ModelError as error:
            return str(error)
        return None

    def request(self, **params):
        """One Messages request; a declined one is run again on the fallback model when the settings allow.
        Raises ModelError (the chain then asks the next layer)."""

        anthropic = sdk()
        if self.client is None:
            self.client = client_for(self.settings)
        params = {"model": self.model(), "max_tokens": int(self.settings.get("max_tokens") or MAX_TOKENS), **params}
        effort = self.settings.get("effort")
        if effort:
            params["output_config"] = {**params.get("output_config", {}), "effort": effort}
        fallback = (self.settings.get("fallbacks", True) and (self.settings.get("platform") or "anthropic")
                    == "anthropic" and self.model() in FALLBACK_MODELS)
        errors = (anthropic.APIError,) if anthropic is not None else ()
        try:
            if fallback:
                response = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
            else:
                response = self.client.messages.create(**params)
        except errors as error:
            raise ModelError(self.said(anthropic, error)) from error
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise ModelError(f"Claude declined the request ({getattr(details, 'category', None) or 'no category'})")
        return response

    @staticmethod
    def said(anthropic, error):
        """An API error in a line a person can act on."""

        if isinstance(error, anthropic.AuthenticationError):
            return "the Claude API refused the credentials (ANTHROPIC_API_KEY, or the platform's own)"
        if isinstance(error, anthropic.PermissionDeniedError):
            return "the credentials may not use this model or feature"
        if isinstance(error, anthropic.NotFoundError):
            return f"the model or address was not found: {getattr(error, 'message', error)}"
        if isinstance(error, anthropic.RateLimitError):
            return "the Claude API's rate limit was reached"
        if isinstance(error, anthropic.APITimeoutError):
            return "the Claude API did not answer in time"
        if isinstance(error, anthropic.APIStatusError):
            return f"the Claude API answered {error.status_code}: {str(getattr(error, 'message', error))[:200]}"
        if isinstance(error, anthropic.APIConnectionError):
            return f"the Claude API could not be reached: {error}"
        return f"the Claude API call failed: {error}"


# ============================================================
# One prompt, one answer
# ============================================================

class AnthropicApi(Api):
    name = "anthropic"

    def ask(self, prompt, schema):
        started = time.time()
        params = {"system": SYSTEM_PROMPT, "messages": [{"role": "user", "content": prompt}]}
        if isinstance(schema, dict):
            params["output_config"] = {"format": {"type": "json_schema", "schema": closed(schema)}}
        response = self.request(**params)
        if response.stop_reason == "max_tokens":
            raise ModelError("Claude's answer was cut off (max_tokens)")
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise ModelError("Claude gave no answer")
        prompt_tokens, output_tokens = tokens_of(response)
        return json_answer(text), {"provider": self.name, "model": getattr(response, "model", None) or self.model(),
                                   "prompt_tokens": prompt_tokens, "output_tokens": output_tokens,
                                   "seconds": round(time.time() - started, 2)}


# ============================================================
# Claude working through selfheal's tools, in this process
# ============================================================

class LocalTools(mcp_tools.Tools):
    """The tools of mcp_tools.py without its server: the checks and actions go straight to the run."""

    def __init__(self, case, check=None, act=None):
        self.case = case
        self.elements = {e["key"]: e for e in case.get("elements") or []}
        self.order = [e["key"] for e in case.get("elements") or []]
        self.rejected = {r.get("selector"): r for r in case.get("rejected") or [] if r.get("selector")}
        self.proposals = self.checks = self.acts = 0
        self.done = None
        self.goal = False
        self.check, self.act = check, act
        self.answer = None
        self.trail = []

    def live_check(self, selector):
        try:
            why = self.check(selector) if self.check else None
        except Exception as error:          # a check that breaks is a rejection, not a crash of the run
            why = f"could not be checked ({error})"
        return not why, str(why or "")

    def ask_run(self, kind, payload, wait):
        if kind != "acts" or self.act is None:
            return {"ok": False, "why": "no steps can be done here"}
        try:
            return self.act(payload)
        except Exception as error:          # an action that breaks is refused, not a crash of the run
            return {"ok": False, "why": f"could not be done ({type(error).__name__}: {error})"}

    def write_answer(self, answer):
        self.answer = answer

    def log(self, name, args, result):
        self.trail.append({"tool": name, "args": args, "result": result})


def tool_definitions(case):
    """selfheal's tools as the Messages API takes them."""

    return [{"name": tool["name"], "description": tool["description"], "input_schema": tool["inputSchema"]}
            for tool in mcp_tools.tools_for(case)]


def trail_of(entries, mode):
    """The tool calls kept for the report: full, short (results cut to 200 characters) or off."""

    if mode == "off":
        return []
    if mode != "short":
        return list(entries)
    return [{**entry, "result": entry["result"] if len(str(entry["result"])) <= SHORT_RESULT
             else str(entry["result"])[:SHORT_RESULT] + "..."} for entry in entries]


class AnthropicTools(Api):
    name = "anthropic_tools"

    def solve(self, case, check=None, act=None, **_):
        """One heal, or one described step - as ClaudeMcp.solve: {"answer", "usage", "trail", "error"}. Never
        raises for a model failure: "error" says why."""

        from selfheal.models.claude_mcp import STEP_SYSTEM_PROMPT, prompt_for, steps_prompt_for
        from selfheal.models.claude_mcp import SYSTEM_PROMPT as HEAL_SYSTEM_PROMPT

        steps = case.get("task") == "steps"
        max_proposals = int(self.settings.get("max_proposals") or 3)
        max_turns = int(self.settings.get("max_turns") or 6)
        timeout = float(self.settings.get("timeout_s") or 90)
        usage = {"provider": self.name, "model": self.model(), "prompt_tokens": 0, "output_tokens": 0,
                 "seconds": 0.0, "turns": 0, "tool_calls": 0, "proposals": 0, "stopped": None}
        tools = LocalTools({**case, "max_proposals": max_proposals, "live_check": check is not None}, check, act)
        messages = [{"role": "user", "content": steps_prompt_for(case) if steps else prompt_for(case, max_proposals)}]
        started, error = time.time(), None
        try:
            while tools.answer is None:
                if usage["turns"] >= max_turns:
                    usage["stopped"] = "max_turns"
                    break
                if time.time() - started > timeout:
                    usage["stopped"] = f"timeout ({int(timeout)}s)"
                    break
                response = self.request(system=STEP_SYSTEM_PROMPT if steps else HEAL_SYSTEM_PROMPT,
                                        tools=tool_definitions(case), messages=messages,
                                        cache_control={"type": "ephemeral"})
                usage["turns"] += 1
                prompt_tokens, output_tokens = tokens_of(response)
                usage["prompt_tokens"] += prompt_tokens
                usage["output_tokens"] += output_tokens
                calls = [block for block in response.content if block.type == "tool_use"]
                if response.stop_reason == "max_tokens":
                    usage["stopped"] = "max_tokens"
                    break
                if not calls:
                    break                   # it stopped without proposing or giving up
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for call in calls:          # every call answered, in one message
                    arguments = dict(call.input) if isinstance(call.input, dict) else {}
                    text, is_error = tools.call(call.name, arguments)
                    tools.log(call.name, arguments, text)
                    results.append({"type": "tool_result", "tool_use_id": call.id, "content": text,
                                    "is_error": bool(is_error)})
                messages.append({"role": "user", "content": results})
        except ModelError as failure:
            error = str(failure)
        usage["seconds"] = round(time.time() - started, 2)
        usage["tool_calls"] = len(tools.trail)
        usage["proposals"] = sum(1 for entry in tools.trail if entry["tool"] == "propose")
        if tools.answer is None and error is None:
            error = f"stopped before an answer: {usage['stopped']}" if usage["stopped"] else \
                "it neither proposed an accepted element nor gave up"
        return {"answer": tools.answer, "usage": usage, "trail": trail_of(tools.trail, self.settings.get("trail")
                                                                         or "short"),
                "error": error if tools.answer is None else None}
