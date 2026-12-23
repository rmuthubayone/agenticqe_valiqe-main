"""
How the standalone selfheal is loaded into a Robot run: the pieces every caller shares (standard library only).

The build's run stage (run_stage.selfheal_listener) and a Scenario Builder run's Robot steps (e2e/selfheal.py, which
loads this file by its path) both take the listener options and the "can this Python import selfheal" probe from
here, so nothing is written twice.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

MAPS = Path(__file__).resolve().parent / "framework_maps"
NO_ADAPTER = "this framework has no self-healing adapter"
PROBES = {}  # (interpreter, selfheal folder, module) -> can it import; clear() to probe again


def spec_of(target):
    """The ONE declaration of how selfheal is loaded for a framework: the map's runtime.selfheal
    (framework_maps/<target>.json): "listener" (Robot), "require" / "reporter" (Node), "module" (Python). {} when
    the map names none. Every loader reads it here: the build's runs, Run tests and Scenario Builder runs."""
    try:
        found = json.loads((MAPS / f"{target}.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    spec = (found.get("runtime") or {}).get("selfheal") if isinstance(found, dict) else None
    return spec if isinstance(spec, dict) else {}


def listener_options(spec, folder, output, state_dir=None):
    """Robot's options that load selfheal's listener (spec: spec_of): its folder on the Python path, the listener
    writing its records in output. state_dir: where it keeps what it learns, when the platform does not name that
    itself (SELFHEAL_STATE_DIR)."""
    return ["--pythonpath", str(folder),
            "--listener", f"{spec['listener']};output={output}" + (f";state_dir={state_dir}" if state_dir else "")]


# A Python test script run with selfheal's install() / close() around it (the spec's "module"):
# argv after -c: selfheal's folder, the module, the output folder, the test file. The script runs as
# "python <test file>" runs it (its folder first on sys.path, __main__); its exit code is the run's.
PYTHON_SELFHEAL = """
import importlib, runpy, sys
from pathlib import Path
folder, module, output, test = sys.argv[1:5]
sys.path[:0] = [str(Path(test).parent), folder]
sys.argv = [test]
heal = importlib.import_module(module)
driver = heal.install(None, output)
driver.start_test(test, Path(test).stem, test)
code, message = 1, "the test stopped"
try:
    runpy.run_path(test, run_name="__main__")
    code, message = 0, ""
except SystemExit as stop:
    code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
    message = "" if not code else f"the test failed (exit code {stop.code})"
except BaseException as error:
    message = repr(error)[:1000]
    raise
finally:
    driver.end_test(failed=bool(code), message=message)
    heal.close()
sys.exit(code)
"""


def script_options(spec, folder, argv, env, output, python, probe=None, modules=True):
    """
    (argv, env, off) of a script framework's run with selfheal loaded the way spec (spec_of) says: "require" - a file
    Node requires in every worker (NODE_OPTIONS), "reporter" - added to the run's --reporter list, "module" - a
    Python module whose install() / close() wrap the test script (modules False: a run that is not "python <script>"
    cannot take it). off is the plain reason when it is not loaded (then argv and env are as given).
    probe(python, folder, module): the reason the module cannot be imported, else None (default: unusable).
    """
    needs = [spec[k] for k in ("require", "reporter") if spec.get(k)]
    if not needs and not spec.get("module"):
        return argv, env, NO_ADAPTER
    missing = [n for n in needs if not (Path(folder) / n).is_file()]
    if missing:
        return argv, env, f"selfheal has no adapter at {Path(folder) / missing[0]}"
    if spec.get("module"):
        if not modules:
            return argv, env, "this run does not load selfheal's Python module (the build's own run does)"
        why = (probe or unusable)(argv[0], folder, spec["module"])
        if why:
            return argv, env, why
    base = env.get("PYTHONPATH") or os.environ.get("PYTHONPATH") or ""
    paths = base if base.split(os.pathsep)[0] == str(folder) else os.pathsep.join(p for p in (str(folder), base) if p)
    env = {**env, "SELFHEAL_OUTPUT": str(output), "SELFHEAL_PYTHON": python or sys.executable, "PYTHONPATH": paths}
    if spec.get("require"):
        required = str((Path(folder) / spec["require"]).resolve())
        required = f'--require "{required}"' if " " in required else f"--require {required}"
        env["NODE_OPTIONS"] = " ".join(o for o in (env.get("NODE_OPTIONS") or os.environ.get("NODE_OPTIONS"),
                                                   required) if o)
    if spec.get("reporter"):
        reporter = str((Path(folder) / spec["reporter"]).resolve())
        argv = [f"{a},{reporter}" if str(a).startswith("--reporter=") else a for a in argv]
    if spec.get("module"):
        argv = [argv[0], "-c", PYTHON_SELFHEAL, str(folder), spec["module"], str(output), *argv[1:]]
    return argv, env, None


def importable(python, folder, module="selfheal"):
    """True when this interpreter can import selfheal's module with its folder on the path. A project's own
    Python may lack what the module needs (a browser library, a test runner); the run then goes without selfheal
    rather than stopping on an import error before the first test step (NEW-52)."""

    key = (str(python), str(folder), module)
    if key in PROBES:  # one probe per interpreter, however many tests the run has
        return PROBES[key]
    code = "import sys; sys.path.insert(0, sys.argv[1]); import importlib; importlib.import_module(sys.argv[2])"
    try:
        done = subprocess.run([str(python), "-c", code, str(folder), module], capture_output=True, text=True,
                              timeout=60)
        usable = done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        usable = False
    PROBES[key] = usable
    return usable


def cannot_import(python, module="selfheal"):
    """The plain words for a Python that cannot import selfheal's module."""
    return (f"selfheal cannot be imported by {python} (the project's own Python lacks what "
            f"{module} needs): the test runs without it")


def unusable(python, folder, module="selfheal"):
    """Why the run goes without selfheal when the Python that runs the test cannot import its module, else None."""

    return None if importable(python, folder, module) else cannot_import(python, module)

# ============================================================
# The package itself (required on the server)
# ============================================================

PACKAGE_MARKER = Path("selfheal") / "editors" / "locator_store.py"      # the editor service VALIQE writes locators with
EDITORS = {}                                                           # folder -> the editor service module
INSTALL_HOW = ("put the self-healing repository (the folder that holds the selfheal package) beside the VALIQE "
               "folder, or set its folder in Administration > Settings > Self-healing; see Install in "
               "docs/DEPLOYMENT.md")


def missing(folder):
    """The plain words for a server whose self-healing is not there or too old for the editor service, else None."""
    folder = Path(folder) if str(folder or "").strip() else None
    if folder is None or not (folder / "selfheal" / "__init__.py").is_file():
        return f"Self-healing is not installed on this server (no selfheal package at {folder or 'any folder'}): {INSTALL_HOW}"
    if not (folder / PACKAGE_MARKER).is_file():
        return (f"Self-healing in {folder} is too old for this VALIQE (it has no locator editor service): update it; "
                f"{INSTALL_HOW}")
    return None


ENV_FOLDER = "SELFHEAL_REPO"     # the self-healing folder: the portal exports it for every job it starts (export_folder)
MIN_VERSION = "0.1.0"            # the oldest selfheal the portal works with (its files and commands)


def locate(setting, resolve=None):
    """(folder, why): the self-healing folder the setting names (resolve: the platform's own path resolution) and,
    in plain words, why it is not usable on this server (None when it is). The ONE answer: the portal's start, its
    readiness check, the worker, a run's request and the editor all ask here."""
    text = str(setting or "").strip()
    folder = Path(resolve(text) if resolve else text).resolve() if text else None
    return folder, missing(folder)


def export_folder(folder):
    """Makes the folder known to every job this process starts (they read SELFHEAL_REPO: cell(), a build's escaping)."""
    os.environ[ENV_FOLDER] = str(folder)


def version_tuple(text):
    """'0.1.0' -> (0, 1, 0); None when the text holds no version."""
    import re
    found = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "")
    return tuple(int(n) for n in found.group(1).split(".")) if found else None


def version_of(folder):
    """The version of the selfheal in folder (a VERSION file, else __version__ in its package), read without
    importing it; None when it states none."""
    import re
    folder = Path(folder)
    try:
        if (folder / "VERSION").is_file():
            text = (folder / "VERSION").read_text(encoding="utf-8")
            if version_tuple(text):
                return text.strip()
        init = folder / "selfheal" / "__init__.py"
        found = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", init.read_text(encoding="utf-8"), re.M) \
            if init.is_file() else None
        return found.group(1) if found and version_tuple(found.group(1)) else None
    except (OSError, UnicodeDecodeError):
        return None


def require():
    """For a command line (a build, the API test generator): the plain message and a stop when self-healing is not
    usable (SELFHEAL_REPO, else the folder beside this repository), never a traceback from deep in a generator."""
    why = missing(os.environ.get(ENV_FOLDER) or str(default_folder()))
    if why and not os.environ.get(ENV_FOLDER):      # NEW-268: run by hand, nothing named the folder
        why += (f". Run by hand (not from the portal, which sets it for its jobs), set the environment variable "
                f"{ENV_FOLDER} to the self-healing folder first")
    if why:
        raise SystemExit(why)


def default_folder():
    return Path(__file__).resolve().parents[3] / "selfheal"


def cell(text):
    """One cell of literal Robot text (selfheal's locator store editor's cell: the ONE Robot escaping, which the
    generators call). The folder is SELFHEAL_REPO; ValueError {"selfheal": why} says plainly when it is not usable."""
    return editor(os.environ.get(ENV_FOLDER) or str(default_folder())).cell(text)


def editor(folder):
    """selfheal's locator store editor (selfheal.editors.locator_store: the one service that writes a locator into a
    framework's file), imported from folder, which is appended to sys.path once (after every other entry: its tests and
    examples folders never shadow a module of this server). ValueError {"selfheal": why} when it is
    missing or too old, or another selfheal is already loaded in this process."""
    key = str(Path(folder).resolve())
    if key in EDITORS:
        return EDITORS[key]
    why = missing(folder)
    if why:
        raise ValueError({"selfheal": why})
    loaded = sys.modules.get("selfheal")
    if loaded is not None and Path(getattr(loaded, "__file__", "") or "").resolve().parent.parent != Path(key):
        raise ValueError({"selfheal": f"another selfheal ({getattr(loaded, '__file__', '?')}) is loaded in this "
                                      f"server: restart it with the self-healing folder {key}"})
    if key not in [str(Path(p).resolve()) for p in sys.path if p]:
        sys.path.append(key)
    import importlib
    EDITORS[key] = importlib.import_module("selfheal.editors.locator_store")
    return EDITORS[key]

