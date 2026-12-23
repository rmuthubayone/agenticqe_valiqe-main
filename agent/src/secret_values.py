"""
Secret values: the one registry of the secret values a process knows, and redact(), which replaces them in what
is written to disk (scans, states, reports, logs, captures).

The crawler fills the registry (crawler.use_credentials, resolve_secrets); scans taken outside a crawl (a tab
scan, the recorder, a page captured during a test run) call load_config() with the application's crawl config
first, so the same values are hidden there too.

A value is found as typed, URL-encoded and HTML-escaped, in any letter case, where it stands alone: a number is
never found inside a longer number (standalone). Values shorter than
MIN_REDACTED_LENGTH are hidden only where they are a field's whole value or quoted in a text ('123', "123"):
anywhere inside other text a value like "123" would hide too much.

The module also keeps the one rule that decides which data fields are secret (is_secret_field: secret_words.json,
extended by a config's "words": {"secret_fields": [...]}): every generator, runtime, report and model prompt reads
it, the runtimes as a copy of the words published with them (script_language.runtime_values "secret_words").

Usage:
    import secret_values
    secret_values.load_config(config)          # credentials file + ${env:NAME} values the config names
    data = secret_values.redact(data)          # str, list, dict: every secret value -> its ${...} reference
    secret_values.is_secret_field("API Key")   # True: a field whose value is never shown or logged
"""

import html
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, quote_plus

MIN_REDACTED_LENGTH = 4       # shorter values are hidden only as a field's whole value or quoted
SECRET_REF_RE = re.compile(r"\$\{(env|secret):([\w.-]+)\}")
VALUE_KEYS = ("value", "defaultValue", "currentValue")   # a field's own value in a scan
PASSWORD_TYPES = ("password",)

# This process: name -> value (credentials file, ${env:...} used). Process-wide on purpose (ARC-61): redact_text
# hides these values in every log line, report and file the process writes, from any thread and for every run in it;
# a value known only to the run that read it would show in another run's output.
SECRETS = {}
WORDS_FILE = Path(__file__).resolve().parent / "secret_words.json"
ADDED_WORDS = []              # this process: the secret-field words configs added (load_config)
_words = {}
_compiled = {"key": None, "pattern": None, "names": {}, "short": {}, "quoted": None}


def reference(name):
    """The reference written in place of a secret value."""

    if name.startswith("totp:"):
        return "${" + name.split("#", 1)[0] + "}"      # an authenticator code typed: "totp:NAME#code" -> ${totp:NAME}
    return "${" + (name if name.startswith("env:") else "secret:" + name) + "}"


HIDDEN_REFERENCE = re.compile(r"\$\{(?:secret|env|totp):[^{}]+\}")     # what reference() writes


def hidden_values(kept, raw):
    """The values a redaction hid in a text - kept: as written, each hidden value its ${...} reference - found again
    in the same text as it was (raw): what a run knew as secret, so that writing its values again later (a run's
    report made again) hides them too. Empty when kept holds no reference or does not match raw."""

    kept, raw = str(kept or ""), str(raw or "")
    parts = HIDDEN_REFERENCE.split(kept)
    if len(parts) == 1:
        return set()
    found = re.fullmatch("(.+?)".join(re.escape(part) for part in parts), raw, re.S)
    return {value for value in found.groups() if value} if found else set()


def remember(name, value):
    if value is not None and str(value) != "":
        SECRETS[name] = str(value)


def remember_typed(value, field_type=None):
    """NEW-22: a value typed into a password-type field is a secret for the rest of the process, whatever the
    words call it: an error that quotes it (a Playwright Expected/Received line), a log or a report hides it."""
    if (value is not None and str(value) != "" and str(value) not in SECRETS.values()
            and str(field_type or "").strip().lower() in PASSWORD_TYPES):
        SECRETS.setdefault("typed.password." + str(len(SECRETS)), str(value))


def flat_secrets(data, prefix=""):
    flat = {}
    for key, value in (data or {}).items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flat_secrets(value, name + "."))
        elif not str(key).startswith("//"):
            flat[name] = str(value)
    return flat


def secret_variable(path):
    """The environment variable a secret is supplied in: QE_SECRET_<NAME>, NAME the secret's whole dotted path in its
    source (login.pw: QE_SECRET_LOGIN_PW). The one naming: the generated files name it, the run sets it."""

    return "QE_SECRET_" + (re.sub(r"[^A-Za-z0-9]+", "_", str(path)).strip("_").upper() or "VALUE")


