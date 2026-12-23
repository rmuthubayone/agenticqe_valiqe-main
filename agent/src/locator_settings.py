"""Locator settings: the model, batch and token limits, schemas, and the values the QE platform may override."""

from pathlib import Path

from qe_common import overrides_for
import model_backend


# ============================================================
# Configuration
# ============================================================

MODEL = model_backend.local_model()
OLLAMA_URL = model_backend.local_url()   # the local model's address and name: model_config.json (model_backend)
REQUEST_TIMEOUT = 600


# Iteration parameters.
#
# Batches are packed with WHOLE elements up to the token budget:
# when the next element would not fit, the batch closes and that
# element starts the next batch. An element is never cut.
# MAX_BATCH_SIZE additionally caps how many elements a 3B model is
# asked to compare at once.
MAX_BATCH_SIZE = 80
KEEP_PER_BATCH = 3       # max candidates per step per filter call
FINAL_POOL_SIZE = 5      # stop filtering once a step's pool is this small
MAX_ROUNDS = 5           # safety limit on filter rounds
FALLBACK_POOL = 40       # fallback search: the elements sharing most words with the step, at most
MAX_ATTEMPTS = 2         # model call + one retry

# Temperature 0 always gives the same answer (the seed has no
# effect), so a retry samples at RETRY_TEMPERATURE with a fixed seed:
# a different answer, still reproducible.
RETRY_TEMPERATURE = 0.7

# A model cache left by other prompts changed a 3B model's answers
# even at temperature 0. The model is unloaded before the first call
# of a run, so a run never inherits another run's (or agent's) cache;
# within a run the calls - and so the cache - are always the same.
# True: unload around every call (no reuse at all; about 2x slower).
UNLOAD_EVERY_CALL = False

# One fixed context for every call: changing num_ctx between calls
# makes Ollama reload the model. Prompts are checked against it.
NUM_CTX = 8192
FILTER_OUTPUT_TOKENS = 512
DECIDE_OUTPUT_TOKENS = 200
CHARS_PER_TOKEN_ESTIMATE = 2.5   # conservative; measured ~3.0 on recorder JSON

# Long aggregated container text adds tokens, not meaning.
MAX_EVIDENCE_TEXT = 120
MAX_SECTION_TEXT = 80

# Element fields sent to Qwen (after key and tag). Empty fields are
# omitted to keep prompts small.
EVIDENCE_FIELDS = (
    "role",
    "text",
    "accessible_name",
    "placeholder",
    "title",
    "type",
)

# Elements listed as evidence of a page-text value.
MAX_SEEN_ON = 5

# Share of the named page's words a recorded page must carry.
MIN_PAGE_COVERAGE = 0.6

# Values set in the QE platform (QE_AGENT_OVERRIDES), if any, replace the
# constants above before FILTER_SCHEMA is built from KEEP_PER_BATCH;
# applied again at the end of the file for constants defined further down.
_SET = overrides_for("locator_agent.py", {"MODEL": MODEL, "OLLAMA_URL": OLLAMA_URL, "NUM_CTX": NUM_CTX,
    "FILTER_OUTPUT_TOKENS": FILTER_OUTPUT_TOKENS, "DECIDE_OUTPUT_TOKENS": DECIDE_OUTPUT_TOKENS,
    "REQUEST_TIMEOUT": REQUEST_TIMEOUT, "UNLOAD_EVERY_CALL": UNLOAD_EVERY_CALL, "MAX_ATTEMPTS": MAX_ATTEMPTS,
    "RETRY_TEMPERATURE": RETRY_TEMPERATURE, "MAX_BATCH_SIZE": MAX_BATCH_SIZE, "KEEP_PER_BATCH": KEEP_PER_BATCH,
    "FINAL_POOL_SIZE": FINAL_POOL_SIZE, "MAX_ROUNDS": MAX_ROUNDS,
    "CHARS_PER_TOKEN_ESTIMATE": CHARS_PER_TOKEN_ESTIMATE, "MAX_EVIDENCE_TEXT": MAX_EVIDENCE_TEXT,
    "MAX_SECTION_TEXT": MAX_SECTION_TEXT, "MAX_SEEN_ON": MAX_SEEN_ON, "MIN_PAGE_COVERAGE": MIN_PAGE_COVERAGE})
