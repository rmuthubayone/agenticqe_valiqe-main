"""The words the crawler types and clicks by: values for fields, the config's own words, generated values."""

import functools
import json
import os
import re
import time
from pathlib import Path
from page_names import added_words, language_files, word_lists
from crawl_common import _flatten, _name, log


# ------------------------------------------------------------
# Generated values for fields no input names
# ------------------------------------------------------------
#
# A field with no `inputs` match gets a value from its kind (config
# "type_values" overrides one; "fill_unknown_fields": false turns this
# off). Passwords and payment cards are never generated: they come from
# `inputs` or a secret only. A value that does not fit the field's
# maxlength / pattern is cut / not used.

TYPE_VALUES = {
    "email": "qa.crawler@example.com",
    "tel": "9876543210",
    "number": "1",
    "date": None,        # today
    "time": "12:00",
    "month": None,       # this month
    "url": "https://example.com",
    "postcode": "10001",
    "search": "test",
    "text": "test",
}

# Word starts in a field's name / id / label / autocomplete that tell its
# kind (generic form words, not any application's: crawl_words.json
# "field_kinds", a config's "words" adds its own): "emailAddress" and
# "telephone" match, "hotel" and "shipping" do not (field_kind: the call's config's words, call_words).


def check_languages(config):
    """
    Says in the crawl log which of the config's languages has no word
    lists beside it (crawl_words.<lang>.json): its words are then only the
    config's own. Nothing is kept for the process: every helper takes its
    call's config's words (call_words, NEW-171 / NEW-192 / NEW-202).
    """

    for lang, path in language_files(config).items():
        if path is None:
            log(f"no word lists for language {lang!r} (crawl_words.{lang}.json beside the config): "
                "its words are only the config's own")


# In a crawl output: its config's own "words" ({"<list>": [...]}), for what reads the crawl later in another process
# (a page scanned alone, crawler.py --page-summary): the page summary's page identity takes its paging words from it.
CRAWL_WORDS = "config_words.json"


@functools.lru_cache(maxsize=16)
def _words_from(extra):
    return word_lists({"words": json.loads(extra)})


def words_of(config):
    """
    The word lists a crawl with this config reads - crawl_words.json's with the config's own "words" - for paging
    (paging_of), "Load more" (is_show_more, reveal_more), page identity (page_key), state ids and page signatures
    (state_id, page_signature: NEW-202): passed to them, so a project's words reach them in any process. No config:
    crawl_words.json's lists alone, never this process's (NEW-192).
    """

    return _words_from(json.dumps(added_words(config) if isinstance(config, dict) else {}, sort_keys=True))


def call_words(config):
    """NEW-171: the word lists of this call's config (crawl_words.json's with its languages' and its own "words"),
    never this process's lists: one project's crawl words never stay in effect for another config's call. No
    config: crawl_words.json's alone."""

    return words_of(config if isinstance(config, dict) else {})


def remember_words(out_dir, config):
    """The config's own words (its languages' lists too: added_words) beside its crawl output (CRAWL_WORDS), written
    when they changed."""

    extra = added_words(config) if isinstance(config, dict) else {}
    file = Path(out_dir) / CRAWL_WORDS
    try:
        if (json.loads(file.read_text(encoding="utf-8")) if file.is_file() else None) == extra:
            return
        if not extra and not file.is_file():
            return
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(extra, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, file)
    except (OSError, ValueError) as error:
        log(f"{file}: the config's words not kept ({type(error).__name__}: {error})")


def kept_config(out_dir):
    """The crawl in out_dir's config as far as its words go: {"words": its config's own words (CRAWL_WORDS)}, or
    None when none are kept."""

    file = Path(out_dir) / CRAWL_WORDS
    try:
        extra = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else None
    except (OSError, ValueError):
        extra = None
    return {"words": extra} if isinstance(extra, dict) else None


def crawl_words(out_dir):
    """The word lists of the crawl in out_dir: its config's own words (CRAWL_WORDS) added; none kept:
    crawl_words.json's alone, never this process's (NEW-192)."""

    return call_words(kept_config(out_dir))


def field_kind(element, config=None):
    """email / tel / number / date / time / month / url / postcode / search / text, or password / card. The kind
    words are the call's config's (call_words, NEW-171): crawl_words.json "field_kinds" with the config's own."""

    flat = _flatten(element)
    attributes = flat.get("attributes") or {}
    kind = str(attributes.get("type") or "").lower()
    if kind == "password":
        return "password"
    words = " ".join(
        str(part) for part in (
            attributes.get("name"), attributes.get("id"), attributes.get("autocomplete"),
            attributes.get("placeholder"), flat.get("label"), _name(flat),
        ) if part
    ).lower()
    for name, cues in (call_words(config).get("field_kinds") or {}).items():
        if any(re.search(r"(?<![a-z])" + re.escape(str(cue).lower()), words) for cue in cues):
            return name
    if kind in ("email", "tel", "number", "date", "time", "month", "url", "search"):
        return kind
    if (flat.get("role") or "").lower() == "searchbox":
        return "search"
    return "text"


def generated_value(element, config):
    """(kind, value) for a field no input names, or (None, why it is left empty)."""

    kind = field_kind(element, config)
    if kind in ("password", "card"):
        return None, f"{kind} field (inputs or a secret only)"
    values = {**TYPE_VALUES, **(config.get("type_values") or {})}
    value = values.get(kind, values["text"])
    if value is None:
        today = time.strftime("%Y-%m-%d")
        value = today if kind == "date" else today[:7]
    attributes = _flatten(element).get("attributes") or {}
    if kind == "number" and attributes.get("min") not in (None, ""):
        value = str(attributes["min"])
    try:
        limit = int(attributes.get("maxlength"))
    except (TypeError, ValueError):
        limit = None
    if limit is not None and limit > 0:
        value = str(value)[:limit]
    pattern = attributes.get("pattern")
    if pattern:
        try:
            fits = re.fullmatch(pattern, str(value)) is not None
        except re.error:
            fits = True   # a browser pattern Python cannot read: the browser decides
        if not fits:
            return None, f"no {kind} value fits pattern {pattern!r}"
    return kind, str(value)