def source_variables(data):
    """{variable name: value} of every value of a secrets source (a credentials file's data, any nesting, or its
    flattened {dotted path: value}): whatever its field name, each is a secret. The one function the generator
    (what it writes as a reference) and the run (what it sets) share."""

    return {secret_variable(path): value for path, value in flat_secrets(data).items()
            if value not in ("", "None") and not path.startswith("//")}


def is_source_value(value, source_values):
    """Whether a value of a file is one of the secrets source's: a text of at least MIN_PROMPT_LENGTH characters
    (never a number or a boolean: a "1" or "true" is no secret)."""

    return isinstance(value, str) and len(value.strip()) >= MIN_PROMPT_LENGTH and value in source_values


def env_references(data):
    """The names of every ${env:NAME} a config (any nesting) mentions."""

    names = set()
    if isinstance(data, str):
        names.update(name for kind, name in SECRET_REF_RE.findall(data) if kind == "env")
    elif isinstance(data, list):
        for item in data:
            names |= env_references(item)
    elif isinstance(data, dict):
        for item in data.values():
            names |= env_references(item)
    return names


def load_env_references(config):
    """Every ${env:NAME} the config names that is set in this process: known before anything is written (a page
    that starts from a saved session never types it, but may show it)."""

    for name in env_references(config or {}):
        if name in os.environ:
            remember(f"env:{name}", os.environ[name])


def load_config(config):
    """The config's credentials file (when it names one and it exists) and its ${env:...} values. Never raises:
    a scan outside a crawl hides what it can."""

    config = config or {}
    add_secret_words((config.get("words") or {}).get("secret_fields") if isinstance(config.get("words"), dict) else ())
    load_env_references(config)
    name = config.get("credentials_file")
    if not name:
        return
    path = Path(name)
    if not path.is_absolute():
        path = Path(config.get("_config_dir") or ".") / path
    try:
        SECRETS.update(flat_secrets(json.loads(path.read_text(encoding="utf-8"))))
    except (OSError, ValueError):
        pass


# ============================================================
# Which data fields are secret
# ============================================================

def secret_words():
    """The secret-field words: secret_words.json's, then the ones configs added (lower case, in order, once)."""

    if "default" not in _words:
        try:
            _words["default"] = json.loads(WORDS_FILE.read_text(encoding="utf-8"))["secret_fields"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"the secret-field words file {WORDS_FILE} is missing or unreadable ({exc}): "
                               "VALIQE cannot tell which fields are secret without it") from None
    out = []
    for word in list(_words["default"]) + ADDED_WORDS:
        word = " ".join(str(word).lower().split())
        if word and word not in out:
            out.append(word)
    return out


def add_secret_words(words):
    for word in words or ():
        if isinstance(word, str) and word.strip() and word not in ADDED_WORDS:
            ADDED_WORDS.append(word)


def field_words(name):
    """A field's name as lower-case words: "loginPassword" -> "login password", "OTPCode2" -> "otp code 2"."""

    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    text = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"([A-Za-z])([0-9])", r"\1 \2", text)
    text = re.sub(r"([0-9])([A-Za-z])", r"\1 \2", text)
    return re.sub(r"[^A-Za-z0-9]+", " ", text).strip().lower()


def secret_pattern(words=None):
    """The rule as a regular expression over field_words(): whole words (or their plural), a phrase's space
    optional. The runtimes build the same expression from the same words (a test checks they agree)."""

    words = secret_words() if words is None else words
    alternatives = [" ?".join(re.escape(part) for part in str(word).lower().split()) for word in words]
    return r"\b(?:" + "|".join(a for a in alternatives if a) + r")s?\b"


def is_secret_field(name, words=None):
    """Whether a data field (a column, a variable, a label, a step's words) is a secret: its value is never shown,
    logged or sent to a model."""

    key = tuple(secret_words() if words is None else words)
    if _words.get("key") != key:
        _words.update(key=key, pattern=re.compile(secret_pattern(key)))
    return bool(name) and bool(_words["pattern"].search(field_words(name)))


TOTP_SETTINGS = (".digits", ".period")     # of an authenticator secret NAME: NAME.digits, NAME.period


