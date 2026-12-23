"""
Locators: where a selector's value is written in a project's files,
whatever way the framework keeps its locators - found from the value
itself, so no file layout is built in:

    JSON                any depth: {"pay": "#pay"}, {"login": {"email": "#e"}},
                        {"pay": {"primary": "#pay", "fallbacks": ["text=Pay"]}}, lists
    YAML                key: value and - value lines (block style), plain or quoted
    .properties / .ini / .env / .cfg
                        key = value lines
    code                a quoted string ('...', "...", `...`) in TypeScript,
                        JavaScript, Python (a Robot variable file too) ...

A place is where the value is written once:

    {"file", "line", "column", "kind": json | yaml | properties | literal,
     "text": the characters written (quotes and escapes included),
     "name": what the framework calls the locator (its key or variable:
             "payButton", "PAY_BUTTON") - evidence of what the element is,
     "path": the whole key path ("checkout.payButton.primary"),
     "group": the other selectors written for the same element (its
              fallbacks or its primary), in the order written}

One element's group: the strings of one list, and the entries of a
mapping all of whose keys are group keys (config locators.group_keys:
primary, fallback, fallbacks ... - any name a framework uses is added
there). A mapping with other keys holds different elements: no group.

The files searched: config playwright.accept.files (globs) under the
folder the run started in, skipping playwright.accept.skip.

Usage:
    finder = Finder(root, config)
    places = finder.places("#pay-old")          # [] when it is not written as one value
    name, group = finder.named("#pay-old")      # (None, []) unless written exactly once
"""

import json
import os
import re
from pathlib import Path


# ============================================================
# Configuration
# ============================================================

MAX_FILE_BYTES = 2_000_000
OUTPUT_FOLDER = "selfheal"          # records.FOLDER: a run's records and report, never a place a locator is kept
QUOTES = ('"', "'", "`")
YAML_SUFFIXES = (".yaml", ".yml")
PROPERTIES_SUFFIXES = (".properties", ".ini", ".env", ".cfg", ".conf")
MAX_MEMBERS = 50                    # strings read around a value in a code list
BLOCK_CHARS = 2000                  # how far a code mapping's braces are looked for
ASSIGNED = re.compile(r"""([A-Za-z_$][\w$]*)["'`]?\s*(?::\s*[\w.\[\], |<>]*?=|[:=])\s*$""")
YAML_LINE = re.compile(r"^(?P<indent>\s*)(?P<item>-\s+)?(?:(?P<key>[^\s#'\"][^:#]*?|'[^']*'|\"[^\"]*\")\s*:(?:\s+|$))?"
                       r"(?P<rest>.*)$")
PROPERTY_LINE = re.compile(r"^(?P<lead>\s*(?:export\s+)?)(?P<key>[\w.\-]+)(?P<sep>\s*[=:]\s*)(?P<rest>.*?)\s*$")
YAML_PLAIN_UNSAFE = re.compile(r"^[\s#&*!|>'\"%@`{}\[\],?:-]|:\s|\s#|\s$|^$")


def settings_of(config):
    return ((config or {}).get("playwright") or {}).get("accept") or {}


def group_keys_of(config):
    return {str(key).lower() for key in ((config or {}).get("locators") or {}).get("group_keys") or []}


# ============================================================
# How a value is written
# ============================================================

def encoded(value, kind, quote='"'):
    """How the value is written: a JSON string, a quoted string in code, a YAML or properties scalar
    (quote: the quote it had - '' for none)."""

    if kind == "json":
        return json.dumps(value, ensure_ascii=False)
    if kind == "yaml":
        if quote == '"':
            return json.dumps(value, ensure_ascii=False)
        if quote == "'" or YAML_PLAIN_UNSAFE.search(value):
            return "'" + value.replace("'", "''") + "'"
        return value
    if kind == "properties":
        if quote:
            return quote + value.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote
        return value
    escaped = value.replace("\\", "\\\\").replace(quote, "\\" + quote)
    if quote == "`":
        escaped = escaped.replace("${", "\\${")
    return quote + escaped + quote