MODEL = _SET["MODEL"]
OLLAMA_URL = _SET["OLLAMA_URL"]
NUM_CTX = _SET["NUM_CTX"]
FILTER_OUTPUT_TOKENS = _SET["FILTER_OUTPUT_TOKENS"]
DECIDE_OUTPUT_TOKENS = _SET["DECIDE_OUTPUT_TOKENS"]
REQUEST_TIMEOUT = _SET["REQUEST_TIMEOUT"]
UNLOAD_EVERY_CALL = _SET["UNLOAD_EVERY_CALL"]
MAX_ATTEMPTS = _SET["MAX_ATTEMPTS"]
RETRY_TEMPERATURE = _SET["RETRY_TEMPERATURE"]
MAX_BATCH_SIZE = _SET["MAX_BATCH_SIZE"]
KEEP_PER_BATCH = _SET["KEEP_PER_BATCH"]
FINAL_POOL_SIZE = _SET["FINAL_POOL_SIZE"]
MAX_ROUNDS = _SET["MAX_ROUNDS"]
CHARS_PER_TOKEN_ESTIMATE = _SET["CHARS_PER_TOKEN_ESTIMATE"]
MAX_EVIDENCE_TEXT = _SET["MAX_EVIDENCE_TEXT"]
MAX_SECTION_TEXT = _SET["MAX_SECTION_TEXT"]
MAX_SEEN_ON = _SET["MAX_SEEN_ON"]
MIN_PAGE_COVERAGE = _SET["MIN_PAGE_COVERAGE"]

FILTER_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step": {"type": "integer"},
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        # Set per call to the keep limit (filter_schema):
                        # without it the model lists long runs of similar
                        # elements, overflows its output and breaks the JSON.
                        "maxItems": KEEP_PER_BATCH,
                    },
                },
                "required": ["step", "keys"],
            },
        },
    },
    "required": ["matches"],
}

DECIDE_SCHEMA = {
    "type": "object",
    "properties": {
        "selected_key": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["selected_key", "reason"],
}

# Share of the place words ("of the product") the element's
# surroundings must carry.
READ_PLACE_COVERAGE = 0.5


# ============================================================
# Step-specific pruning (prefilter) and safeguards
# ============================================================
#
# The evidence gate defines what a valid target for a step must be
# (right kind, shows the value, names the target). Running it BEFORE
# the model, per step, removes elements that could never be accepted,
# so noise (e.g. dozens of near-identical links) cannot crowd the
# right element out of a filter batch. It cannot remove an element
# the pipeline would otherwise accept: the same gate runs after the
# model's pick.
#
# Safeguards, because the gate itself can be wrong (wording,
# synonyms, value formats):
#   - near_misses: the closest elements the gate rejected, with why
#   - unverified_candidate: when nothing is accepted, the model
#     searches the whole pool; its pick is recorded for review, never
#     accepted automatically

NEAR_MISS_COUNT = 3

# A step word this close to a recorded word is a likely typo
# ("contnue" ~ "continue"). Shorter words are too alike to tell.
TYPO_SIMILARITY = 0.8
MIN_TYPO_LENGTH = 4

# Share of the step's element words an element must carry to be the
# element the step names: the evidence gate's threshold, equal to
# qe_common.TARGET_COVERAGE (a test keeps the two equal). Written as a
# number because the platform reads and sets it by this name
# (QE_AGENT_OVERRIDES) from the source text.
NAMED_COVERAGE = 0.6


_SET2 = overrides_for("locator_agent.py", {"READ_PLACE_COVERAGE": READ_PLACE_COVERAGE,
    "NAMED_COVERAGE": NAMED_COVERAGE, "TYPO_SIMILARITY": TYPO_SIMILARITY, "MIN_TYPO_LENGTH": MIN_TYPO_LENGTH,
    "NEAR_MISS_COUNT": NEAR_MISS_COUNT})
READ_PLACE_COVERAGE = _SET2["READ_PLACE_COVERAGE"]
NAMED_COVERAGE = _SET2["NAMED_COVERAGE"]
TYPO_SIMILARITY = _SET2["TYPO_SIMILARITY"]
MIN_TYPO_LENGTH = _SET2["MIN_TYPO_LENGTH"]
NEAR_MISS_COUNT = _SET2["NEAR_MISS_COUNT"]