def is_setting(name):
    """True for NAME.digits / NAME.period beside the authenticator secret NAME: a setting, not a secret."""

    base, dot, tail = name.rpartition(".")
    if not (dot and "." + tail in TOTP_SETTINGS and base in SECRETS):
        return False
    # SEC-66: NAME must be an authenticator secret (a base32 key) and the setting a small number: a real credential
    # such as "pin.period" beside a "pin" secret stays hidden
    key = re.sub(r"[\s-]", "", str(SECRETS[base])).upper().rstrip("=")
    return bool(re.fullmatch(r"[A-Z2-7]{16,}", key)) and bool(re.fullmatch(r"\d{1,3}", str(SECRETS.get(name, ""))))


def _variants(value):
    """The forms a value takes in text: as typed, URL-encoded, HTML-escaped (also XML's &apos;) and as JSON writes it."""
    return {value, quote(value, safe=""), quote_plus(value), html.escape(value, quote=True),
            html.escape(value, quote=False), html.escape(value, quote=True).replace("&#x27;", "&apos;"),
            json.dumps(value, ensure_ascii=False)[1:-1]}


def standalone(value):
    """The regex text that finds value (str or bytes) only where it stands alone: an edge of it that is a digit never
    touches another digit, so a number secret (a PIN "4821") is not found inside a longer number - a time's fraction
    of a second, an order number, an amount - where hiding it would break the file (a log's timestamps) or hide what
    is no secret. The one rule of every masking of known values (redact_text, the job log's OutputMask)."""
    form = (lambda s: s.encode("ascii")) if isinstance(value, bytes) else (lambda s: s)
    return ((form(r"(?<![0-9])") if value[:1].isdigit() else form("")) + re.escape(value)
            + (form(r"(?![0-9])") if value[-1:].isdigit() else form("")))


def _compile(secrets):
    names, short = {}, {}
    for name, value in secrets.items():
        if is_setting(name):
            continue
        if len(value) < MIN_REDACTED_LENGTH:
            short[value.lower()] = name
            continue
        for variant in _variants(value):
            names.setdefault(variant.lower(), name)
    ordered = sorted(names, key=len, reverse=True)
    return {"names": names, "short": short, "quoted": _quoted_pattern(short),
            "pattern": re.compile("|".join(standalone(v) for v in ordered), re.IGNORECASE) if ordered else None}


def _pattern():
    key = tuple(sorted(SECRETS.items()))
    if _compiled["key"] != key:
        _compiled.update(key=key, **_compile(SECRETS))
    return _compiled


def _quoted_pattern(values):
    """A short value quoted in a text ('123', "123"): where a short secret is shown in an error or a step."""

    ordered = sorted(values, key=len, reverse=True)
    if not ordered:
        return None
    return re.compile(r"""(["'])(""" + "|".join(re.escape(v) for v in ordered) + r")\1", re.IGNORECASE)


def redact_text(text, found=None, show=reference):
    """text with each known value replaced by show(its name): its ${...} reference, or what the caller shows."""
    found = found or _pattern()
    if not isinstance(text, str):
        return text
    if found["pattern"]:
        text = found["pattern"].sub(lambda m: show(found["names"][m.group(0).lower()]), text)
    if found["quoted"]:
        text = found["quoted"].sub(lambda m: m.group(1) + show(found["short"][m.group(2).lower()]) + m.group(1),
                                   text)
    return text


# ============================================================
# What is a secret value (one rule), and what a model is shown
# ============================================================
#
# NEW-169: the one rule for which values are secret - every model prompt (mask_prompt), the supervisor's prompts and
# findings, the learning store and a build report read it (known_values):
#   - this process's registry: credentials and secrets files, ${env:...}, QE_SECRET_* and the values a caller or an
#     answer named (remember_prompt_value);
#   - the value of a data field (a column, a JSON key, a "name: value" / "name=value" pair) whose name is secret by
#     is_secret_field;
#   - what a step types into a secret element (is_secret_element: a password-type field, or one the recorder or the
#     crawler marked as masked), also when the value is written in the step's own words.
# Never a value picked because a step's words sound secret: a checked text such as "Passcode sent" is shown as written.

PROMPT_VALUES = set()         # this process: values a caller said are secret (remember_prompt_value)
PLACEHOLDER = "[SECRET_{n}]"
MIN_PROMPT_LENGTH = 3         # shorter values are left (a "1" would hide every step number)
STEP_TEXT_KEYS = ("description", "capability", "step", "action", "name", "label", "field", "keyword", "title")
STEP_VALUE_KEYS = ("data", "data_value", "entered_value", "value", "expected_value")
ELEMENT_NAME_KEYS = ("text", "accessible_name", "placeholder", "label", "name", "id", "aria-label", "title")
_QUOTED = re.compile(r"""(["'])([^"'\n]{1,200}?)\1""")
# "password: x", "api_key=x": a field's name, then its value (looked for at every place: zero width)
_SAID = re.compile(r"""(?=\b([A-Za-z][\w-]{0,40})\s*[:=]\s*(['"]?)([^\s'",;)}\]]+)\2)""")


