"""GAP-86: every third-party module VALIQE imports is declared: in the lock, or (when the import is guarded or inside
a function) in an extra of pyproject.toml. An undeclared need fails here."""
import ast
import re
import sys
import tomllib
import functools
import unittest
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent" / "src"))
import third_party_notices  # noqa: E402

norm = third_party_notices._norm
# modules whose package has another name (used when the package is not installed here, or ships no metadata for them)
ALIASES = {"docx": "python-docx", "win32api": "pywin32", "win32con": "pywin32", "win32gui": "pywin32",
           "win32com": "pywin32", "pythoncom": "pywin32", "pywintypes": "pywin32"}
SKIP_DIRS = {"tests", "node_modules", ".venv", "__pycache__", "data"}


# Folders that are on sys.path when VALIQE's code runs (entry scripts insert them): a module of one of these is VALIQE's own.
PATH_ROOTS = [ROOT / "agent", ROOT / "agent" / "src", ROOT / "agent" / "intelligence",
              ROOT / "agent" / "src" / "script_support", ROOT / "agent" / "src" / "script_support" / "api"]
SCAN_DIRS = [ROOT / "agent" / "src", ROOT / "agent" / "intelligence", ROOT / "agent" / "loadtest", ROOT / "tools"]


@functools.lru_cache(maxsize=None)
def _dists():
    return metadata.packages_distributions()


@functools.lru_cache(maxsize=None)
def _lock():
    return frozenset(lock_names())


def known_third_party(module):
    """A name the environment's metadata or the lock knows is a package, never VALIQE's own, even if a file shares it."""
    return module in _dists() or module in ALIASES or norm(module) in _lock()


def is_own(module, folder, roots):
    """Resolved the way sys.path does: the importing file's own folder, then the roots, hold module.py or module/."""
    if known_third_party(module):
        return False
    return any((r / module).is_dir() or (r / f"{module}.py").is_file() for r in [folder, *roots])


def third_party_imports(code_dirs, roots=()):
    """{module: [(file, guarded)]} for each non-stdlib, not-own top-level import; guarded = not at module top level
    outside a try (so inside a function, or in a try/except)."""
    found = {}
    for d in code_dirs:
        for f in Path(d).rglob("*.py"):
            if SKIP_DIRS & set(f.relative_to(d).parts):
                continue
            tree = ast.parse(f.read_text(encoding="utf-8"))
            top = {id(n) for n in tree.body}
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    names = [a.name.split(".")[0] for a in n.names]
                elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    names = [n.module.split(".")[0]]
                else:
                    continue
                for m in names:
                    if m not in sys.stdlib_module_names and not is_own(m, f.parent, roots):
                        found.setdefault(m, []).append((f.name, id(n) not in top))
    return found


def package_of(module):
    if module in ALIASES:
        return ALIASES[module]
    dists = _dists().get(module)
    return norm(dists[0]) if dists else norm(module)


def extras():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return {extra: {norm(re.match(r"\s*([A-Za-z0-9_.-]+)", r).group(1)) for r in reqs}
            for extra, reqs in project.get("optional-dependencies", {}).items()}


def lock_names():
    return {norm(l.split("==")[0]) for l in (ROOT / "requirements-lock-hashes.txt").read_text(encoding="utf-8").splitlines()
            if "==" in l and not l.startswith("#")}


class Coverage(unittest.TestCase):
    def test_every_third_party_import_is_in_the_lock_or_an_extra(self):
        lock = lock_names()
        optional = set().union(*extras().values()) | set(extras())  # the extras' packages, and VALIQE's own by extra name
        found = third_party_imports(SCAN_DIRS, PATH_ROOTS)
        self.assertTrue(found, "the scan found no third-party import at all")
        undeclared, unguarded_extra = [], []
        for module, uses in sorted(found.items()):
            package = package_of(module)
            if package in lock:
                continue
            if package not in optional:
                undeclared.append(f"{module} ({package}) in {uses[0][0]}")
            elif not all(guarded for _f, guarded in uses):
                unguarded_extra.append(f"{module} ({package})")
        self.assertEqual(undeclared, [], "imported but in neither the lock nor an extra")
        self.assertEqual(unguarded_extra, [], "an extra-only package imported at module top level, unguarded")

    def test_the_scan_catches_an_undeclared_and_an_unguarded_import(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("import zzundeclared\nimport os\ntry:\n    import zzopt\nexcept ImportError:\n"
                                          "    pass\ndef f():\n    import zzinner\n", encoding="utf-8")
            found = third_party_imports([d])
            self.assertEqual(sorted(found), ["zzinner", "zzopt", "zzundeclared"])
            self.assertEqual(found["zzundeclared"], [("a.py", False)])
            self.assertEqual(found["zzinner"], [("a.py", True)])

    def test_a_file_or_folder_named_like_a_package_does_not_hide_the_import(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "requests").mkdir()                # a folder named like a package in the lock
            (d / "yaml.py").write_text("", encoding="utf-8")    # a file named like a package the environment knows
            (d / "helper.py").write_text("", encoding="utf-8")  # a genuine neighbour
            (d / "a.py").write_text("import requests\nimport yaml\nimport helper\nimport zzother\n", encoding="utf-8")
            found = third_party_imports([d], [d])
            self.assertIn("requests", found)
            self.assertEqual("helper" in found, False)
            self.assertIn("zzother", found)
            if "yaml" in metadata.packages_distributions():
                self.assertIn("yaml", found)

    def test_the_scan_covers_the_loadtest_and_tools_folders_and_their_own_neighbours(self):
        self.assertTrue((ROOT / "agent" / "loadtest").is_dir() and (ROOT / "tools").is_dir())
        found = third_party_imports(SCAN_DIRS, PATH_ROOTS)
        self.assertIn("psutil", found)          # agent/loadtest/run_loadtest.py
        self.assertNotIn("qeip", found)         # agent/loadtest/portal_standin.py: own, from agent/intelligence

    def test_the_install_docs_name_every_extra(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for extra in extras():
            self.assertIn(f"`{extra}`", readme, extra)

    def test_the_own_packages_are_extras_and_the_install_docs_say_how(self):
        self.assertIn("notify", extras())
        self.assertNotIn("selfheal", extras())      # NEW-83: self-healing is required on the server, never an extra
        docs = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("pyproject.toml", "pip install -e", "notify", "selfheal",
                       "Self-healing is required on the server"):
            self.assertIn(needle, docs)


if __name__ == "__main__":
    unittest.main()
