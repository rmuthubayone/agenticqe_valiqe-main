"""
A version for the JSON state files (GAP-93). The database has its own schema version; the state files in the data
folder (projects, frameworks, roles, groups, access tokens, identity, environments, settings ...) had none, so a
format change could only be guessed from content and an older backup could not be brought forward.

data/state_version.json holds {"version": N}. At start, and after a restore:
  - no file: the state is the baseline (version 1) and the file is written;
  - a version newer than this code's STATE_VERSION: refused (StateNewer) and nothing is changed;
  - an older one: the migrations above it run in order, after a zip of the settings files is kept
    (data/qeip.state-v<old>-<time>.zip), and the version is written after each one.
A migration is (version, name, function(data_dir) -> None, a sentence for the upgrade report, or "" when it had
nothing to do and is not listed); add one at the end when a state file's format changes and
raise STATE_VERSION to its number. The users file's own older-format step stays where it is (auth.py).
"""

import inspect
import json
import time
import zipfile
from pathlib import Path

FILE = "state_version.json"
STATE_VERSION = 3


def _api_projects(data_dir, projects=None):
    """2 (NEW-75): the separate API projects of api_test_config.json move into their applications' API sections."""
    from qeip import api_projects_carry_over
    return api_projects_carry_over.migrate(data_dir, projects=projects)


def _api_project_only_defaults(data_dir):
    """3 (NEW-267): api_test_config.json's installation-wide "targets" (and "framework") default is taken out."""
    from qeip import api_projects_carry_over
    return api_projects_carry_over.migrate_defaults(data_dir)


# [(version, name, function(data_dir))]; version 1 is the baseline. A function may return a sentence for the upgrade
# report (what it moved, what a person must do), shown with its name.
MIGRATIONS = [(2, "api_projects_into_applications", _api_projects),
              (3, "api_targets_default_removed", _api_project_only_defaults)]


class StateNewer(RuntimeError):
    pass


def read(data_dir):
    """The version the data folder's state files are at (0: not versioned yet), or None when the file is unreadable."""
    path = Path(data_dir) / FILE
    if not path.is_file():
        return 0
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _write(data_dir, version):
    path = Path(data_dir) / FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": version}), encoding="utf-8")
    tmp.replace(path)


def _keep_copy(data_dir, old):
    from qeip import private_files
    target = private_files.create_empty(Path(data_dir) / f"qeip.state-v{old}-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(Path(data_dir).glob("*.json")):
            z.write(f, f.name)
    return target


def apply(data_dir, migrations=None, current=None, projects=None):
    """Bring the state files to the code's version; returns the names of the migrations run. StateNewer when the
    files are from a newer VALIQE (or the version file cannot be read): nothing is changed then.
    projects (NEW-216, after a restore): the project ids whose files came back; a migration that takes `projects`
    runs on those only, never on a project made after the backup."""
    migrations = MIGRATIONS if migrations is None else migrations
    current = STATE_VERSION if current is None else current
    found = read(data_dir)
    if found is None:
        raise StateNewer(f"{Path(data_dir) / FILE} cannot be read; fix or remove it (the state is then taken as "
                         "version 1)")
    if found > current:
        raise StateNewer(f"the state files in {data_dir} are at version {found}, newer than this VALIQE's {current}: "
                         "run the newer VALIQE, or restore a backup made by this one")
    pending = [m for m in sorted(migrations, key=lambda m: m[0]) if found < m[0] <= current]
    if pending and found > 0:
        _keep_copy(data_dir, found)
    done = []
    for version, name, step in pending:
        takes = projects is not None and "projects" in inspect.signature(step).parameters
        said = step(Path(data_dir), projects=projects) if takes else step(Path(data_dir))
        _write(data_dir, version)
        if said != "":                       # "": the step found nothing to do (nothing to tell anyone)
            done.append(f"{name}: {said}" if isinstance(said, str) else name)
    if found != current or pending:
        _write(data_dir, current)
    return done