def remember_prompt_value(value):
    if value is not None and len(str(value)) >= MIN_PROMPT_LENGTH:
        PROMPT_VALUES.add(str(value))


def is_secret_element(element):
    """Whether an element (a scan's, a merged one, a step's chosen one; its "attributes" or a nested "element" too)
    is a secret field: a password-type field, or one the recorder or the crawler marked as masked."""

    if not isinstance(element, dict):
        return False
    inner = element.get("element") if isinstance(element.get("element"), dict) else {}
    for item in (element, inner):
        attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        if item.get("masked") is True or any(str(kind or "").strip().lower() in PASSWORD_TYPES
                                             for kind in (item.get("type"), attributes.get("type"))):
            return True
    return False


def _element_names(element):
    """The words an element is known by (its label, name, placeholder ...), lower case: a step's quoted words that
    name the field are not the value typed into it."""

    names = set()
    for item in (element, element.get("element") if isinstance(element.get("element"), dict) else {}):
        attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        for source in (item, attributes):
            names |= {" ".join(str(source[k]).lower().split()) for k in ELEMENT_NAME_KEYS
                      if isinstance(source.get(k), str) and source[k].strip()}
    return names


def step_secret_values(step, element=None):
    """The values a step types into a secret element (element, else the step's own "element" when it is one): its
    value fields and the quoted values of its words, except the words naming the field and ${...} references."""

    if not isinstance(step, dict):
        return set()
    element = element if isinstance(element, dict) else step.get("element")
    if not is_secret_element(element):
        return set()
    found = {str(step[k]) for k in STEP_VALUE_KEYS
             if isinstance(step.get(k), (str, int, float)) and not isinstance(step.get(k), bool)}
    names = _element_names(element)
    for key in STEP_TEXT_KEYS:
        if isinstance(step.get(key), str):
            found.update(inner for _, inner in _QUOTED.findall(step[key])
                         if " ".join(inner.lower().split()) not in names)
    return {value for value in found if value.strip() and not SECRET_REF_RE.fullmatch(value.strip())}


def remember_step_secrets(step, element):
    """A step found to type into a secret element (the route's binding, the locator's choice): its values are
    secret for every later prompt of this process, wherever they stand."""

    for value in step_secret_values(step, element):
        remember_prompt_value(value)


def _walk(item, found):
    if isinstance(item, list):
        for each in item:
            _walk(each, found)
    if not isinstance(item, dict):
        return
    found |= step_secret_values(item)
    if is_secret_element(item) and not isinstance(item.get("element"), dict):
        found.update(str(item[k]) for k in VALUE_KEYS if isinstance(item.get(k), (str, int, float))
                     and not isinstance(item.get(k), bool))
    for key, value in item.items():
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            if is_secret_field(key):
                found.add(str(value))
        else:
            _walk(value, found)


def known_values(data=None, steps=()):
    """
    The secret values by the one rule (see above): the registry's (not an authenticator's settings), QE_SECRET_*,
    remember_prompt_value's, and in `data` / `steps` (any nesting) the values of secret-named fields and what a step
    types into a secret element. Values shorter than 2 characters are left; a caller may ask for longer.
    """

    found = {value for name, value in SECRETS.items() if not is_setting(name)}
    found |= {value for name, value in os.environ.items() if name.startswith("QE_SECRET_")}
    found |= PROMPT_VALUES
    _walk(data, found)
    _walk(list(steps or ()), found)
    return {value for value in found if len(value.strip()) > 1}


def _json_blocks(text):
    """The JSON objects / lists the text holds on lines of their own (a prompt's steps, data, scans)."""

    decoder, found, at = json.JSONDecoder(), [], 0
    for match in re.finditer(r"(?m)^[ \t]*([\[{])", text):
        if match.start(1) < at:
            continue
        try:
            item, end = decoder.raw_decode(text, match.start(1))
        except ValueError:
            continue
        found.append(item)
        at = end
    return found


