"""
Publish paths: the path check the publishing route shares (ARC-13): the publish engine
(publish_engine.write_files), for Robot and every script target (framework_publisher). Files are written whole by
safe_files.write_text.

    SUITE                  the default suite name (the generated tests are read from workspace.generated_dir())
    collect_overlays       the popup controls the tests' crawl closed (what the engine's pages close first)
    PageNameClash          pages whose names differ only in case
    inside(root, path)    whether a path is within the folder a route publishes into: a name read from a
                          manifest or made from a test ("../x", an absolute path, a link out) never reaches
                          outside it, to be written or removed

Usage:
    from publish_paths import inside
    if inside(root, root / relative):
        ...
"""

import json
import re
from pathlib import Path

from qe_common import POPUPS_FILE, framework_dir, publish_layout
from workspace import output_dir

SUITE = "generated_test"
MAPS_DIR = Path(__file__).resolve().parent / "framework_maps"

# A data file in the framework's own format (its Get Data / Set Data): {"Data": [row, ...]}, a column per field;
# the same rows in <test>.xlsx, sheet "Data"; the fields the common data holds are not the test's columns.
DATA_SHEET = "Data"
COMMON_DATA = "Common Test Data"
NEW_ROW = {"Environment": "QA", "Identifier": "DEFAULT"}

# Where each kind of file goes under the output folder. Published into
# the framework the agents write to (agent/framework.json "publish"),
# its own layout: {"tests": "Tests/ECommerce", "pages": "Resources/pages",
# "data": "Test Data", "common": "Resources/Common.resource",
# "own_common": true, "state": ".agent"} - own_common: the framework's
# common resource holds the shared keywords (not written; a keyword it
# lacks is a warning); state: the publisher's own files (MANIFEST,
# BASE_DIR, REPLACED_DIR, EDITS_REPORT); suite_setup, suite_teardown,
# test_teardown, data_sheet: the framework's test template - empty / null:
# found in its common resource (framework_template).
DEFAULT_LAYOUT = {"tests": "tests", "pages": "pages", "data": "data", "common": "common.resource",
                  "own_common": False, "state": "", "suite_setup": "", "suite_teardown": "",
                  "test_teardown": "", "data_sheet": None}


def inside(root, path):
    """Whether path is root or within it, links and '..' resolved."""

    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False
    return True


class PageNameClash(ValueError):
    """Pages whose names differ only in case: one resource file where case does not count (Windows)."""


def collect_overlays(generated, tests):
    """
    The popup controls the tests' crawl closed on their pages (each test's
    generated/<test>/popup_controls.json, orchestrator.py), in first-seen
    order: what Click As User closes when a popup covers its element.
    """

    controls = []
    for test in tests:
        file = Path(generated) / test / POPUPS_FILE
        if file.exists():
            for control in json.loads(file.read_text(encoding="utf-8")).get("controls") or []:
                if control not in controls:
                    controls.append(control)
    return controls


def publish_config(config_file=None):
    """The framework's publish layout (qe_common.publish_layout: agent/framework.json "publish", the
    framework's own .agent/publish.json over it; None without one)."""

    return publish_layout(config_file)


def default_output(config_file=None):
    """Where the files are published: the framework (its "publish" layout), else agent/output."""

    return framework_dir(config_file) if publish_config(config_file) else output_dir(__file__)


def layout_for(output, config_file=None):
    """The layout of an output folder: the framework's own when it is the framework, else DEFAULT_LAYOUT."""

    config = publish_config(config_file)

    if config and Path(output).resolve() == framework_dir(config_file):
        return {**DEFAULT_LAYOUT, **config}

    return dict(DEFAULT_LAYOUT)


def framework_map(target):
    """A framework map's data (agent/src/framework_maps/<target>.json, or the one whose "framework" is target)."""

    for path in sorted(MAPS_DIR.glob("*.json")):
        try:
            amap = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(amap, dict) and (amap.get("framework") or path.stem) == target:
            return amap
    return {}


def step_comment(target):
    """The text that starts a step's comment line in a framework's files: its map's "step_comment" ("" if none)."""

    return framework_map(target).get("step_comment") or ""


def test_template(output, target=None, config_file=None):
    """
    Where a framework's published tests are and how each is named: (folder, file name template), the template
    with {test} (the test's name) and {test_snake}. target: a script framework's map name (its files.test is
    relative to the project folder, "tests/{test}.spec.ts"); none: the layout's tests folder and the Robot
    map's files.test_name.
    """

    if target:
        template = (framework_map(target).get("files") or {}).get("test") or ""
        if template:
            folder, _, name = template.rpartition("/")
            return Path(output) / folder, name
    name = (framework_map("robot").get("files") or {}).get("test_name") or "{test}"
    return Path(output) / layout_for(output, config_file)["tests"], name


def published_suffixes():
    """The file name endings of what the frameworks publish (their maps' files.test / test_name / page / app):
    ".robot", ".resource", ".ts", ".py" ..."""

    found = set()
    for path in sorted(MAPS_DIR.glob("*.json")):
        try:
            files = (json.loads(path.read_text(encoding="utf-8")) or {}).get("files") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for key in ("test", "test_name", "page", "app"):
            suffix = Path(str(files.get(key) or "")).suffix
            if suffix:
                found.add(suffix)
    return found


def test_file_name(template, test):
    """A test's published file name from a template of test_template."""

    if "{test_snake}" in template:
        from script_publisher import snake
        template = template.replace("{test_snake}", snake(test, any_letters=True))
    return template.replace("{test}", str(test))


def test_file(output, test, config_file=None, target=None):
    """A published test's file."""

    folder, template = test_template(output, target, config_file)
    return folder / test_file_name(template, test)


def page_file_name(page, unplaced="Application"):
    """A page name usable as a resource file name (no dots: "Page.Keyword" splits at the dot)."""

    return re.sub(r"[^A-Za-z0-9_ -]+", "_", str(page or "")).strip(" _") or unplaced