def decoded(written):
    """A quoted string of the code as its value (the reverse of encoded for a literal)."""

    quote, body = written[0], written[1:-1]
    return re.sub(r"\\(.)", lambda m: m.group(1) if m.group(1) in (quote, "\\", "$") else m.group(0), body)


def line_of(text, offset):
    return text.count("\n", 0, offset) + 1


def column_of(text, offset):
    return offset - (text.rfind("\n", 0, offset) + 1)


def label_of(path, group_keys):
    """What names the locator in its key path: the last key that is not a list position nor a group key."""

    for part in reversed(path):
        if not str(part).isdigit() and str(part).lower() not in group_keys:
            return str(part)
    return str(path[-1]) if path else None


# ============================================================
# JSON
# ============================================================

def json_paths(data, value, path=()):
    """The key paths in the JSON data whose string value is the value, in the order written."""

    if isinstance(data, dict):
        for key, item in data.items():
            yield from json_paths(item, value, path + (str(key),))
    elif isinstance(data, list):
        for index, item in enumerate(data):
            yield from json_paths(item, value, path + (str(index),))
    elif isinstance(data, str) and data == value:
        yield path


def is_group(mapping, group_keys):
    """True for a mapping that is one element's selectors: every key a group key, each a string or a list of them."""

    return bool(mapping) and all(str(key).lower() in group_keys and (isinstance(item, str) or (
        isinstance(item, list) and item and all(isinstance(entry, str) for entry in item)))
        for key, item in mapping.items())


def node_at(data, path):
    for part in path:
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def json_group(data, path, group_keys):
    """The other selectors of the element at path (see the module docstring)."""

    if not path:
        return []
    parent = node_at(data, path[:-1])
    members = None
    if isinstance(parent, list) and all(isinstance(entry, str) for entry in parent):
        members = [(path[:-1] + (str(index),), entry) for index, entry in enumerate(parent)]
        above = node_at(data, path[:-2]) if len(path) >= 2 else None
        if isinstance(above, dict) and is_group(above, group_keys):
            parent, path = above, path[:-1]
            members = None
    if members is None and isinstance(parent, dict) and is_group(parent, group_keys):
        members = []
        for key, item in parent.items():
            if isinstance(item, str):
                members.append((path[:-1] + (str(key),), item))
            else:
                members += [(path[:-1] + (str(key), str(index)), entry) for index, entry in enumerate(item)]
    return members or []


def json_places(text, value, group_keys):
    try:
        data = json.loads(text)
    except ValueError:
        return []
    paths = list(json_paths(data, value))
    written = encoded(value, "json")
    matches = list(re.finditer(re.escape(written), text))
    if not paths or len(matches) != len(paths):         # the same characters as a key, or written with other escapes
        return []
    found = []
    for path, match in zip(paths, matches):
        group = [entry for where, entry in json_group(data, path, group_keys) if where != path]
        found.append({"kind": "json", "text": written, "offset": match.start(), "name": label_of(path, group_keys),
                      "path": ".".join(path), "group": group})
    return found


# ============================================================
# YAML (block style, read line by line: no YAML library is needed)
# ============================================================

def yaml_scalar(rest):
    """(value, written text, quote) of a line's scalar, or None (nothing, a nested block, flow style)."""

    rest = rest.strip()
    if not rest or rest[0] in "#[{|>&*!":
        return None
    if rest[0] in "'\"":
        quote = rest[0]
        pattern = r"'(?:[^']|'')*'" if quote == "'" else r'"(?:[^"\\]|\\.)*"'
        match = re.match(pattern, rest)
        if not match or rest[match.end():].strip()[:1] not in ("", "#"):
            return None
        written = match.group(0)
        if quote == "'":
            return written[1:-1].replace("''", "'"), written, quote
        try:
            return json.loads(written), written, quote
        except ValueError:
            return None
    written = re.split(r"\s+#", rest, maxsplit=1)[0].rstrip()
    return written, written, ""