def prompt_secrets(text):
    """The secret values a prompt holds, by the one rule (known_values over its JSON blocks) and its "name: value"
    pairs whose name is secret - and, as long as no stage has tied a step to its field yet, the fallback of a step
    whose words name a secret (report_step_values, unbound steps only) and the quoted values of a plain line about a
    secret: a prompt built before the route binds the step's field (the route's own chooser) must not carry a
    password written in the step (SEC-69). Once a step's element is known the one rule alone decides, so a checked
    notice such as "Passcode sent" on an ordinary element is sent as written (NEW-142, NEW-169)."""

    text = str(text or "")
    blocks = _json_blocks(text)
    found = known_values(blocks)
    report_step_values(blocks, found, unbound_only=True)
    for line in text.splitlines():
        if is_secret_field(line) and not line.lstrip().startswith(("{", "[", '"')):
            found.update(inner for _, inner in _QUOTED.findall(line))
    found |= {value for key, _, value in _SAID.findall(text) if is_secret_field(key)}
    return {value for value in found if len(value.strip()) >= MIN_PROMPT_LENGTH}


def whole_pattern(values):
    """A pattern finding each of values where it stands whole (NEW-142), longest first. NEW-180: the boundary is
    judged on the value's own first and last characters - an end that is a letter, digit or underscore must not have
    one beside it, a punctuation end needs nothing: "p@ss!" is found in "p@ss!x", "Pass1" is not in "Pass12"."""

    parts = []
    for value in sorted({str(v) for v in values or () if str(v).strip()}, key=len, reverse=True):
        parts.append((r"(?<!\w)" if re.match(r"\w", value) else "") + re.escape(value)
                     + (r"(?!\w)" if re.search(r"\w$", value) else ""))
    return re.compile("|".join(parts)) if parts else None


def mask_prompt(text):
    """(text with each secret value replaced by a placeholder, {placeholder: value}): what is sent to a model.
    A value is found as typed and as JSON writes it, where it stands whole (whole_pattern)."""

    text, hidden = str(text or ""), {}
    for value in sorted(prompt_secrets(text), key=len, reverse=True):
        pattern = whole_pattern({value, json.dumps(value)[1:-1]})
        placeholder = PLACEHOLDER.format(n=len(hidden) + 1)
        text, count = pattern.subn(placeholder, text)
        if count:
            hidden[placeholder] = value
    return text, hidden


def restore_answer(text, hidden):
    """A model's answer (JSON text) with the placeholders mask_prompt gave put back: a plan that repeats the value
    it was asked to type types the real one."""

    if not isinstance(text, str):
        return text
    for placeholder, value in hidden.items():
        if placeholder in text:
            remember_prompt_value(value)      # a later prompt that carries it under a neutral key masks it too
        text = text.replace(placeholder, json.dumps(value)[1:-1])
    return text


def redact(data):
    """data with every secret value in its strings replaced by its reference."""

    found = _pattern()
    if not found["pattern"] and not found["short"]:
        return data

    def clean(item, key=None):
        if isinstance(item, str):
            if key in VALUE_KEYS and item.strip().lower() in found["short"]:
                return reference(found["short"][item.strip().lower()])
            return redact_text(item)
        if isinstance(item, list):
            return [clean(i) for i in item]
        if isinstance(item, dict):
            return {k: clean(i, k) for k, i in item.items()}
        return item

    return clean(data)


TEXT_SUFFIXES = (".html", ".htm", ".xml", ".json", ".jsonl", ".txt", ".log", ".csv", ".md", ".robot")
MAX_FILE_BYTES = 64 * 1024 * 1024


def redact_files(folder, values=(), suffixes=TEXT_SUFFIXES, tree=True, mask=None):
    """RES-A: after a run, the known secret values (this process's, as the application's config and credentials
    loaded them, and `values`: the run's own, such as the secret data columns' values) are replaced by their
    reference in the text files the run wrote under `folder` (all below it when `tree`), before anything serves
    them. A value is found as typed and as HTML, XML, JSON and URL writing it. A packed file (a Playwright HTML
    report keeps its data zipped) holds none of them as text, so it is changed only where nothing is packed:
    keep secrets out of it when it is written. mask: written in place of a value instead of its reference. Returns the names (relative) of the files changed."""

    folder = Path(folder)
    extra = {f"run.{n}": str(v) for n, v in enumerate(values or ()) if v is not None and str(v) != ""}
    found = _compile({**SECRETS, **extra})
    if not (found["pattern"] or found["quoted"]) or not folder.is_dir():
        return []
    changed = []
    root = folder.resolve()
    for path in sorted(folder.rglob("*") if tree else folder.iterdir()):
        try:
            # a link (or a file reached through one) may point outside the run's folder: never rewrite it
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            if path.suffix.lower() not in suffixes or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            raw = path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        clean = redact_text(text, found, (lambda _name: mask) if mask else reference)
        if clean != text:
            try:
                path.write_bytes(clean.encode("utf-8"))
            except OSError:
                continue
            changed.append(path.relative_to(folder).as_posix())
    return changed


