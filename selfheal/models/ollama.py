"""
A local model through Ollama (/api/generate), at temperature 0, its
answer held to the JSON schema. Standard library only (urllib).

Settings (config "providers" > "ollama"):
    url         http://localhost:11434/api/generate
    model       qwen2.5-coder:3b
    timeout_s   120
"""

import json
import time
import urllib.error
import urllib.request

from selfheal.models.base import SYSTEM_PROMPT, ModelError, Provider, json_answer


class Ollama(Provider):
    name = "ollama"

    def url(self):
        return self.settings.get("url") or "http://localhost:11434/api/generate"

    def available(self):
        base = self.url().split("/api/")[0]
        try:
            urllib.request.urlopen(f"{base}/api/tags", timeout=3).close()
            return None
        except (OSError, urllib.error.URLError) as error:
            return f"Ollama is not running at {base} ({error})"

    def ask(self, prompt, schema, opener=urllib.request.urlopen):
        model = self.settings.get("model") or "qwen2.5-coder:3b"
        body = {"model": model, "system": SYSTEM_PROMPT, "prompt": prompt, "stream": False,
                "format": schema if isinstance(schema, dict) else "json",
                "options": {"temperature": 0, "seed": 0, "num_ctx": 8192}}
        request = urllib.request.Request(self.url(), data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
        started = time.time()
        try:
            with opener(request, timeout=int(self.settings.get("timeout_s") or 120)) as response:
                reply = json.loads(response.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, ValueError) as error:
            raise ModelError(f"Ollama call failed: {error}") from error
        if reply.get("done_reason") == "length":
            raise ModelError("the local model's answer was cut off")
        return json_answer(reply.get("response")), {
            "provider": self.name, "model": model, "prompt_tokens": int(reply.get("prompt_eval_count") or 0),
            "output_tokens": int(reply.get("eval_count") or 0), "seconds": round(time.time() - started, 2),
        }