def yaml_lines(text):
    """Each line that holds something: {"indent", "item", "key", "scalar", "empty", "start"} - indent: of its
    dash or key; depth: of the key after a dash; empty: nothing follows the key; start: where its scalar begins."""

    lines, offset = [], 0
    for line in text.split("\n"):
        stripped = line.rstrip("\r")
        match = YAML_LINE.match(stripped)
        if match and stripped.strip() and not stripped.lstrip().startswith(("#", "---", "...")):
            key, rest = match.group("key"), match.group("rest")
            scalar = yaml_scalar(rest)
            indent = len(match.group("indent"))
            lines.append({
                "indent": indent, "item": bool(match.group("item")),
                "key": key.strip().strip("'\"") if key else None, "scalar": scalar,
                "empty": not rest.strip() or rest.strip().startswith("#"),
                "depth": indent + len(match.group("item") or ""),
                "start": offset + match.start("rest") + len(rest) - len(rest.lstrip()) if scalar else None,
            })
        offset += len(line) + 1
    return lines


def yaml_read(text):
    """
    (data, leaves): the file's mappings, lists and strings as JSON would
    hold them, and each string's (path, value, written, quote, offset).
    What is not block style (flow lists, multi-line strings) is left out.
    """

    root, stack, pending, leaves = None, [], None, []

    def key_line(mapping, path, line):
        nonlocal pending
        if line["scalar"]:
            mapping[line["key"]] = line["scalar"][0]
            leaves.append((path + (line["key"],),) + line["scalar"] + (line["start"],))
        elif line["empty"]:
            pending = (mapping, line["key"], path + (line["key"],), line["depth"] if line["item"] else line["indent"])
        else:
            mapping[line["key"]] = None

    for line in yaml_lines(text):
        if pending:
            mapping, key, path, indent = pending
            pending = None
            if line["indent"] > indent or (line["item"] and line["indent"] == indent):
                child = [] if line["item"] else {}
                mapping[key] = child
                stack.append({"indent": line["indent"], "node": child, "path": path})
            else:
                mapping[key] = None
        if root is None:
            if not line["item"] and not line["key"]:
                continue
            root = [] if line["item"] else {}
            stack.append({"indent": line["indent"], "node": root, "path": ()})
        is_list = line["item"]
        while stack and (stack[-1]["indent"] > line["indent"] or (
                stack[-1]["indent"] == line["indent"] and isinstance(stack[-1]["node"], list) != is_list)):
            stack.pop()
        if not stack or stack[-1]["indent"] != line["indent"] or isinstance(stack[-1]["node"], list) != is_list:
            continue                        # a line that continues a string, or a layout not read here
        top = stack[-1]
        if not is_list:
            if line["key"]:
                key_line(top["node"], top["path"], line)
            continue
        position = top["path"] + (str(len(top["node"])),)
        if line["key"]:                     # "- key: value": a mapping in the list
            child = {}
            top["node"].append(child)
            stack.append({"indent": line["depth"], "node": child, "path": position})
            key_line(child, position, line)
        elif line["scalar"]:
            top["node"].append(line["scalar"][0])
            leaves.append((position,) + line["scalar"] + (line["start"],))
        else:
            top["node"].append(None)
    if pending:
        pending[0][pending[1]] = None
    return root, leaves


def yaml_places(text, value, group_keys):
    data, leaves = yaml_read(text)
    found = []
    for path, found_value, written, quote, offset in leaves:
        if found_value != value:
            continue
        group = [entry for where, entry in json_group(data, path, group_keys) if where != path]
        found.append({"kind": "yaml", "text": written, "offset": offset, "name": label_of(path, group_keys),
                      "path": ".".join(path), "group": group, "quote": quote})
    return found


# ============================================================
# key = value files
# ============================================================

def property_value(rest):
    """(value, written, quote) of a key = value line's value."""

    if len(rest) >= 2 and rest[0] in "'\"" and rest[-1] == rest[0]:
        return decoded(rest), rest, rest[0]
    return rest, rest, ""