TYPED_SECRETS_FILE = ".typed-secrets.jsonl"     # DEC-32: what the generated tests write (their runtimes' web_common /
TYPED_SECRETS_DIR_VARIABLE = "QE_TYPED_SECRETS_DIR"     # webCommon use these names; a test checks they agree)


def typed_secret_files(folder, tree=True):
    """The files of typed secrets a run's tests wrote in the folder or below it (tree: else only in the folder itself;
    never through a link)."""

    folder = Path(folder)
    if not folder.is_dir():
        return []
    root = folder.resolve()
    return [p for p in sorted(folder.rglob(TYPED_SECRETS_FILE) if tree else folder.glob(TYPED_SECRETS_FILE))
            if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root)]


def typed_secret_values(folder, tree=True):
    """DEC-32: the values the run's tests typed into password / secret fields ({"field", "value"} per line of each
    file), for the run's masked set. A value shorter than MIN_PROMPT_LENGTH is left (it would hide every count)."""

    values = set()
    for path in typed_secret_files(folder, tree):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in lines:
            try:
                value = json.loads(line).get("value")
            except (ValueError, AttributeError):
                continue
            if isinstance(value, str) and len(value.strip()) >= MIN_PROMPT_LENGTH:
                values.add(value)
    return values


def drop_typed_secrets(folder):
    """Deletes the files of typed secrets once the run's results have been masked with them."""

    for path in typed_secret_files(folder):
        try:
            path.unlink()
        except OSError:
            path.write_text("", encoding="utf-8")


def mask_password_fields(scan):
    """A scan with the value of every password field blanked: what a person typed there is never written, known
    secret or not (a test run's own data)."""

    def clean(item):
        if isinstance(item, list):
            return [clean(i) for i in item]
        if not isinstance(item, dict):
            return item
        out = {k: clean(v) for k, v in item.items()}
        attributes = out.get("attributes") if isinstance(out.get("attributes"), dict) else {}
        kind = str(attributes.get("type") or out.get("type") or "").lower()
        if kind in PASSWORD_TYPES:
            for k in VALUE_KEYS:
                if out.get(k):
                    out[k] = "********"
                if attributes.get(k):
                    attributes[k] = "********"
        return out

    return clean(scan)


def clean_scan(scan, config=None):
    """What a scan taken outside a crawl is written as: password fields blanked and known secrets hidden."""

    if config is not None:
        load_config(config)
    return redact(mask_password_fields(scan))


# ============================================================
# What a build report and an error page keep
# ============================================================

MASK = "********"


def data_secret_values(data=None):
    """
    The secret values a build report hides besides the registry's references: the one rule (known_values) over the
    test case's JSON, and - only here - the values of a raw step whose words name a secret (report_step_values).
    A report may fail before the locate stage knows a step's field (the raw test case has no element), and a report
    is read by people only: hiding a plain value there costs a word, showing a password cannot be undone. Never used
    for prompts, the supervisor or the learning store (NEW-169). At least MIN_PROMPT_LENGTH characters.
    """

    found = known_values(data)
    report_step_values(data, found)
    return {value for value in found if len(value.strip()) >= MIN_PROMPT_LENGTH}


def report_step_values(item, found, unbound_only=False):
    """The one fallback for a step whose field is not known yet (a build report's data_secret_values, and with
    unbound_only a prompt's prompt_secrets for steps no stage has tied to an element yet): the value fields and the
    quoted values of a step whose words name a secret."""

    if isinstance(item, list):
        for each in item:
            report_step_values(each, found, unbound_only)
    if not isinstance(item, dict):
        return
    if (any(isinstance(item.get(k), str) and is_secret_field(item[k]) for k in STEP_TEXT_KEYS)
            and not (unbound_only and isinstance(item.get("element"), dict))):
        found.update(str(item[k]) for k in STEP_VALUE_KEYS
                     if isinstance(item.get(k), (str, int, float)) and not isinstance(item.get(k), bool))
        found.update(inner for k in STEP_TEXT_KEYS if isinstance(item.get(k), str)
                     for _, inner in _QUOTED.findall(item[k])
                     if not SECRET_REF_RE.fullmatch(inner.strip()))
    for value in item.values():
        if isinstance(value, (list, dict)):
            report_step_values(value, found, unbound_only)


