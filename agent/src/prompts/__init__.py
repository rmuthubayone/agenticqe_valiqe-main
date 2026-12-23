"""
Prompt registry (ARC-52): each prompt the agents send is one file here, prompts/<id>.txt, with its version in
prompts/versions.json (raise it when the text changes in a way that can change answers). The text is read once
and cached.

    text(prompt_id)       the prompt's text, exactly as the file holds it (new lines as "\n")
    version(prompt_id)    its version number
    fill(prompt_id, **values)  the text with each <<name>> marker replaced by its value (one pass: a value that holds
                          a marker is not filled again); a marker with no value is left as written
    sent(prompt_id, built) notes that the prompt built from it is this one and returns built unchanged
    claim(prompt)         {"prompt_id", "prompt_version"} when the prompt a model call sends is exactly one noted by
                          sent, else {}. The match is on the whole text, so a retry of the same prompt is named too. model_backend claims at each call, so the usage
                          entry (ARC-53) names the prompt that call sent: a prompt built only to measure its length,
                          or one built in another thread, never names another call's prompt.
"""

import json
import re
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
KEEP = 64                                # notes kept; a build never sent ages out
_noted = OrderedDict()                   # built prompt text -> (id, version)
_lock = threading.Lock()


@lru_cache(maxsize=None)
def versions():
    return json.loads((FOLDER / "versions.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def text(prompt_id):
    # Universal new lines: the same text whether git checked the file out with LF or CRLF.
    with open(FOLDER / f"{prompt_id}.txt", encoding="utf-8", newline=None) as file:
        return file.read()


def version(prompt_id):
    return versions()[prompt_id]


def fill(prompt_id, **values):
    template = text(prompt_id)
    if not values:
        return template
    marker = re.compile("<<(" + "|".join(re.escape(name) for name in values) + ")>>")
    return marker.sub(lambda found: str(values[found.group(1)]), template)


def sent(prompt_id, built):
    noted = (prompt_id, version(prompt_id))      # an unknown id fails here, not in the log
    with _lock:
        _noted.pop(built, None)
        _noted[built] = noted
        while len(_noted) > KEEP:
            _noted.popitem(last=False)
    return built


def claim(prompt):
    if not isinstance(prompt, str):
        return {}
    with _lock:
        noted = _noted.get(prompt)
        if noted:
            _noted.move_to_end(prompt)
    return {"prompt_id": noted[0], "prompt_version": noted[1]} if noted else {}


@lru_cache(maxsize=None)
def fix_types():
    """{"stages": {stage: [fix type, ...]}, "changes": {fix type: stage}} from fix_types.json."""
    return json.loads((FOLDER / "fix_types.json").read_text(encoding="utf-8"))
