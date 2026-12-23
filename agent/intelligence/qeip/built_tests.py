"""
Built tests (NEW-151): the one answer to "is this test built, where is its file, where is its data" - for the
request's project, never the installation's.

A test is built when its file is where a build of the test's own project writes it: the project's chosen framework
(Settings > Frameworks, Platform.publish_target), that framework's map (agent/src/framework_maps/<target>.json, read
by the publish engine's own test_files: Apps/<app>/playwright-ts/tests/<test>.spec.ts,
Apps/<app>/Tests/generated/<test>.robot ...) and the application the test belongs to (its folder under Apps/: the
Framework application setting, else the application). A Robot framework also counts where its earlier builds
published: its own publish layout's tests folder (framework.json "publish"), and the pipeline's own output folder
(agent/output) - never another framework's folder.

Its data: the application's data folder (the family map's "app_data", Apps/<app>/Data), then the framework's shared
data folder (its "folder", Test Data), which also holds the common data ("common_sheet") - every data format the
frameworks read (e2e/datasheet.EXTENSIONS). Another project's framework is never looked at. A project with no
framework chosen has no place: framework() is None, and the screens say so instead of "not built".

Without the platform (a PipelineFiles or AppData made on its own: the pipeline's tests), the hooks are unset and the
repository's own publish folder is read (pipeline_files.published_suites), as before.

    built = BuiltTests(paths)
    built.framework_row = lambda: platform.publish_target(None)
    built.app_folder = lambda app: setting or app
    built.tests_by_app = app_data.tests_by_app
    find = built.finder(names); find("t1") -> (path, modified) or (None, None)
    built.place_of("t1").data_files("t1") -> {"json": path or None, "excel": path or None}
"""

from pathlib import Path

from qeip.commands import load_pipeline_module
from qeip.config import state_home

SRC = Path(__file__).resolve().parents[2] / "src"
APPS = "Apps"


def family_part(kind, part):
    """A part of the framework's family map (e2e/framework_maps/<family>.json): "data" - its folders and the common
    sheet's name; "build_run" - what runs a build's tests when it ends. A kind no family knows reads the Robot
    family's (the folders every runtime shares)."""
    from e2e import families
    for name in (kind, "robot"):
        try:
            return dict(families.family(name).get(part) or {})
        except KeyError:
            continue
    return {}


def family_value(kind, key):
    """One value of the framework's own family map (e2e/framework_maps/<family>.json); None for a kind no family
    knows (never another family's: what a framework is not, it does not do)."""
    from e2e import families
    try:
        return families.family(kind).get(key) if kind else None
    except KeyError:
        return None


def framework_target(kind, target=None):
    """The pipeline framework map a framework's tests are written with: its record's own target, else its family's
    ("target": a Robot framework's record names none); None when neither says (no framework chosen)."""
    return target or family_value(kind, "target")


def data_suffixes():
    """Every data format the frameworks read (e2e/datasheet.EXTENSIONS): {"excel": ".xlsx", "json": ".json"}."""
    from e2e import datasheet
    return dict(datasheet.EXTENSIONS)


