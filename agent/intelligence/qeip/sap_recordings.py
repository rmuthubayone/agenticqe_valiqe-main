"""
SAP recordings (4.3.10): a recording of SAP Automation (the SAP object spy) saved, and turned
into a Robot Framework test of an SAP framework (e.g. <ROOT>\\SAP-Framework)
with its data file.

A recording is the spy's recorded script: per step the statement chosen
(robot[choice], SapGuiLibrary keywords with the recorded values), its element
(id, type, label) and its field (tooltip, name, the value typed: sap_spy.field_info).

Building a test (code only, no model):
  1. Keywords: a run of steps that does what one of the framework's own
     keywords does is replaced by a call of that keyword. Each keyword of the
     framework's resources (Resources/**/*.resource) is read as the SAP GUI
     actions it performs (Run Transaction, Input Text By Tooltip, Click Element
     By Tooltip, Send Vkey...; checks, popups and logging inside it are left
     out); a run of recorded steps with the same actions, the keyword's
     arguments taking the recorded values, becomes "VA03 Display Sales Order
     ${sales_document}". A click of a button whose tooltip ends "(Enter)",
     "(F8)", "(Shift+F3)"... is the same action as Send Vkey of that key. The
     longest keyword wins; at least two actions.
  2. Data: every typed or chosen value becomes a column of the test's data file
     (named after the field's tooltip), read with Get Data at the start of the
     test; a recorded check's expected value becomes a column "Expected <field>";
     a value read from the screen is written back with Set Data (an empty
     column); a password is read with Get Secret (never recorded). A
     transaction code stays in the test.
  3. The suite: the resources of the keywords used (else SAP.resource), Suite
     Setup / Test Teardown as the framework's other suites have them (else SAP
     Suite Setup / SAP Test Teardown), the data file in the framework's
     TEST_DATA_FORMAT (config.json: excel or json) with the Environment and
     Identifier of its common data's first row.
  4. Problems are listed (a step SapGuiLibrary has no keyword for, a value the
     recording did not capture); an existing file is not overwritten unless
     forced; written files are checked with a dry run of the framework.

The test goes into Tests/<folder> (default Tests/SAP, else Tests) under the
name asked; the data row can be edited before writing (values: column ->
value). The last build of a recording is kept on it (last_build: when, the
framework, the files, the dry run). The script being recorded is kept as a
draft on the platform too (data/sap_recordings_draft.json), not only in the
browser.

Usage:
    rec = SapRecordings(paths, frameworks)
    rec.save("Display order", steps); rec.list(); rec.get("display-order")
    rec.build("display-order")                       # preview: {suite, data, files, mapped, problems}
    rec.build("display-order", write=True)           # writes, then dry-runs: {..., written, dry_run}
    rec.build("display-order", folder="SAP/Sales", values={"Sales Document": "2500022683"})
    rec.save_draft(steps); rec.draft()
"""

import json
import os
import re
import subprocess
import time
from pathlib import Path

from qeip.config import read_json, write_json
from qeip.name_words import words as name_words

SEP = "    "
NAME = re.compile(r"[^0-9A-Za-z]+")
SLUG = re.compile(r"[^0-9a-z]+")
SAFE_FILE = re.compile(r'[<>:"/\\|?*]+')
PLACEHOLDER = re.compile(r"\$\{(row|column|menu|value|button_id|password)\}")
FIXED = ("Environment", "Identifier")
FILLER = {"of", "the", "a", "an", "in", "for", "to", "and", "or", "by", "on", "at"}
MAX_VAR_WORDS = 4                     # a long tooltip names the column; its variable keeps the first words
DRY_RUN_TIMEOUT = 180
LINE_LENGTH = 120                     # robocop's line length: a longer call has its arguments on ... lines

