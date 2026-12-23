"""The one way the portal and the Scenario Builder load a module of agent/src (NEW-276): by its file path, once, kept in
sys.modules under a name. Neither puts agent/src on sys.path (a repository the portal is pointed at may be a copy
without it), and the modules loaded here need the standard library only. Standard library only itself, so e2e and qeip
both use it.

    load("process_tree", "qeip_process_tree")   the module under the name it is kept as (default: its own name)
    load(path, reload=True)                     a pipeline module by its file (agent/src/orchestrator.py ...): loaded again
                                                whenever its file changes, its neighbours beside it on sys.path while it loads
    by_name("script_publisher")                 a module that imports its neighbours: agent/src first on the path while it loads
    with first_on_path(folder): ...             the one way portal code puts a folder first on sys.path for a while
"""
import contextlib
import importlib
import hashlib
import importlib.util
import sys
import threading
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src"


_MODULES = {}            # file path -> (mtime, module), for the loads that reload on change
_MODULES_LOCK = threading.Lock()
_SEEN = {}               # neighbour file -> its modified time when such a load last imported it


def load(source, as_name=None, reload=False):
    """A module of agent/src by its file path. source is a name in agent/src ("process_tree") or a file path.

    Without reload: loaded once and kept in sys.modules as as_name (default: the name); the module already loaded under
    that name is the one returned.

    With reload=True (a pipeline module that imports its neighbours): loaded once, and again whenever its file changes,
    under a name of its own. Its folder is on sys.path first only while it loads (its neighbours are the ones beside it,
    never another copy's); the neighbours are imported again with it when their file changed, so a name added to one
    is there. The folder is then left on the path, last (some pipeline functions import a neighbour when called)."""
    path = Path(source) if isinstance(source, Path) or str(source).endswith(".py") else SOURCE / f"{source}.py"
    if not reload:
        key = as_name or path.stem
        module = sys.modules.get(key)
        if module is None or _initializing(module):
            # one thread loads a name, another one asking for it meanwhile waits and gets the whole module: it is in
            # sys.modules while its code runs, and half a module ends a request in AttributeError (NEW-294)
            with _name_lock(key):
                module = sys.modules.get(key)
                if module is None:
                    module = _execute(key, path)
            if _initializing(module):         # imported the plain way by another thread right now: wait for it
                module = importlib.import_module(key)
        return module
    path = path.resolve()
    mtime = path.stat().st_mtime
    with _MODULES_LOCK:
        cached = _MODULES.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
        name = as_name or f"qeip_pipeline_{path.stem}_" + hashlib.sha1(str(path).encode()).hexdigest()[:10]
        # first on the path while it loads, even when an earlier load left it last
        with first_on_path(path.parent):
            forget_neighbours(path.parent)
            module = _execute(name, path, keep=False)
        _note_neighbours(path.parent)
        _MODULES[path] = (mtime, module)
        return module


_PATH_LOCK = threading.Lock()
_FIRST = {}              # folder -> [threads that need it first on sys.path now, whether first_on_path put it there]


@contextlib.contextmanager
def first_on_path(folder):
    """folder first on sys.path while the block runs, and kept on the path, last, for good (NEW-298). Every thread that
    asks is counted under one lock: the front entry goes only when the last of them is done, so a thread never takes
    out an entry another one is importing through, and the entry kept last never goes (code that found the folder
    on the path, and a pipeline function that imports a neighbour when called, rely on it)."""
    folder = str(folder)
    with _PATH_LOCK:
        held = _FIRST.setdefault(folder, [0, False])
        if held[0] == 0:
            held[1] = sys.path[:1] != [folder]
            if held[1]:
                if folder not in sys.path:
                    sys.path.append(folder)
                sys.path.insert(0, folder)
        held[0] += 1
    try:
        yield
    finally:
        with _PATH_LOCK:
            held[0] -= 1
            if held[0] == 0 and held[1]:
                held[1] = False
                sys.path.remove(folder)          # the first occurrence: the front one; the one kept last stays


def _execute(key, path, keep=True):
    spec = importlib.util.spec_from_file_location(key, path)
    module = importlib.util.module_from_spec(spec)
    spec._initializing = True             # as the import system marks a module whose code runs (forget_neighbours, load)
    if keep:
        sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if keep:
            sys.modules.pop(key, None)
        raise
    finally:
        spec._initializing = False
    return module


_NAME_LOCKS = {}         # name -> the lock its one loader holds while the module's code runs
_NAME_LOCKS_LOCK = threading.Lock()


def _name_lock(key):
    with _NAME_LOCKS_LOCK:
        return _NAME_LOCKS.setdefault(key, threading.RLock())     # re-entrant: a module may load a neighbour by load()


def _initializing(module):
    return getattr(getattr(module, "__spec__", None), "_initializing", False)


def forget_neighbours(folder):
    """Forget the neighbours the next import must read again: one of this folder whose file changed since a load
    imported it (a name added to it is then there), one whose file is gone (a neighbour imported from a folder since
    removed: its data files went with it), and a module of a neighbour's name loaded from another copy of the
    pipeline (it would hand this folder's modules that copy's paths). An unchanged neighbour stays: dropping it
    would leave two copies of one module in the process (the callers that imported it keep the old one, so a patch or
    an identity check on one misses the other)."""
    for name, module in list(sys.modules.items()):
        source = getattr(module, "__file__", None)
        if not source:
            continue
        try:
            here = Path(source).parent.resolve() == folder
            other_copy = not here and "." not in name and (folder / f"{name}.py").is_file()
            gone = name not in sys.builtin_module_names and not Path(source).exists()
            changed = here and not gone and _SEEN.get(str(Path(source).resolve())) not in (None, Path(source).stat().st_mtime)
        except OSError:
            continue
        # a module another thread is importing right now is never pulled out from under it (its import would end
        # in KeyError): it is forgotten on a later load
        if (other_copy or gone or changed) and not getattr(getattr(module, "__spec__", None), "_initializing", False):
            sys.modules.pop(name, None)


def _note_neighbours(folder):
    """Remember the modified time of every module of the folder now imported (what forget_neighbours compares)."""
    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        try:
            if source and Path(source).parent.resolve() == folder:
                _SEEN[str(Path(source).resolve())] = Path(source).stat().st_mtime
        except OSError:
            continue


def by_name(name):
    """A module of agent/src that imports its neighbours (the publish engine's), imported by name with agent/src first
    on the path while it loads (first_on_path: kept last after)."""
    with first_on_path(SOURCE):
        return importlib.import_module(name)
