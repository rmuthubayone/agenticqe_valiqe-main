"""One shared helper for a test that may write the learning store (learning_store.py): the store goes to a temporary
folder, never the repository's agent/learning/fixes.jsonl. The store falls back to the project's workspace when
QE_LEARNING_DIR is not set, so a test that publishes or builds without naming a folder would write into the repository.
guard() names a temporary folder for the whole test process (agent/tests/__init__.py calls it); use(test) gives one test
its own folder."""
import atexit
import os
import shutil
import tempfile
from pathlib import Path
from unittest import mock

DIR_ENV = "QE_LEARNING_DIR"          # the same name as learning_store.DIR_ENV (this helper imports no pipeline code)
REPOSITORY_STORE = Path(__file__).resolve().parent.parent / "learning" / "fixes.jsonl"


def guard():
    """The test process's default learning folder: a new temporary one, removed at exit, unless one is already named."""
    if os.environ.get(DIR_ENV, "").strip():
        return Path(os.environ[DIR_ENV])
    folder = tempfile.mkdtemp(prefix="valiqe-learning-")
    atexit.register(shutil.rmtree, folder, True)
    os.environ[DIR_ENV] = folder
    return Path(folder)


def use(test):
    """For the test case `test` (call it from setUp): QE_LEARNING_DIR is a new temporary folder until the test ends.
    Returns the folder."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    patch = mock.patch.dict(os.environ, {DIR_ENV: folder.name})
    patch.start()
    test.addCleanup(patch.stop)
    return Path(folder.name)
