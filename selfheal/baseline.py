"""
Baseline: what each step of a test acted on when it passed.

The script passed before, so its existing selector is the first baseline
- a step with no record yet is known by the selector it uses. Each
passing step then records its element's fingerprint (the scan's profile
of it: role, accessible name, text, attributes, nearby text, section)
and the page it was on; a heal compares the page's elements with it.

    <state_dir>/baselines/<suite>/<test>.json
        {"test": "...", "steps": {step id: {"selector", "value", "source",
         "line", "fingerprint", "page": {"url", "title"}, "learned", "passes"}}}

What is kept holds no secret-looking value (masked, config "baseline"):
a field named with a mask word keeps no value, text matching a mask
pattern (an email, a long number) and an address parameter named with a
mask word keep "***". A step not passed for baseline.keep_days days is
dropped at a save (at most once a day), and the folder has a .gitignore,
so it is never committed with the framework.

A step's id is the chain of keyword names from the test down to the call
with each call's place among its siblings ("Login#2 > Click#0"): an
edited step gets a new id, the others keep theirs. Saving merges with
what another process wrote meanwhile (pabot), under a lock file.

Usage:
    store = BaselineStore(".selfheal")
    step = store.step("Suite", "Test", "Login#2 > Click#0")
    store.learn("Suite", "Test", "Login#2 > Click#0", {...}); store.save()
"""

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from selfheal import config as settings


# ============================================================
# Configuration
# ============================================================

FOLDER = "baselines"
LOCK_WAIT_S = 10
MASK = "***"
PRUNED = ".pruned"                  # when old steps were last dropped (once a day)
NOT_MASKED = ("tag", "role", "type", "classes", "id")       # what tells the element, never personal
NAMING_ATTRIBUTES = ("name", "id", "autocomplete", "aria-label", "placeholder", "type")
VALUE_ATTRIBUTES = ("value", "defaultValue", "currentValue")
FINGERPRINT_FIELDS = ("tag", "type", "role", "accessibleName", "label", "placeholder", "text", "title", "alt",
                      "href", "id", "classes", "attributes", "nearbyText", "section", "form")


def slug(name):
    """A file name for a suite or test name."""

    return re.sub(r"[^\w.-]+", "_", str(name or "")).strip("_")[:120] or "_"


def fingerprint(profile):
    """The fields of a scan profile a heal compares (the rest - rect, timings, css path - change too often)."""

    return {field: profile.get(field) for field in FINGERPRINT_FIELDS if profile.get(field) not in (None, "", [], {})}


# ============================================================
# Masking
# ============================================================

class Masker:
    """The config's "baseline" mask words and patterns, compiled (see the module docstring)."""

    def __init__(self, options=None):
        options = options or settings.DEFAULTS["baseline"]
        words = [str(w).lower().strip() for w in options.get("mask_words") or [] if str(w).strip()]
        self.words = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in words) + ")") if words else None
        self.patterns = [re.compile(p, re.I) for p in options.get("mask_patterns") or []]

    def secret_name(self, text):
        """True when a field's name has a mask word at the start of one of its words ("cardNumber", "user_pin")."""

        text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or "")).lower()
        return bool(self.words and self.words.search(text))

    def text(self, value):
        if not isinstance(value, str) or not value:
            return value
        if value.startswith(("http://", "https://", "/", "?")) or "?" in value:
            value = self.address(value)
        for pattern in self.patterns:
            value = pattern.sub(MASK, value)
        return value

    def address(self, url):
        """An address with the value of each parameter named with a mask word as "***"."""

        try:
            parts = urlsplit(url)
        except ValueError:
            return url
        if not parts.query:
            return url
        kept = []
        for pair in parts.query.split("&"):          # each pair as written (its encoding kept)
            key, equals, value = pair.partition("=")
            kept.append(f"{key}={MASK}" if equals and value and self.secret_name(unquote_plus(key)) else pair)
        return urlunsplit(parts._replace(query="&".join(kept)))

    def any(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.any(item) for item in value]
        if isinstance(value, dict):
            return {key: self.any(item) for key, item in value.items()}
        return value

    def fingerprint(self, found):
        """A fingerprint as it is kept: a secret field's value gone, secret-looking text masked."""

        found = dict(found or {})
        attributes = dict(found.get("attributes") or {})
        naming = " ".join(str(x or "") for x in [found.get("label"), found.get("placeholder"), found.get("id"),
                                                  found.get("type")] + [attributes.get(a) for a in NAMING_ATTRIBUTES])
        secret = str(found.get("type") or attributes.get("type") or "").lower() == "password" or \
            self.secret_name(naming)
        if secret:
            for key in VALUE_ATTRIBUTES:
                if attributes.get(key):
                    attributes[key] = MASK
            if found.get("text") and found.get("tag") in ("input", "textarea", "select"):
                found["text"] = MASK
        found["attributes"] = {key: value if key in ("id", "class", "type") else self.any(value)
                               for key, value in attributes.items()}
        if not found["attributes"]:
            found.pop("attributes")
        return {key: value if key in NOT_MASKED or key == "attributes" else self.any(value)
                for key, value in found.items()}

    def record(self, record):
        """A step's record as it is kept (its fingerprint and page masked)."""

        record = dict(record)
        if record.get("fingerprint"):
            record["fingerprint"] = self.fingerprint(record["fingerprint"])
        if isinstance(record.get("page"), dict):
            record["page"] = {key: self.text(value) for key, value in record["page"].items()}
        return record