# SapGuiLibrary keywords that act on the screen: a framework keyword is matched on these calls only
ACTIONS = {"runtransaction", "inputtextbytooltip", "sapinputtext", "clickelementbytooltip", "sapclickelement",
           "sendvkey", "clicktabbyname", "inputcomboboxbykey", "sapselectcheckbox", "sapunselectcheckbox",
           "sapselectradiobutton", "selecttablerow", "selectnode", "doubleclicknode", "clickcell",
           "doubleclickcell", "clicktoolbarbutton", "selectcontextmenuitem", "inputpassword",
           "doubleclickelement"}
VALUE_ARG = {"inputtextbytooltip": 1, "sapinputtext": 1, "inputcomboboxbykey": 1}   # where the typed value is
KEY = re.compile(r"\((Enter|F(\d{1,2})|Shift\+F(\d{1,2})|Ctrl\+S)\)\s*$", re.I)


# ====================================================================
# Robot statements
# ====================================================================

def norm(keyword):
    return re.sub(r"[\s_]+", "", str(keyword)).lower()


def unescape(arg):
    """A Robot argument as its value (the spy's rf_arg undone)."""
    return str(arg).replace("${SPACE}", " ").replace("${EMPTY}", "").replace("\\\\", "\\")


def escape(text):
    """A value as a Robot argument (as the spy writes them)."""
    text = re.sub(r" {2,}", lambda m: "${SPACE}" * len(m.group(0)), str(text).replace("\\", "\\\\"))
    text = re.sub(r"^ | $", "${SPACE}", text)
    return text or "${EMPTY}"


def wrap(line, indent=SEP):
    """A statement as test lines: one line when it fits LINE_LENGTH, else the keyword (with its assignment) on the
    first line and each argument on a ... line, as robocop format lays it out. Comments stay one line."""
    if len(indent + line) < LINE_LENGTH:                  # robocop format wraps a line of LINE_LENGTH already
        return [indent + line]
    if line.lstrip().startswith("#"):
        head, sep, rest = line.partition(": ")
        return [indent + head + sep.rstrip(), f"{indent}#{SEP}{rest}"] if rest else [indent + line]
    assign, keyword, args = parse(line)
    if keyword is None:
        return [indent + line]
    head = SEP.join(([assign] if assign else []) + [keyword])
    return [indent + head] + [f"{indent}...{SEP}{a}" for a in args]