def mask_values(data, values):
    """data with each of values in its strings as MASK: found as typed, URL-encoded and HTML-escaped, where it stands
    alone (standalone: a number secret is never cut out of a longer number, a log's timestamp or an id); one shorter
    than MIN_REDACTED_LENGTH only as a whole string or quoted."""

    long_values, short = set(), set()
    for value in values or ():
        value = str(value)
        if len(value) >= MIN_REDACTED_LENGTH:
            long_values |= _variants(value)
        elif value.strip():
            short.add(value)
    pattern = re.compile("|".join(standalone(v) for v in sorted(long_values, key=len, reverse=True))) \
        if long_values else None
    quoted = _quoted_pattern(short)

    def clean(item):
        if isinstance(item, str):
            if item.strip() in short:
                return MASK
            if pattern:
                item = pattern.sub(MASK, item)
            return quoted.sub(lambda m: m.group(1) + MASK + m.group(1), item) if quoted else item
        if isinstance(item, list):
            return [clean(i) for i in item]
        if isinstance(item, dict):
            return {k: clean(i) for k, i in item.items()}
        return item

    return clean(data) if (pattern or quoted) else data


HIDDEN = "<secret>"           # what a supervisor prompt and the learning store show in place of a secret value


def mask_whole(data, values, mark=HIDDEN):
    """
    data (a str, list or dict) with each of values as `mark` where it stands whole (whole_pattern): never inside a
    longer word - "Pass12" is not the secret "Pass1", and masking part of a word would show the rest. One shared
    function for the supervisor's prompts and findings and the learning store.
    """

    pattern = whole_pattern(values)
    if not pattern:
        return data

    def clean(item):
        if isinstance(item, str):
            return pattern.sub(mark, item)
        if isinstance(item, list):
            return [clean(i) for i in item]
        if isinstance(item, dict):
            return {k: clean(i) for k, i in item.items()}
        return item

    return clean(data)


def redact_report(report, test_case=None):
    """A build report as it is written and printed (run_report.json: its error, traceback and failure cause too),
    and a build's stage log (build_common.clean_log: report is then the log's text): known secrets as their
    references (redact), the test's secret data and QE_SECRET_* values as MASK. The one value set of a build."""

    return mask_values(redact(report), data_secret_values(test_case))


_INPUT_TAG = re.compile(r"<(input|meta)\b[^>]*>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""([\w:-]+)\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+)""")


def clean_html(text):
    """A page's HTML as an error snapshot keeps it: the value of every hidden, password or secret-named input
    (a CSRF token, a session key, a typed password) and the content of a secret-named meta tag blanked."""

    def clean(match):
        tag = match.group(0)
        attributes = {name.lower(): value.strip("\"'") for name, value in _ATTRIBUTE.findall(tag)}
        named = attributes.get("name") or attributes.get("id") or attributes.get("property") or ""
        if match.group(1).lower() == "meta":
            secret, key = is_secret_field(named), "content"
        else:
            secret = attributes.get("type", "").lower() in PASSWORD_TYPES + ("hidden",) or is_secret_field(named)
            key = "value"
        if not secret:
            return tag
        return _ATTRIBUTE.sub(lambda a: f'{a.group(1)}=""' if a.group(1).lower() == key else a.group(0), tag)

    return _INPUT_TAG.sub(clean, text) if isinstance(text, str) else text


# "password: x", "api key = x", "client secret is x": up to three words, then the value (looked for at every word:
# zero width, so "failed: password=x" finds the password's value too)
_SAID_IN_TEXT = re.compile(r"""(?=\b((?:[A-Za-z][\w-]{0,40}[ \t]+){0,2}[A-Za-z][\w-]{0,40})(\s*[:=]\s*|\s+is\s+)"""
                           r"""(['"]?)([^\s'",;]+)\3)""")