def prune(root, keep_days, now=None):
    """Drops the steps not passed for keep_days days from every baseline under root (a file left empty goes)."""

    if not keep_days:
        return 0
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime((now or time.time()) - keep_days * 86400))
    dropped = 0
    for path in Path(root).glob("*/*.json"):
        with Lock(path):
            data = read(path)
            if not isinstance(data, dict):
                continue
            steps = data.get("steps") or {}
            kept = {key: step for key, step in steps.items() if str(step.get("learned") or "") >= cutoff}
            if len(kept) == len(steps):
                continue
            dropped += len(steps) - len(kept)
            if kept:
                write(path, {**data, "steps": kept})
            else:
                path.unlink(missing_ok=True)
    return dropped


# ============================================================
# Store
# ============================================================

class BaselineStore:
    """Baselines of every test the run touches, read when first needed, written on save()."""

    def __init__(self, state_dir, options=None):
        self.root = Path(state_dir) / FOLDER
        self.options = options or settings.DEFAULTS["baseline"]
        self.masker = Masker(self.options)
        self.tests = {}         # (suite, test) -> {"test", "steps", "after"?}
        self.changed = set()    # (suite, test, step id) learned in this run
        self.orders = {}        # (suite, test) -> the test that ran before it when it passed, in this run

    def path(self, suite, test):
        return self.root / slug(suite) / f"{slug(test)}.json"

    def test(self, suite, test):
        key = (suite, test)
        if key not in self.tests:
            self.tests[key] = read(self.path(suite, test)) or {"test": test, "steps": {}}
        return self.tests[key]

    def step(self, suite, test, step_id):
        """The step's baseline, or None."""

        return self.test(suite, test)["steps"].get(step_id)

    def same_value(self, suite, test, value):
        """
        The baseline of another step of the test that used the same selector
        value (a wrapper uses its selector in several calls; one of them was
        learned), the most passed first; None if none.
        """

        steps = [s for s in self.test(suite, test)["steps"].values()
                 if s.get("value") == value and s.get("fingerprint")]
        return max(steps, key=lambda s: int(s.get("passes") or 0)) if steps else None

    def learn(self, suite, test, step_id, record):
        """A passing step: its record replaces the last one, its passes counted."""

        steps = self.test(suite, test)["steps"]
        earlier = steps.get(step_id) or {}
        steps[step_id] = {**self.masker.record(record), "learned": time.strftime("%Y-%m-%dT%H:%M:%S"),
                          "passes": int(earlier.get("passes") or 0) + 1}
        self.changed.add((suite, test, step_id))

    def passed_after(self, suite, test, previous):
        """The test passed with `previous` run just before it (None: the first of the run) - test order."""

        data = self.test(suite, test)
        if data.get("after") != (previous or ""):
            data["after"] = self.orders[(suite, test)] = previous or ""

    def passed_after_of(self, suite, test):
        """The test that ran just before this one the last time it passed ("": it ran first), None: not known."""

        return self.test(suite, test).get("after")

    def save(self):
        """Writes the tests learned in, each merged with its file as it is now."""

        for suite, test in {(s, t) for s, t, _ in self.changed} | set(self.orders):
            path = self.path(suite, test)
            mine = {step_id: self.tests[(suite, test)]["steps"][step_id]
                    for s, t, step_id in self.changed if (s, t) == (suite, test)}
            with Lock(path):
                current = read(path) or {"test": test, "steps": {}}
                current["steps"].update(mine)
                if (suite, test) in self.orders:
                    current["after"] = self.orders[(suite, test)]
                write(path, current)
        self.changed.clear()
        self.orders.clear()
        self.tidy()

    def tidy(self):
        """The folder kept out of git, and the steps not passed for baseline.keep_days dropped (once a day)."""

        if not self.root.is_dir():
            return
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("# selfheal's baselines: what the application showed, never committed\n*\n",
                              encoding="utf-8")
        marker = self.root / PRUNED
        try:
            if marker.exists() and time.time() - marker.stat().st_mtime < 86400:
                return
            marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
        except OSError:
            return
        prune(self.root, int(self.options.get("keep_days") or 0))


# ============================================================
# Files
# ============================================================

def read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class Lock:
    """A lock file next to `path`, so processes running at once (pabot) save one after another."""

    def __init__(self, path):
        self.file = Path(str(path) + ".lock")

    def __enter__(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + LOCK_WAIT_S
        while True:
            try:
                os.close(os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                if time.time() > deadline:          # a lock left by a process that died
                    self.file.unlink(missing_ok=True)
                    deadline = time.time() + LOCK_WAIT_S
                time.sleep(0.05)

    def __exit__(self, *exc):
        self.file.unlink(missing_ok=True)