def parse(line):
    """(assign, keyword, args) of a statement line; (None, None, None) for a comment."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None, None, None
    parts = [p for p in line.split(SEP) if p != ""]
    assign = parts.pop(0) if parts and re.fullmatch(r"\$\{[^}]+\}\s*=?", parts[0]) else None
    return assign, (parts[0] if parts else None), parts[1:]


def vkey(keyword, args):
    """The SAP virtual key a statement presses (Send Vkey n, or a click of a button whose tooltip ends with its
    key), with its window number; else None."""
    k = norm(keyword)
    if k == "sendvkey" and args and str(args[0]).isdigit():
        return int(args[0]), str(args[1]) if len(args) > 1 else "0"
    if k == "clickelementbytooltip" and args:
        m = KEY.search(unescape(args[0]))
        window = re.match(r"wnd\[(\d+)\]", str(args[1])) if len(args) > 1 else None
        if m:
            key = m.group(1).lower()
            n = 0 if key == "enter" else 11 if key == "ctrl+s" else int(m.group(2)) if m.group(2) else int(m.group(3)) + 12
            return n, window.group(1) if window else "0"
    return None


def same_text(a, b):
    return " ".join(unescape(a).split()).casefold() == " ".join(unescape(b).split()).casefold()


# ====================================================================
# the framework's keywords as patterns
# ====================================================================

def arg_name(spec):
    """The variable name of a scalar argument (${order} -> order); None for @{list} / &{dict} arguments."""
    m = re.fullmatch(r"\$\{([^}]+)\}", str(spec))
    return m.group(1) if m else None


def framework_keywords(root):
    """[{name, resource, args: [(name, default|None)], actions: [(keyword, args)]}] of the framework's resources:
    each keyword with the screen actions of its own body (top-level calls of ACTIONS keywords)."""
    from robot.api import get_resource_model
    from robot.api.parsing import ModelVisitor
    out = []
    for path in sorted(Path(root, "Resources").rglob("*.resource")):
        try:
            model = get_resource_model(str(path))
        except Exception:
            continue

        class Visitor(ModelVisitor):
            def visit_Keyword(self, node):
                args, actions = [], []
                for item in node.body:
                    kind = type(item).__name__
                    if kind == "Arguments":
                        for a in item.values:
                            name, _, default = a.partition("=")
                            args.append((name, default if "=" in a else None))
                    elif kind == "KeywordCall" and norm(item.keyword) in ACTIONS:
                        actions.append((item.keyword, list(item.args)))
                if all(arg_name(a) for a, _ in args):      # list / dict arguments: not called from a recording
                    out.append({"name": node.name, "resource": path, "args": args, "actions": actions})

        Visitor().visit(model)
    return out


def _bind(pattern_args, step_args, binding):
    """Whether a step's arguments fit a pattern's (a ${var} takes the step's value, consistently); binding grows."""
    if len(step_args) < len([a for a in pattern_args]):
        return False
    for p, s in zip(pattern_args, step_args):
        var = re.fullmatch(r"\$\{([^}]+)\}", p)
        if var and not p.startswith("${SPACE") and p != "${EMPTY}":
            name = var.group(1)
            if name in binding and binding[name] != s:
                return False
            binding[name] = s
        elif not same_text(p, s):
            return False
    return len(step_args) == len(pattern_args) or all(re.fullmatch(r"wnd\[0\](/usr)?", s) for s in step_args[len(pattern_args):])


def _fits(action, statement, binding):
    (pk, pargs), (sk, sargs) = action, statement
    if norm(pk) == norm(sk) and _bind(pargs, sargs, binding):
        return True
    a, b = vkey(pk, pargs), vkey(sk, sargs)
    return a is not None and a == b


def match_keyword(kw, steps, start):
    """The binding when the steps from start do kw's actions in order, else None. A step fits with any of its
    alternative statements."""
    if len(kw["actions"]) < 2 or start + len(kw["actions"]) > len(steps):
        return None
    binding = {}
    for offset, action in enumerate(kw["actions"]):
        step = steps[start + offset]
        if step.get("check"):
            return None
        for line in step.get("robot") or []:
            assign, keyword, args = parse(line)
            trial = dict(binding)
            if keyword and not assign and _fits(action, (keyword, args), trial):
                binding = trial
                break
        else:
            return None
    if any(arg_name(a) not in binding for a, default in kw["args"] if default is None):
        return None                                   # a required argument the steps do not give
    return binding


# ====================================================================
# recordings
# ====================================================================

class SapRecordings:
    DIR = "sap_recordings"

    def __init__(self, paths, frameworks=None):
        self.paths, self.frameworks = paths, frameworks
        self.dir = paths.data / self.DIR

    @staticmethod
    def slug(name):
        return SLUG.sub("-", str(name).lower()).strip("-")[:60] or "recording"

    def _file(self, slug):
        return self.dir / f"{self.slug(slug)}.json"

    def save(self, name, steps):
        """Save the recorded script under name (the same name replaces it); {slug, name, steps, saved_at}."""
        if not str(name or "").strip():
            raise ValueError({"name": "a name is required"})
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) and s.get("robot") for s in steps):
            raise ValueError({"steps": "a non-empty list of recorded steps"})
        rec = {"name": str(name).strip(), "saved_at": time.time(), "steps": clean_steps(steps)}
        before = read_json(self._file(name), None) or {}
        if before.get("last_build"):
            rec["last_build"] = before["last_build"]   # the same recording saved again keeps its last build
        write_json(self._file(name), rec)
        return dict(rec, slug=self.slug(name))

    # ---------------- the script being recorded (a draft) ----------------

    def draft_file(self):
        return self.paths.data / "sap_recordings_draft.json"

    def save_draft(self, steps):
        """The recorded script as it is now (empty: no draft); never a secret value."""
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            raise ValueError({"steps": "a list of recorded steps"})
        write_json(self.draft_file(), {"saved_at": time.time(), "steps": clean_steps(steps, extra=DRAFT_KEYS)})
        return {"steps": len(steps)}

    def draft(self):
        return read_json(self.draft_file(), None) or {"saved_at": None, "steps": []}

    def list(self):
        out = []
        for path in sorted(self.dir.glob("*.json")):
            rec = read_json(path, {}) or {}
            out.append({"slug": path.stem, "name": rec.get("name") or path.stem, "steps": len(rec.get("steps") or []),
                        "saved_at": rec.get("saved_at"), "last_build": rec.get("last_build")})
        return sorted(out, key=lambda r: r["saved_at"] or 0, reverse=True)

    def get(self, slug):
        rec = read_json(self._file(slug), None)
        if not rec:
            raise KeyError(slug)
        return dict(rec, slug=self.slug(slug))

    def delete(self, slug):
        path = self._file(slug)
        if not path.exists():
            raise KeyError(slug)
        path.unlink()

    # ---------------- the framework ----------------

    def framework(self, name=None):
        """{name, root, python} of the framework to build into: the one named, else the active one."""
        if self.frameworks is None:
            return {"name": self.paths.framework.name, "root": str(self.paths.framework), "python": None}
        row = self.frameworks.get(name) if name else self.frameworks.active()
        if not row:
            raise KeyError(name or "no active framework")
        return row

    # ---------------- building a test ----------------

    def build(self, slug, framework=None, write=False, force=False, test_name=None, folder=None, values=None):
        rec = self.get(slug)
        fw = self.framework(framework)
        root = Path(fw["root"])
        out = Builder(rec, root, test_name, folder=folder, values=values).run()
        out["framework"] = fw.get("name")
        out["folders"] = test_folders(root)
        if write:
            conflicts = [f["path"] for f in out["files"] if Path(f["path"]).exists()]
            if conflicts and not force:
                out.update(written=[], conflicts=conflicts)
                return out
            for f in out["files"]:
                target = Path(f["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_bytes(f["bytes"])
                os.replace(tmp, target)
            out.update(written=[f["path"] for f in out["files"]], conflicts=[],
                       dry_run=dry_run(fw.get("python"), root, out["files"][0]["path"]))
            # The suite as the framework's runs name it (Execution › Suites): its path in the framework.
            out["suite_path"] = Path(os.path.relpath(out["files"][0]["path"], root)).as_posix()
            stored = read_json(self._file(slug), None)
            if stored:
                stored["last_build"] = {"at": time.time(), "framework": fw.get("name"), "suite": out["suite_path"],
                                        "files": out["written"], "test_name": out["name"],
                                        "dry_run_ok": out["dry_run"]["ok"]}
                write_json(self._file(slug), stored)
        for f in out["files"]:
            f.pop("bytes", None)
        return out


DRAFT_KEYS = ("run", "pending", "picked")       # the browser's own bookkeeping of a step, kept in a draft
STEP_KEYS = ("seq", "id", "type", "label", "relative_id", "check", "robot", "choice", "field", "note")
FOLDER = re.compile(r"^[\w\- .]+(/[\w\- .]+)*$")


def clean_steps(steps, extra=()):
    """The recorded steps as kept: their known fields only, a secret field's value never."""
    out = [{k: s.get(k) for k in STEP_KEYS + tuple(extra) if k in s} for s in steps if isinstance(s, dict)]
    for s in out:
        if (s.get("field") or {}).get("secret"):
            s["field"] = dict(s["field"], value=None, text="")
    return out


def test_folders(root):
    """The framework's folders of tests (under Tests), as a build may name them."""
    tests = Path(root) / "Tests"
    if not tests.is_dir():
        return []
    return sorted(Path(os.path.relpath(p, tests)).as_posix() for p in tests.rglob("*")
                  if p.is_dir() and not any(part.startswith((".", "_")) for part in p.relative_to(tests).parts))[:200]


def dry_run(python, root, suite):
    """{ok, output} of robot --dryrun of the written suite in the framework (its own python when it has one)."""
    cmd = [python or "python", "-m", "robot", "--dryrun", "--output", "NONE", "--log", "NONE", "--report", "NONE",
           "--console", "verbose", str(suite)]
    try:
        done = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=DRY_RUN_TIMEOUT,
                              encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "output": f"dry run not done: {exc}"}
    text = (done.stdout + done.stderr).strip()
    if done.returncode != 0 and not text:
        text = f"dry run failed (exit code {done.returncode})"
    return {"ok": done.returncode == 0, "output": text[-2000:]}


class Builder:
    """One recording into a suite and its data file, in memory."""

    def __init__(self, rec, root, test_name=None, folder=None, values=None):
        self.rec, self.root = rec, Path(root)
        self.name = " ".join(str(test_name or rec["name"]).split())
        if folder is not None:
            folder = str(folder).strip().strip("/").replace("\\", "/")
            if folder and (not FOLDER.fullmatch(folder) or ".." in folder.split("/")):
                raise ValueError({"folder": "a folder under Tests: letters, digits, - _ . and /"})
        self.folder = folder
        if values is not None and not (isinstance(values, dict) and all(isinstance(v, (str, int, float)) and not isinstance(v, bool)
                                                                        for v in values.values())):
            raise ValueError({"values": "column -> value (text)"})
        self.edited = {str(k): str(v) for k, v in (values or {}).items()}
        self.columns, self.values, self.variables = [], {}, {}
        self.reads, self.lines, self.mapped, self.problems = [], [], [], []
        self.imports = set()

    # ---------------- names ----------------

    def column(self, base, value=None, output=False):
        """A new data column (Title from base, unique) with its value; its variable."""
        title = " ".join(NAME.sub(" ", str(base or "Value")).split()).strip() or "Value"
        title = title[:1].upper() + title[1:]
        name = name_words().with_word(title, lambda c: c in self.values or c in FIXED)
        self.columns.append(name)
        self.values[name] = "" if output else (value or "")
        words = [w for w in NAME.sub(" ", name).lower().split() if w not in FILLER]
        var = "_".join(words[:MAX_VAR_WORDS]) or "value"
        v = name_words().with_word(var, lambda c: c in self.variables.values(), sep="_")
        self.variables[name] = v
        return name, "${" + v + "}"

    @staticmethod
    def field_name(step, fallback=None):
        f = step.get("field") or {}
        return f.get("tooltip") or (unescape(fallback) if fallback else "") or f.get("name") or step.get("label") or "Value"

    # ---------------- steps ----------------

    def chosen(self, step):
        robot = step.get("robot") or []
        choice = step.get("choice") or 0
        return robot[choice] if 0 <= choice < len(robot) else (robot[0] if robot else "")

    def statement(self, step):
        """The test's lines for one recorded step (its chosen statement, with data in place of values)."""
        line = self.chosen(step)
        assign, keyword, args = parse(line)
        if keyword is None:
            self.problems.append(f"step {step['_n']}: {line.lstrip('# ')}")
            return [line if line.startswith("#") else f"# {line}"]
        if PLACEHOLDER.search(line) and norm(keyword) != "inputpassword":
            self.problems.append(f"step {step['_n']}: '{line}' needs a value the recording did not capture "
                                 f"({', '.join(sorted(set(PLACEHOLDER.findall(line))))})")
        k = norm(keyword)
        f = step.get("field") or {}
        if k in VALUE_ARG and len(args) > VALUE_ARG[k]:
            i = VALUE_ARG[k]
            value = f.get("value") if f.get("value") is not None else unescape(args[i])
            if value != "":
                tip = args[0] if k in ("inputtextbytooltip",) or (len(args) > 2 and args[-1] == "tooltip") else None
                _, var = self.column(self.field_name(step, tip), value)
                args = args[:i] + [var] + args[i + 1:]
        elif k == "inputpassword":
            _, var = self.secret(step)
            args = args[:1] + [var]
        elif k in ("elementvalueshouldbe", "elementvalueshouldcontain") and len(args) >= 2:
            _, var = self.column("Expected " + self.field_name(step), unescape(args[1]))
            args = args[:1] + [var] + args[2:]
        out = [SEP.join(([assign] if assign else []) + [keyword] + args)]
        if assign and k == "sapgetvalue":
            column, _ = self.column(self.field_name(step, args[0] if len(args) > 1 and args[1] == "tooltip" else None),
                                    output=True)
            out.append(SEP.join(["Set Data", column, assign.rstrip("= ").strip()]))
        return out

    def secret(self, step):
        base = self.field_name(step)
        name = "SAP Password" if re.search(r"(?i)pass", base) or not base else base
        var = "${" + "_".join(NAME.sub(" ", name).lower().split()) + "}"
        self.reads.append(SEP.join([var + "=", "Get Secret", name]))
        return name, var

    def keyword_call(self, kw, binding, steps):
        """The call of a framework keyword for the steps it replaces; its arguments as data."""
        args = []
        bound_last = max((i for i, (n, _) in enumerate(kw["args"]) if arg_name(n) in binding), default=-1)
        by_value = {}
        for s in steps:
            assign, keyword, sargs = parse(self.chosen(s))
            k = norm(keyword or "")
            if k in VALUE_ARG and len(sargs) > VALUE_ARG[k]:
                by_value.setdefault(sargs[VALUE_ARG[k]], s)
        for i, (n, default) in enumerate(kw["args"][:bound_last + 1]):
            var = arg_name(n)
            if var not in binding:
                args.append(default or "${EMPTY}")
                continue
            value = binding[var]
            source = by_value.get(value)
            f = (source or {}).get("field") or {}
            raw = f.get("value") if f.get("value") is not None else unescape(value)
            if raw == "":
                args.append("${EMPTY}")
                continue
            _, v = self.column(self.field_name(source) if source else var.replace("_", " "), raw)
            args.append(v)
        self.imports.add(kw["resource"])
        self.mapped.append({"keyword": kw["name"], "resource": kw["resource"].name,
                            "steps": [s["_n"] for s in steps]})
        return [SEP.join([kw["name"]] + args)]

    # ---------------- the suite ----------------

    def setup_lines(self):
        """Suite Setup / Test Teardown as most of the framework's suites have them."""
        counts = {}
        for path in Path(self.root, "Tests").rglob("*.robot"):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for key in ("Suite Setup", "Test Teardown"):
                m = re.search(rf"^{key}\s{{2,}}(\S.*)$", text, re.M)
                if m:
                    counts.setdefault(key, {}).setdefault(m.group(1).strip(), 0)
                    counts[key][m.group(1).strip()] += 1
        out = {}
        for key, default in (("Suite Setup", "SAP Suite Setup"), ("Test Teardown", "SAP Test Teardown")):
            found = counts.get(key)
            out[key] = max(found, key=found.get) if found else default
        return out

    def data_format(self):
        cfg = read_json(self.root / "config.json", {}) or {}
        return "json" if str(cfg.get("TEST_DATA_FORMAT", "excel")).strip().lower() == "json" else "excel"

    def common_key(self, fmt):
        """Environment and Identifier of the framework's common data's first row: its file of the data format
        first, else the other format's (else QA / DEFAULT)."""
        folder = self.root / "Test Data"
        for kind in (fmt, "excel" if fmt == "json" else "json"):
            try:
                if kind == "json":
                    row = (read_json(folder / "Common Test Data.json", {}) or {}).get("Data", [{}])[0]
                else:
                    import openpyxl
                    wb = openpyxl.load_workbook(folder / "Common Test Data.xlsx", read_only=True, data_only=True)
                    try:
                        rows = list(wb["Data"].iter_rows(values_only=True, max_row=2))
                    finally:
                        wb.close()
                    row = dict(zip(rows[0], rows[1])) if len(rows) > 1 else {}
            except Exception:
                row = {}
            if row.get("Environment") or row.get("Identifier"):
                break
        return {k: str(row.get(k) or d) for k, d in (("Environment", "QA"), ("Identifier", "DEFAULT"))}

    def data_bytes(self, fmt, key):
        row = dict(key, **{c: self.values[c] for c in self.columns})
        if fmt == "json":
            return (json.dumps({"Data": [row]}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        import io
        import openpyxl
        from openpyxl.styles import Font
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data"
        ws.append(list(row))
        ws.append(list(row.values()))
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def run(self):
        steps = [dict(s, _n=i) for i, s in enumerate(self.rec.get("steps") or [], 1)]
        keywords = framework_keywords(self.root)
        body, i = [], 0
        while i < len(steps):
            best = None
            for kw in keywords:
                binding = match_keyword(kw, steps, i)
                if binding is not None and (best is None or len(kw["actions"]) > len(best[0]["actions"])):
                    best = (kw, binding)
            if best:
                n = len(best[0]["actions"])
                body += self.keyword_call(best[0], best[1], steps[i:i + n])
                i += n
            else:
                body += self.statement(steps[i])
                i += 1
        fmt = self.data_format()
        ext = ".json" if fmt == "json" else ".xlsx"
        stem = SAFE_FILE.sub(" ", self.name).strip() or "Recorded SAP Test"
        if self.folder:
            tests_dir = self.root / "Tests" / self.folder
        else:
            tests_dir = self.root / "Tests" / "SAP" if (self.root / "Tests" / "SAP").is_dir() else self.root / "Tests"
        suite_path = tests_dir / f"{stem}.robot"
        data_path = self.root / "Test Data" / f"{stem}{ext}"
        resources = sorted(self.imports) or [p for p in [self.root / "Resources" / "SAP" / "SAP.resource"] if p.exists()]
        setup = self.setup_lines()
        reads = [SEP.join([f"${{{self.variables[c]}}}=", "Get Data", c]) for c in self.columns if self.values[c] != ""] \
            + self.reads
        lines = ["*** Settings ***",
                 f"Documentation    Recorded with VALIQE SAP Automation: {self.rec['name']}.",
                 f"...              Data: Test Data/{data_path.name}, one row per iteration",
                 "...              (Set Data writes the values the test reads from the screen).", ""]
        lines += [f"Resource         {Path(os.path.relpath(r, suite_path.parent)).as_posix()}" for r in resources]
        lines += ["", f"Suite Setup      {setup['Suite Setup']}", f"Test Teardown    {setup['Test Teardown']}", "",
                  "Test Tags        sap    recorded", "", "", "*** Test Cases ***", self.name]
        lines += [w for line in reads for w in wrap(line)] + ([""] if reads else []) \
            + [w for line in body for w in wrap(line)]
        suite = "\n".join(lines) + "\n"
        key = self.common_key(fmt)
        # The data row as edited in the preview: only its own columns (a name the recording has not is ignored).
        for column, value in self.edited.items():
            if column in key:
                key[column] = value
            elif column in self.values:
                self.values[column] = value
        return {"name": self.name, "suite": suite, "format": fmt,
                "data": {"columns": list(FIXED) + self.columns, "row": dict(key, **self.values)},
                "files": [{"path": str(suite_path), "kind": "suite", "bytes": suite.encode("utf-8")},
                          {"path": str(data_path), "kind": "data", "bytes": self.data_bytes(fmt, key)}],
                "mapped": self.mapped, "problems": self.problems}
