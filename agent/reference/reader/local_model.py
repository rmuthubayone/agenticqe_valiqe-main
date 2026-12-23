"""
The reference reader's calls of the local model (ARC-55): the model's name and address are the model config's
(agent/model_config.json, through the pipeline's model_backend), and every call goes through
model_backend.ollama_call - the shared time limit, bounded retry, circuit breaker and failure log. A failed call
raises model_backend.LocalError, a ValueError.
"""

import sys
from pathlib import Path

PIPELINE_SRC = Path(__file__).resolve().parents[2] / "src"


def backend():
    if str(PIPELINE_SRC) not in sys.path:
        sys.path.insert(0, str(PIPELINE_SRC))
    import model_backend
    return model_backend


def model_name():
    return backend().local_model()


def embed_model_name():
    return backend().embed_model()


def _call(path, body, activity, post):
    import requests
    model_backend = backend()
    config = model_backend.load_config()
    return model_backend.ollama_call(post or requests.post, model_backend.local_api_url(path, config), body,
                                     activity, config)


def generate(body, activity, post=None):
    """The JSON answer of one /api/generate call (post: requests.post unless a test gives another)."""
    return _call("/api/generate", body, activity, post)


def embed(body, activity, post=None):
    """The JSON answer of one /api/embed call."""
    return _call("/api/embed", body, activity, post)