def properties_places(text, value, group_keys):
    entries, offset = [], 0
    for line in text.split("\n"):
        stripped = line.rstrip("\r")
        match = PROPERTY_LINE.match(stripped)
        if match and not stripped.lstrip().startswith(("#", "!", ";", "[")) and match.group("rest"):
            found_value, written, quote = property_value(match.group("rest"))
            entries.append({"key": match.group("key"), "value": found_value, "written": written, "quote": quote,
                            "offset": offset + match.start("rest")})
        offset += len(line) + 1
    found = []
    for entry in entries:
        if entry["value"] != value:
            continue
        parts = entry["key"].split(".")
        group = []
        if len(parts) > 1 and parts[-1].lower() in group_keys:     # pay.primary, pay.fallback: one element
            prefix = ".".join(parts[:-1]) + "."
            group = [other["value"] for other in entries if other is not entry and other["key"].startswith(prefix)
                     and other["key"][len(prefix):].lower() in group_keys]
        found.append({"kind": "properties", "text": entry["written"], "offset": entry["offset"],
                      "name": label_of(parts, group_keys), "path": entry["key"], "group": group,
                      "quote": entry["quote"]})
    return found


# ============================================================
# Code: a quoted string
# ============================================================

def literal_before(text, end):
    """(start, value) of the quoted string ending just before `end` (its closing quote at end - 1), or None."""

    quote = text[end - 1]
    index = end - 2
    while index >= 0:
        if text[index] == quote:
            slashes = 0
            while index - 1 - slashes >= 0 and text[index - 1 - slashes] == "\\":
                slashes += 1
            if slashes % 2 == 0:
                return index, decoded(text[index:end])
        elif text[index] == "\n" and quote != "`":
            return None
        index -= 1
    return None


def literal_after(text, start):
    """(end, value) of the quoted string starting at `start`, or None."""

    quote = text[start]
    index = start + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == quote:
            return index + 1, decoded(text[start:index + 1])
        if text[index] == "\n" and quote != "`":
            return None
        index += 1
    return None


def list_around(text, start, end):
    """(position of its "[", the other strings) when the string at start..end is a member of a list of strings."""

    before, index = [], start
    while len(before) <= MAX_MEMBERS:
        index -= 1
        while index >= 0 and text[index] in " \t\r\n,":
            index -= 1
        if index < 0:
            return None
        if text[index] == "[":
            opener = index
            break
        if text[index] not in QUOTES:
            return None
        found = literal_before(text, index + 1)
        if not found:
            return None
        index = found[0]
        before.insert(0, found[1])
    else:
        return None
    after, index = [], end
    while len(after) <= MAX_MEMBERS:
        while index < len(text) and text[index] in " \t\r\n,":
            index += 1
        if index >= len(text):
            return None
        if text[index] == "]":
            return opener, before + after
        if text[index] not in QUOTES:
            return None
        found = literal_after(text, index)
        if not found:
            return None
        index = found[0]
        after.append(found[1])
    return None


def assigned_name(text, position):
    """The name the value at `position` is given: PAY = ..., pay: ..., "pay": ..., const pay = ...; or None."""

    line_start = text.rfind("\n", 0, position) + 1
    match = ASSIGNED.search(text[line_start:position])
    return match.group(1) if match else None


def mapping_around(text, start, group_keys):
    """
    (name, the other strings) when the string at `start` is an entry of a
    code mapping that is one element's group ({ primary: '#a', fallbacks:
    ['text=A'] }): the mapping's own name, and its other selectors.
    """

    opener = text.rfind("{", max(0, start - BLOCK_CHARS), start)
    closer = text.find("}", start, start + BLOCK_CHARS)
    if opener < 0 or closer < 0 or "}" in text[opener:start]:
        return None
    block = text[opener + 1:closer]
    keys = re.findall(r"""(?:^|[,{\n])\s*["'`]?([A-Za-z_$][\w$]*)["'`]?\s*:""", block)
    if not keys or any(key.lower() not in group_keys for key in keys):
        return None
    members, index = [], opener + 1
    while index < closer and len(members) <= MAX_MEMBERS:
        if text[index] in QUOTES:
            found = literal_after(text, index)
            if not found:
                return None
            if index != start and not re.match(r"\s*:", text[found[0]:closer]):      # not a quoted key
                members.append(found[1])
            index = found[0]
        else:
            index += 1
    return assigned_name(text, opener), members


