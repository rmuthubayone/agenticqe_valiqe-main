"""QwenClient: the calls to the local model (or Claude) with retries and usage counts."""

import json
import requests
from qe_common import ollama_request, prompt_overflow, retry_options
import model_backend
from model_usage import record as record_model_usage
from locator_settings import MAX_ATTEMPTS, MODEL, NUM_CTX, OLLAMA_URL, RETRY_TEMPERATURE, UNLOAD_EVERY_CALL


# ============================================================
# Qwen
# ============================================================

class QwenClient:
    """The model calls of the locator: Qwen (Ollama), or Claude with backend "claude" (model_backend.py)."""

    def __init__(self, backend=model_backend.LOCAL):
        self.session = requests.Session()
        self.backend = backend
        self.calls = 0
        self.failures = 0
        self.unloaded = False

    def close(self):
        self.session.close()

    def ask(self, prompt, schema, max_output_tokens, purpose=None, steps=None):
        """
        One model call, retried once on a transport error, an HTTP
        error, truncation, or invalid JSON. Raises after the last
        attempt. purpose / steps: what the call is for, in the token
        log (model_usage.py).
        """

        for attempt in range(1, MAX_ATTEMPTS + 1):
            temperature, seed = retry_options(attempt, RETRY_TEMPERATURE)

            try:
                return self._ask_once(
                    prompt,
                    schema,
                    max_output_tokens,
                    seed=seed,
                    temperature=temperature,
                    purpose=purpose,
                    steps=steps,
                )

            except (requests.RequestException, ValueError, KeyError) as error:
                self.failures += 1

                if attempt == MAX_ATTEMPTS:
                    raise

                print(f"  model call failed ({error}); retrying")

    def unload_model(self):
        """
        Unloads the model and with it any cache from other prompts
        (see UNLOAD_EVERY_CALL).
        """

        model_backend.local_unload(self.session.post, OLLAMA_URL, MODEL)

    def _ask_once(self, prompt, schema, max_output_tokens, seed=0,
                  temperature=0, purpose=None, steps=None):

        if self.backend == model_backend.CLAUDE:
            result = model_backend.claude_generate(prompt, schema, "locator")
            self.calls += 1
            record_model_usage(result, "locator", purpose, steps, attempt=seed + 1)
            return json.loads(result["response"])

        if UNLOAD_EVERY_CALL or not self.unloaded:
            self.unload_model()
            self.unloaded = True

        result = model_backend.ollama_call(self.session.post, OLLAMA_URL, ollama_request(
            MODEL, prompt, schema, temperature, seed, NUM_CTX,
            num_predict=max_output_tokens, keep_alive=0 if UNLOAD_EVERY_CALL else None,
        ), "locator")
        self.calls += 1
        record_model_usage(result, "locator", purpose, steps, attempt=seed + 1)

        # Guard against silent truncation.
        evaluated = prompt_overflow(result, NUM_CTX, max_output_tokens)

        if evaluated:
            raise ValueError(
                f"Prompt was truncated by Ollama ({evaluated} tokens "
                f"evaluated, num_ctx={NUM_CTX})."
            )

        try:
            return json.loads(result["response"])
        except json.JSONDecodeError as error:
            raise ValueError(
                f"Qwen did not return valid JSON: {result['response']!r}"
            ) from error
