"""
Whether a script file is whole: the one check of what the publish writes (publish_engine.write_files, the UI build
and the API build alike) and of what a merge that keeps a person's edits would write (method_merge, DEC-25).

problem(relative, text, generated)   why the text is not a whole script, or None: its methods read (method_merge's
                                     reading of the framework map's "method" block), it opens and closes as many
                                     braces as the generated text, it holds an import line (the block's "imports")
                                     whenever the generated text does, and it holds a method whenever the generated
                                     one does. A file the maps do not read as methods (a locator or data file) is
                                     not checked here.
run_problem(path, root, methods)   before a run (framework_writes.run_problems): why a script is empty or cut short, or None.
check_written(root, intended, warnings)   after a publish (publish_engine.write_files): each script it wrote reads
                                     back as written, is whole and parses - by the map's "syntax" command (a
                                     TypeScript or JavaScript file by Node's own reader, script_check.js; a Python one
                                     by Python's, main below), never run. The build fails naming each one that is not.

Nothing here names a framework: what a method and an import line look like is the framework map's.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import method_merge


def _has_import(text, pattern):
    return any(pattern.match(line) for line in text.split("\n"))


def problem(relative, text, generated=None):
    spec = method_merge.spec_for(relative)
    if spec is None:
        return None
    wanted = method_merge.parse(generated, spec) if generated is not None else None
    if generated is not None and wanted is None:
        return None                     # the generation itself is not read as methods: nothing to hold it to
    parsed = method_merge.parse(text, spec)
    if parsed is None:
        return "its methods cannot be read (a block that does not close, or a method name twice)"
    # braces counted only where the map counts them (body "braces"): a Python script (body "indent") is never judged by them
    want = method_merge.balance(generated, spec) if generated is not None else method_merge.balance("", spec)
    if want is not None and method_merge.balance(text, spec) != want:
        return "it leaves braces open or closed"
    if spec.get("imports"):
        pattern = re.compile(spec["imports"])
        if (generated is None or _has_import(generated, pattern)) and not _has_import(text, pattern):
            return "it holds no import line"
    if not parsed["order"] and (generated is None or wanted["order"]):
        return "it holds none of its methods"
    return None


# ============================================================
# Before a run: each script it will run is whole
# ============================================================

def run_problem(path, root=None, methods=True):
    """Why a script file is not fit to run - empty, or cut short (problem) - or None. root: its published folder, the
    path in the words (the file's name when none). methods False: a file that never held methods (a support or
    configuration file): only an empty one is refused."""

    path = Path(path)
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError as error:
        return f"it cannot be read ({error.strerror or error})"
    if not text.strip():
        return "it is empty"
    why = problem(path.name, text) if methods else None
    return f"it is cut short or not whole: {why}" if why else None


# ============================================================
# After a publish: what was written reads back whole, and parses
# ============================================================

HERE = Path(__file__).resolve().parent
SYNTAX_TIMEOUT_S = 120


class NotWhole(ValueError):
    """A script the publish wrote does not read back as written or does not parse: the build stops, naming it."""


def _command(argv):
    """The map's "syntax" command with {python} (this Python) and {here} (this folder) filled, its program found on
    the PATH; None when the program is not there."""

    filled = [str(a).replace("{python}", sys.executable).replace("{here}", str(HERE)) for a in argv]
    program = filled[0] if Path(filled[0]).is_file() else shutil.which(filled[0])
    return [program] + filled[1:] if program else None


def syntax_problems(paths, warnings):
    """{path: what is wrong} of the scripts that do not parse, by each framework map's "syntax" command (the
    "method" block's: a command given the files, printing "<file>\t<what is wrong>" for each that does not parse,
    exit 0 when all do, 1 when one does not). A command whose program is missing, or that cannot run, is said in
    warnings: those files are not checked for syntax."""

    groups = {}
    for path in paths:
        spec = method_merge.spec_for(path) or {}
        if spec.get("syntax"):
            groups.setdefault(tuple(spec["syntax"]), []).append(Path(path))
    found = {}
    for argv, files in groups.items():
        command = _command(argv)
        if command is None:
            warnings.append(f"{len(files)} script(s) not checked for syntax: {argv[0]} was not found")
            continue
        try:
            done = subprocess.run(command + [str(f) for f in files], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=SYNTAX_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as error:
            warnings.append(f"{len(files)} script(s) not checked for syntax: {error}")
            continue
        if done.returncode not in (0, 1):
            why = (done.stderr or done.stdout or "").strip().splitlines()
            warnings.append(f"{len(files)} script(s) not checked for syntax: {why[0] if why else done.returncode}")
            continue
        named = {str(f): f for f in files}
        for line in done.stdout.splitlines():
            file, _, why = line.partition("\t")
            if file in named:
                found[named[file]] = why.strip() or "it does not parse"
        if done.returncode == 1 and not found:
            found.update({f: "it does not parse" for f in files})
    return found


def check_written(root, intended, warnings):
    """The problems of the scripts a publish wrote ({relative: the text it meant to write}), as report lines: a file
    that does not read back as written (empty, cut short, changed meanwhile), one that is not whole (problem) or one
    that does not parse (syntax_problems). [] when every one is whole."""

    root, problems, readable = Path(root), [], []
    for relative, text in sorted(intended.items()):
        try:
            on_disk = (root / relative).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"{relative}: it cannot be read back ({error})")
            continue
        if on_disk != text.replace("\r\n", "\n").replace("\r", "\n"):      # as a text read gives line ends back
            problems.append(f"{relative}: it does not hold what was written ({len(on_disk)} of {len(text)} characters)")
            continue
        why = problem(relative, on_disk, text)
        if why:
            problems.append(f"{relative}: {why}")
            continue
        readable.append(root / relative)
    for path, why in sorted(syntax_problems(readable, warnings).items()):
        problems.append(f"{Path(path).relative_to(root).as_posix()}: it does not parse: {why}")
    return problems


def main(argv=None):
    """The syntax command of the Python maps: python script_check.py --python <files> (each read by Python's own
    parser, never run)."""

    import ast
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "--python":
        print("usage: script_check.py --python <file>...", file=sys.stderr)
        return 2
    bad = 0
    for file in args[1:]:
        try:
            ast.parse(Path(file).read_text(encoding="utf-8"), file)
        except (SyntaxError, ValueError, OSError, UnicodeDecodeError) as error:
            bad = 1
            print(f"{file}\t{str(error).splitlines()[0] if str(error) else type(error).__name__}")
    return bad


if __name__ == "__main__":
    raise SystemExit(main())
