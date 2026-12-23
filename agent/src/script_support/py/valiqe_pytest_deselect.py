"""
Exact deselection for a pytest run of VALIQE (the quarantine): pytest's own --deselect matches a node id by its
start, so quarantining "tests/a.py::test_login" would also drop "test_login_admin" and every "test_login[...]". This
plugin drops only the node ids written in the file --valiqe-deselect names (one per line), each exactly as its test
is addressed from the folder pytest was started in ("<file path>::<Class>::<name>[<parameters>]").

Loaded by the run only: pytest -p valiqe_pytest_deselect --valiqe-deselect=<file>, with this folder on PYTHONPATH.
Nothing is installed, and nothing is written into the project. Without the option the plugin does nothing.
"""

from pathlib import Path


def pytest_addoption(parser):
    parser.getgroup("valiqe").addoption("--valiqe-deselect", dest="valiqe_deselect", default=None,
                                        help="file of node ids to leave out, exactly (VALIQE)")


def _ids(path):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {line.strip() for line in lines if line.strip()}


def _address(item, base):
    """The test's node id from the folder pytest was started in (its own node id is from the rootdir)."""
    try:
        file = Path(str(item.path)).resolve().relative_to(base).as_posix()
    except (AttributeError, ValueError):
        return item.nodeid
    return "::".join([file] + item.nodeid.split("::")[1:])


def pytest_collection_modifyitems(config, items):
    wanted = _ids(config.getoption("valiqe_deselect")) if config.getoption("valiqe_deselect") else set()
    if not wanted:
        return
    base = Path(str(config.invocation_params.dir)).resolve()
    dropped = [i for i in items if _address(i, base) in wanted]
    if dropped:
        items[:] = [i for i in items if i not in dropped]
        config.hook.pytest_deselected(items=dropped)