def mask_said(text, mark="***"):
    """text with the value of every "<secret word>: value" form (the shared rule over the words before it) as
    mark: a failure message or log line shown or sent on without knowing the value itself."""

    text, spans = str(text or ""), []
    for match in _SAID_IN_TEXT.finditer(text):
        if is_secret_field(match.group(1)) and not any(a <= match.start(4) < b for a, b in spans):
            spans.append(match.span(4))
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + mark + text[end:]
    return text


# What a typed value looks like in a failure message or a step's words: a card number, a PIN / CVV said by its
# word, and a value typed into a field the shared rule names a secret ("fill('#password', 'x')", "Fill Text  #pin  1",
# "type 'x' into the password field"). Used where a message or log line is shown or sent on (the triage screen and
# its model prompt) without knowing the value itself.
_CARD_RUN = re.compile(r"(?<![\w.-])(?:\d[ -]?){12,18}\d(?![\w.-])")
_CODE_NUMBER = re.compile(r"""(\b(?:cvv2?|cvc2?|cvn|pin(?: code)?|passcode|security code)\b["']?\s*(?:[:=]|is|was|of)?\s*["']?)(\d{3,8})\b""",
                          re.IGNORECASE)
_TYPING = r"(?:fill|type|input|press_?sequentially|fill text|type text|input text|input password|fill secret|type secret)"
_TYPED_CALL = re.compile(r"""(\b""" + _TYPING + r"""\w*\s*\(\s*(["'])([^"']*)\2\s*,\s*)(["'])(.*?)\4""", re.IGNORECASE)
_TYPED_ROBOT = re.compile(r"(\b" + _TYPING + r"(?: {2,}|\t)(\S+)(?: {2,}|\t))([^\s].*?)(?=$| {2,}|\t)",
                          re.IGNORECASE | re.MULTILINE)
_TYPED_PROSE = re.compile(r"""(\b(?:type|enter|fill|input)\s+)(["'])([^"']+)\2(\s+(?:in|into)\s+(?:the\s+)?)([A-Za-z][\w -]{0,40}?)(?=\s+(?:field|box|input)\b|[.,;:]|$)""",
                          re.IGNORECASE | re.MULTILINE)


def _luhn(digits):
    total = 0
    for index, digit in enumerate(reversed(digits)):
        number = int(digit)
        if index % 2:
            number = number * 2 - 9 if number > 4 else number * 2
        total += number
    return total % 10 == 0


_CARD_WORD = re.compile(r"(?:card|credit|debit|visa|master ?card|amex|payment|\bpan\b)[^0-9]{0,24}$", re.IGNORECASE)
# issuer prefix and length: Visa 16 / 19, Mastercard 16, American Express 15, Discover 16, Diners 14, JCB 16
_CARD_ISSUER = re.compile(r"^(?:4(?:\d{15}|\d{18})|5[1-5]\d{14}|2(?:2[2-9]\d|[3-6]\d\d|7[01]\d|720)\d{12}|3[47]\d{13}"
                          r"|6011\d{12}|65\d{14}|3(?:0[0-5]|[68]\d)\d{11}|35\d{14})$")


def _card_like(text, match, digits):
    """A digit run that passes the card check is a card number when it is written as one: grouped with spaces or
    dashes, after a card / payment word, or with an issuer's prefix and length. A plain long number (a timestamp, an
    order id) stays."""

    return bool(re.search(r"[ -]", match.group(0)) or _CARD_WORD.search(text[:match.start()][-40:])
                or _CARD_ISSUER.match(digits))


def mask_secret_forms(text, mark="***"):
    """text with, as mark: a card number (13 to 19 digits that pass the card check), the digits after a PIN / CVV
    word, and the value typed into a field the shared rule names a secret (see above)."""

    text = str(text or "")

    def card(match):
        digits = re.sub(r"\D", "", match.group(0))
        return mark if 13 <= len(digits) <= 19 and _luhn(digits) and _card_like(text, match, digits) else match.group(0)

    text = _CARD_RUN.sub(card, text)
    text = _CODE_NUMBER.sub(lambda m: m.group(1) + mark, text)
    text = _TYPED_CALL.sub(lambda m: m.group(1) + m.group(4) + mark + m.group(4) if is_secret_field(m.group(3))
                           else m.group(0), text)
    text = _TYPED_ROBOT.sub(lambda m: m.group(1) + mark if is_secret_field(m.group(2)) else m.group(0), text)
    return _TYPED_PROSE.sub(lambda m: m.group(1) + m.group(2) + mark + m.group(2) + m.group(4) + m.group(5)
                            if is_secret_field(m.group(5)) else m.group(0), text)
