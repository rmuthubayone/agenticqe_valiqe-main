"""
Provider: one model selfheal can ask.

ask(prompt, schema) -> (answer, usage)
    answer   the model's JSON answer as a dict (it follows `schema`)
    usage    {"provider", "model", "prompt_tokens", "output_tokens", "seconds"}
Raises ModelError when the model cannot be reached or gives no usable
answer; the chain then asks the next provider.

available() -> None, or why the provider cannot be used here (not
installed, not running): the chain skips it with a warning.
"""

import json
import re

from selfheal.models.mcp_tools import NOTE


SYSTEM_PROMPT = (
    "You help a test automation tool find an element on a web page. Answer from the information in the prompt "
    "only, never invent element keys, and give the answer in the requested JSON structure. " + NOTE
)


class ModelError(ValueError):
    """A model call that gave no usable answer."""


class Provider:
    name = "provider"

    def __init__(self, settings):
        self.settings = settings or {}

    def available(self):
        return None

    def ask(self, prompt, schema):
        raise NotImplementedError


def json_answer(text):
    """A model's reply as a dict: its JSON, code fences removed. Raises ModelError."""

    text = str(text or "").strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    text = fenced.group(1) if fenced else text
    try:
        answer = json.loads(text)
    except ValueError as error:
        raise ModelError(f"the answer is not JSON: {text[:200]!r}") from error
    if not isinstance(answer, dict):
        raise ModelError(f"the answer is not a JSON object: {text[:200]!r}")
    return answer