class Place:
    """One application's place in the project's chosen framework."""

    def __init__(self, framework, app, folder, config):
        self.framework = framework
        self.root = Path(framework["root"])
        self.kind = framework.get("kind")
        self.target = framework_target(self.kind, framework.get("target"))
        self.app = app
        # folder None: the framework's own place (its common data and settings), no application's
        self.app_root = self.root / APPS / str(folder) if folder else None
        data = family_part(self.kind, "data")
        self.data_dir = self.app_root / (data.get("app_data") or "Data") if self.app_root else None
        self.shared_data_dir = self.root / (data.get("folder") or "Test Data")
        self.common_name = data.get("common_sheet") or "Common Test Data"
        self.settings_file = self.root / (data.get("settings_file") or "config.json")
        self._config = config
        self.earlier = None            # a Robot project's: where its earlier builds published (BuiltTests.place)

    def test_files(self, names):
        """{test: where a build writes its file} (the publish engine's own test_files, from the framework's map).
        {} for a map that writes no test files of a test case (an API framework)."""
        names = list(names)
        if not names or not self.target or self.app_root is None:
            return {}
        engine = load_pipeline_module(SRC / "publish_engine.py")
        try:
            files = engine.test_files(self.app_root, names, [self.target])
        except (ValueError, KeyError):
            return {}
        return {t: self.app_root / rel[0] for t, rel in files.items() if rel}

    def _own_layout(self):
        """(a Robot framework's own publish layout - where its earlier builds published -, the publisher), or None."""
        if not family_value(self.kind, "publish_layout"):
            return None
        from qeip.pipeline_files import neutral_paths
        publisher = neutral_paths()
        layout = publisher.publish_layout(self._config, root=self.root)
        return (layout, publisher) if layout else None

    def _layout_tests(self):
        """A Robot framework's own publish layout's tests folder and file name template (earlier builds), or None."""
        own = self._own_layout()
        if not own or not own[0].get("tests"):
            return None
        layout, publisher = own
        name = (publisher.framework_map("robot").get("files") or {}).get("test_name") or "{test}.robot"
        return self.root / layout["tests"], name, publisher

    def page_resource(self, page):
        """The page's resource file where this framework's earlier builds published it (its own publish layout's
        pages folder, else the pipeline's own output folder), named as the publish engine names it; None for a
        framework that keeps no page resources (its locators are in its locator files) (NEW-182)."""
        from qeip.pipeline_files import page_file_stem
        own = self._own_layout()
        if own and own[0].get("pages"):
            file = self.root / own[0]["pages"] / f"{page_file_stem(page)}.resource"
            if file.is_file() or self.earlier is None:
                return file
        return self.earlier.page_resource(page) if self.earlier is not None else None

    def found(self, names):
        """{test: (its built file, modified time)} of the tests that are built here."""
        out = {}
        for test, file in self.test_files(names).items():
            try:
                out[test] = (file, file.stat().st_mtime)
            except OSError:
                continue
        legacy = self._layout_tests()
        if legacy:
            folder, template, publisher = legacy
            for test in names:
                if test in out:
                    continue
                for n in (test, test.lower()):
                    file = folder / publisher.test_file_name(template, n)
                    if file.is_file():
                        out[test] = (file, file.stat().st_mtime)
                        break
        missing = [t for t in names if t not in out]
        if self.earlier is not None and missing:
            out.update(self.earlier.found(missing))
        return out

    def _files_of(self, stem, folders, both_cases):
        out = {kind: None for kind in data_suffixes()}
        for folder in (f for f in folders if f is not None):
            for candidate in ((stem, stem.lower()) if both_cases else (stem,)):
                for kind, suffix in data_suffixes().items():
                    path = folder / f"{candidate}{suffix}"
                    if out[kind] is None and path.is_file():
                        out[kind] = path
            if any(out.values()):
                return out           # the first folder holding the data is the one the run reads
        return out

    def data_files(self, test):
        """{"excel": path or None, "json": path or None} of a test's data: the application's data folder first,
        then the framework's shared one (the runtimes' order)."""
        out = self._files_of(str(test), (self.data_dir, self.shared_data_dir), True)
        return out if any(out.values()) or self.earlier is None else self.earlier.data_files(test)

    def common_files(self):
        """{"excel", "json"} of the framework's common data (Test Data/Common Test Data.*)."""
        out = self._files_of(self.common_name, (self.shared_data_dir,), False)
        return out if any(out.values()) or self.earlier is None else self.earlier.common_files()

    def built_values(self, path):
        """{column: value} the last build wrote into a data file (the publish engine's record beside the
        application, publish_data.load_data_record); {} when it wrote none."""
        if self.earlier is not None and self.earlier.inside(path):
            return self.earlier.built_values(path)
        if self.app_root is None:
            return {}
        try:
            rel = Path(path).resolve().relative_to(self.app_root.resolve()).as_posix()
        except (OSError, ValueError):
            return {}
        record = load_pipeline_module(SRC / "publish_data.py").load_data_record(self.app_root)
        entry = record.get(rel) if isinstance(record, dict) else None
        written = entry.get("written") if isinstance(entry, dict) else None
        return dict(written) if isinstance(written, dict) else {}


class LegacyPlace(Place):
    """Without the platform: the repository's own publish folder (pipeline_files.published_dirs), as before."""

    def __init__(self, paths):
        from qeip.pipeline_files import neutral_paths, published_dirs, published_suite
        dirs = published_dirs(paths)
        self._paths, self._suite = paths, published_suite
        self.framework, self.root, self.kind, self.target, self.app = None, dirs["root"], None, None, None
        self.app_root = None
        self.data_dir = self.shared_data_dir = dirs["data"]
        self.common_name = neutral_paths().COMMON_DATA
        self.settings_file = dirs["root"] / "config.json"
        self.state_dir, self.pages_dir = dirs["state"], dirs["pages"]
        self._config = None
        self.earlier = None

    def found(self, names):
        out = {}
        for test in names:
            file = self._suite(self._paths, test)
            if file is not None:
                out[test] = (file, file.stat().st_mtime)
        return out

    def page_resource(self, page):
        from qeip.pipeline_files import page_file_stem
        return self.pages_dir / f"{page_file_stem(page)}.resource"

    def built_values(self, path):
        """The older publisher's .generated copy of a variable file."""
        from qeip.config import read_json
        try:
            folder = self.data_dir.relative_to(self.root)
        except ValueError:
            return {}
        base = read_json(self.state_dir / ".generated" / folder / f"{Path(path).stem}.json", None)
        return base if isinstance(base, dict) else {}

    def inside(self, path):
        try:
            Path(path).resolve().relative_to(Path(self.data_dir).resolve())
        except (OSError, ValueError):
            return False
        return True