def literal_places(text, value, group_keys):
    found = []
    for quote in QUOTES:
        written = encoded(value, "literal", quote)
        for match in re.finditer(re.escape(written), text):
            start, end = match.start(), match.end()
            name, group, path = assigned_name(text, start), [], []
            around = list_around(text, start, end)
            position = start
            if around:
                position, group = around
                name = assigned_name(text, position)
            if name and name.lower() in group_keys:
                mapping = mapping_around(text, start, group_keys)
                if mapping:
                    path = [name]
                    name, others = mapping
                    group = list(dict.fromkeys(group + others))
            found.append({"kind": "literal", "text": written, "offset": start,
                          "name": name if name and name.lower() not in group_keys else None,
                          "path": ".".join(([name] if name else []) + path), "group": [g for g in group if g != value]})
    return sorted(found, key=lambda place: place["offset"])


# ============================================================
# The finder
# ============================================================

def places_in(path, text, value, group_keys):
    """The places the value is written in one file's text."""

    suffix = path.suffix.lower()
    if suffix == ".json":
        found = json_places(text, value, group_keys)
    elif suffix in YAML_SUFFIXES:
        found = yaml_places(text, value, group_keys)
    elif suffix in PROPERTIES_SUFFIXES or path.name.lower().startswith(".env"):
        found = properties_places(text, value, group_keys)
    else:
        found = literal_places(text, value, group_keys)
    for place in found:
        offset = place.pop("offset")
        place.update(file=str(path.resolve()), line=line_of(text, offset), column=column_of(text, offset))
    return found


def walk(root, patterns, skip, anywhere=False):
    """The ONE walker of a project's files: the files below root whose path fits one of the globs (** for any
    folders, * inside a name), leaving out the folders named in skip (pruned, never entered). anywhere: a glob also
    fits below any folder of root (a framework's own folder inside a larger project). Each file once."""

    skip, seen = set(skip or ()), set()
    wanted = [re.compile(("(?:.*/)?" if anywhere or pattern.startswith("**/") else "") + "".join(
        "(?:.*/)?" if part == "**/" else "[^/]*" if part == "*" else re.escape(part)
        for part in re.split(r"(\*\*/|\*)", pattern[3:] if pattern.startswith("**/") else pattern) if part) + "$")
        for pattern in patterns]
    root = Path(root)
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        rel = Path(folder).relative_to(root).as_posix()
        for name in names:
            relative = name if rel == "." else f"{rel}/{name}"
            if any(w.match(relative) for w in wanted) and (Path(folder) / name) not in seen:
                seen.add(Path(folder) / name)
                yield Path(folder) / name


def files_under(root, config):
    """The files a selector may be written in (playwright.accept.files, skip)."""

    accept = settings_of(config)
    own = {}

    def selfheal_output(path):
        """True for a file under a folder selfheal writes a run's records and report to (wherever it is)."""

        for folder in path.relative_to(root).parents:
            if folder.name == OUTPUT_FOLDER:
                if folder not in own:
                    there = Path(root) / folder
                    own[folder] = (there / "report.json").is_file() or any(there.glob("records-*.jsonl"))
                if own[folder]:
                    return True
        return False

    for path in walk(root, accept.get("files") or [], accept.get("skip") or []):
        if selfheal_output(path):
            continue
        try:
            if path.stat().st_size <= MAX_FILE_BYTES:
                yield path
        except OSError:
            continue


class Finder:
    """The project's files, read once; where a value is written in them."""

    def __init__(self, root, config):
        self.root, self.config = Path(root or "."), config
        self.group_keys = group_keys_of(config)
        self.texts = None

    def read(self):
        if self.texts is None:
            self.texts = {}
            for path in files_under(self.root, self.config):
                try:
                    self.texts[path] = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
        return self.texts

    def places(self, value):
        """Every place the value is written as one value (see the module docstring)."""

        if not value:
            return []
        found = []
        for path, text in self.read().items():
            if value in text or path.suffix.lower() == ".json":     # JSON may write it with escapes
                found += places_in(path, text, value, self.group_keys)
        return found

    def named(self, value):
        """(the locator's name, its group) when the value is written exactly once; else (None, [])."""

        found = self.places(value)
        if len(found) != 1:
            names = {place["name"] for place in found if place["name"]}
            return (names.pop() if len(names) == 1 else None), []
        return found[0]["name"], found[0]["group"]
