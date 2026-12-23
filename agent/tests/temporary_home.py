"""One shared helper for a test that reads the installation's settings (NEW-272): it runs against a temporary home,
never the machine's own (C:/ProgramData/VALIQE or /var/lib/valiqe). state_home refuses a test run that names the real
home, so a test that would touch it fails instead of reading or changing the machine's settings."""
import os
import tempfile
from pathlib import Path
from unittest import mock


def use(test):
    """For the test case `test` (call it from setUp): QEIP_HOME is a new temporary folder until the test ends.
    Returns the folder."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    home = Path(folder.name) / "home"
    patch = mock.patch.dict(os.environ, {"QEIP_HOME": str(home)})
    patch.start()
    test.addCleanup(patch.stop)
    return home