class BuiltTests:
    """The request's project's answer (the platform sets the hooks; see the module text)."""

    def __init__(self, paths):
        self.paths = paths
        self.framework_row = None     # () -> the project's chosen framework record (Platform.publish_target(None))
        self.app_folder = None        # (app) -> its folder under Apps/ (the Framework application setting, else app)
        self.tests_by_app = None      # () -> {app: [test]} of the request's project (AppData.tests_by_app)

    @property
    def scoped(self):
        """Whether the platform set the project's hooks (False: the repository's own publish folder is read)."""
        return self.framework_row is not None

    def _config(self):
        return state_home().config_file("framework.json", self.paths.agent / "framework.json")

    def framework(self, row=None):
        """The project's chosen framework record ({name, root, kind, target}), or None: none chosen. row: a record a
        caller already holds (the locator editor's), read the same way."""
        row = row if row is not None else (self.framework_row() if self.framework_row else None)
        return row if isinstance(row, dict) and row.get("kind") and row.get("root") else None

    def place(self, app):
        """The application's Place in the project's framework; None without a framework, or without a folder (a
        test of no application, and no Framework application set). Without the platform: the repository's own
        publish folder."""
        if not self.scoped:
            return LegacyPlace(self.paths)
        framework = self.framework()
        folder = ((self.app_folder(app) if self.app_folder else None) or app) if framework else None
        return self._with_earlier(Place(framework, app, folder, self._config())) if folder else None

    def _with_earlier(self, place):
        """A Robot project's place also holds what its earlier builds published (pipeline_files.published_dirs): the
        pipeline's own output folder, or this framework's publish layout - never another framework (NEW-151)."""
        if not family_value(place.kind, "publish_layout"):
            return place
        earlier = LegacyPlace(self.paths)
        if Path(earlier.root).resolve() in (Path(self.paths.output).resolve(), place.root.resolve()):
            place.earlier = earlier
            if not place.settings_file.is_file():
                place.settings_file = earlier.settings_file
        return place

    def framework_place(self, row=None):
        """The project's framework's own place (its common data, its settings file); None: none chosen. row: as
        framework()'s."""
        if row is None and not self.scoped:
            return LegacyPlace(self.paths)
        framework = self.framework(row)
        return self._with_earlier(Place(framework, None, None, self._config())) if framework else None

    def apps_of(self):
        """{test: its application ("" for none)} of the request's project's tests (a project with applications of its
        own lists no test of no application, AppData.tests_by_app)."""
        by_app = self.tests_by_app() if self.tests_by_app else {}
        return {t: app or "" for app, tests in by_app.items() for t in tests}

    def place_of(self, test):
        """The Place of one of the project's tests; None when it is not the project's, or nothing is chosen."""
        if not self.scoped:
            return LegacyPlace(self.paths)
        apps = self.apps_of()
        return self.place(apps[test]) if test in apps else None

    def owns(self, test):
        """Whether the test is one of the request's project's (always, without the platform)."""
        return not self.scoped or test in self.apps_of()

    def require(self, test, test_cases):
        """KeyError unless the test is one of the test cases (commands.test_cases()) and the request's project's: another
        project's test is never read (NEW-160, NEW-182)."""
        if test not in {t["name"] for t in test_cases} or not self.owns(test):
            raise KeyError(test)

    def finder(self, names=None):
        """find(test) -> (its built file, modified time) or (None, None), for the tests named (None: all of the
        project's), each in its own application's folder of the project's framework. The framework and every
        folder are found once (BUG-49: thousands of tests per request)."""
        if not self.scoped:
            from qeip.pipeline_files import published_suites
            return published_suites(self.paths)
        wanted = None if names is None else set(names)
        groups = {}
        for test, app in self.apps_of().items():
            if wanted is None or test in wanted:
                groups.setdefault(app, []).append(test)
        found = {}
        for app, tests in groups.items():
            place = self.place(app)
            if place is not None:
                found.update(place.found(tests))
        return lambda name: found.get(name, (None, None))

    def chosen(self):
        """What the screens show of the framework: {"framework": its name or None, "kind"}."""
        if not self.scoped:
            return {"framework": "", "kind": None, "scoped": False}
        row = self.framework()
        return {"framework": row["name"] if row else None, "kind": row.get("kind") if row else None, "scoped": True}
