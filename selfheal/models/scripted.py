"""
Scripted answers (tests only): config "providers" > "scripted" >
"answers" - each {"selected_key": ..., "reason": ...} given in turn, or
{"error": "..."} for a call that fails. Every prompt is kept (prompts).
"""

from selfheal.models.base import ModelError, Provider


class Scripted(Provider):
    name = "scripted"

    def __init__(self, settings):
        super().__init__(settings)
        self.answers = list(self.settings.get("answers") or [])
        self.prompts = []

    def ask(self, prompt, schema):
        self.prompts.append(prompt)
        if not self.answers:
            raise ModelError("no scripted answer left")
        answer = self.answers.pop(0)
        if "error" in answer:
            raise ModelError(answer["error"])
        return dict(answer), {"provider": self.name, "model": "scripted", "prompt_tokens": len(prompt) // 4,
                              "output_tokens": 10, "seconds": 0.0}
