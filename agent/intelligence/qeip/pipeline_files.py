"""
Pipeline files: read-only views of what the pipeline holds and produced.

    tests_overview   test cases with their last build and run (4.4.1, 4.5.1)
    test_data        data values (secrets masked) and data decisions per test (4.4.3)
    result           the latest run of one test, step by step (4.5.2)
    read_file        a file under the allow-listed folders (/api/file)

Usage:
    pf = PipelineFiles(paths, commands)
    pf.test_data("change_shipping_country")
"""

import os
import re
from pathlib import Path
from urllib.parse import quote

from qeip import ingest, job_result, partial_run, schema
from qeip.commands import load_pipeline_module
from qeip.app_data import cached_summary
from qeip.config import read_json, state_home
from qeip.frameworks import result_files


NEUTRAL_PATHS = Path(__file__).resolve().parents[2] / "src" / "publish_paths.py"


def neutral_paths():
    """The repository's publish_paths module: the publish format every framework shares (data sheet names,
    page file names, where a framework's tests are named by its map)."""
    return load_pipeline_module(NEUTRAL_PATHS)


def _publisher(paths):
    """(publish_paths module, whether the pipeline has its own). A pipeline without publish_paths.py (a repository
    without the pipeline) is read with the repository's; a module that is there and fails is an error, not a
    default."""
    file = paths.src / "publish_paths.py"
    if file.exists():
        return load_pipeline_module(file), True
    return neutral_paths(), False


def published_dirs(paths):
    """
    Where builds publish (publish_paths.py): the active framework (QE_FRAMEWORK_DIR,
    set by frameworks.apply_active; else the one agent/framework.json names), in its
    layout, else agent/output. {"root", "tests", "pages", "data", "common", "state"}
    (common: the common resource file; state: the publisher's own files - the text it
    generated for each file, the hand edits it found).
    """

    config = state_home().config_file("framework.json", paths.agent / "framework.json")   # GAP-94
    publisher, own = _publisher(paths)
    if own:
        root = Path(publisher.default_output(config))
        layout = publisher.layout_for(root, config)
    else:                      # a pipeline without publish_paths.py: its default folder
        root, layout = paths.output, dict(publisher.DEFAULT_LAYOUT)
    return {"root": root, "state": root / (layout.get("state") or ""),
            **{part: root / layout[part] for part in ("tests", "pages", "data", "common")}}


def page_file_stem(page):
    """A page's resource file name without .resource (publish_paths.page_file_name)."""

    return neutral_paths().page_file_name(page)


def _suite_naming(paths):
    """(folder, file name template, publish_paths) of the active framework's published tests: a script framework's
    from its map (files.test), else the layout's tests folder (publish_paths.test_template)."""
    from qeip.frameworks import script_target
    publisher, own = _publisher(paths)
    config = state_home().config_file("framework.json", paths.agent / "framework.json")   # GAP-94
    root = Path(publisher.default_output(config)) if own else paths.output
    # a script framework's project (its map's "detect") is the framework folder itself, with or without a layout
    project = Path(publisher.framework_dir(config)) if own else None
    target = script_target(project) if project else None
    if target:
        root = project
    folder, template = publisher.test_template(root, target, config)
    if target and not folder.is_dir() and (root / publisher.framework_map(target).get("files", {}).get("folder", "")).is_dir():
        folder = root / publisher.framework_map(target)["files"]["folder"] / folder.relative_to(root)
    return folder, template, publisher


def published_suite(paths, name):
    """
    A test's published suite, or None: where the active framework publishes it - its map's test file
    (tests/<test>.spec.ts, tests/test_<test>.py ...), else the layout's tests folder (publish_paths.test_template).
    """

    folder, template, publisher = _suite_naming(paths)
    candidates = [folder / publisher.test_file_name(template, n) for n in (name, name.lower())]
    return next((c for c in candidates if c.exists()), None)


def published_suites(paths):
    """
    published_suite for many tests at once (BUG-49): where builds publish is found once and the suites folder
    listed once, as it is now. Returns find(name) -> (suite path, modified time) or (None, None); the same
    suite published_suite finds (case-insensitive on Windows, as the file system is there).
    """

    folder, template, publisher = _suite_naming(paths)
    found = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_file():
                    key = entry.name.lower() if os.name == "nt" else entry.name
                    found.setdefault(key, entry.stat().st_mtime)
    except OSError:            # no suites folder (nothing published yet)
        pass

    def find(name):
        for n in (name, name.lower()):
            file = publisher.test_file_name(template, n)
            modified = found.get(file.lower() if os.name == "nt" else file)
            if modified is not None:
                return folder / file, modified
        return None, None

    return find


def older_than_build(built_at, result_at):
    """RES-B: whether the suite was rebuilt after the result's run (a run does not write the suite, so a later
    suite time is a later build). Either time missing: not known, so not older."""
    try:
        return float(built_at) > float(result_at) + EDIT_SLACK_S
    except (TypeError, ValueError):
        return False


def test_case_summary(path):
    """What the test list shows of a test case file: its objective and number of steps."""
    try:
        case = read_json(path, {}) or {}
    except ValueError:         # not JSON: the list says why (Commands.test_case_errors)
        case = {}
    case = case if isinstance(case, dict) else {}
    return {"objective": case.get("objective"), "steps": len(case.get("steps") or [])}


def run_report_summary(path):
    """What the test list shows of a test's last run report (generated/<test>/run_report.json), or None."""
    try:
        report = read_json(path, None)
    except ValueError:
        return None
    if not isinstance(report, dict):
        return None
    robot = report.get("run_result") or report.get("robot") or {}
    steps = report.get("steps") or []
    return {"at": Path(path).stat().st_mtime, "run": report.get("run"),
            "result": robot.get("result"), "step_counts": robot.get("step_counts"),
            "ran_of": partial_run.of_test({"run": robot.get("result"), "step_counts": robot.get("step_counts")}),
            "located": sum(1 for s in steps if isinstance(s, dict) and s.get("status")
                           in ("MATCH", "NOT_REQUIRED", "PAGE_TEXT", "PAGE_STATE")),
            "steps": len(steps), "error": report.get("error")}


MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_SCREENSHOTS = 50
SHOT_SLACK_S = 5.0     # a picture written just before the run is timed
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
# Files of a Robot results folder served as they are (log.html loads its screenshots by relative path).
RESULT_TYPES = {".html": "text/html; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
                ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".xml": "text/xml; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                ".htm": "text/html; charset=utf-8", ".pdf": "application/pdf",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
# Evidence documents a framework writes into a run's result folder (RESULT_FORMAT: word, pdf or html) and the run's
# own report pages. Word and PDF are offered as downloads; HTML opens sandboxed like the run's log.
DOCUMENT_KINDS = {".docx": "Word", ".pdf": "PDF", ".html": "HTML", ".htm": "HTML"}
DOWNLOAD_SUFFIXES = {".docx", ".pdf"}
MAX_DOCUMENTS = 100


def evidence_documents(base):
    """The Word, PDF and HTML documents in a run's result folder (and below), newest first:
    [{name, path (relative, posix), kind, size, at}]. Secret-looking files are never listed."""
    base = Path(base)
    if not base.is_dir():
        return []
    root = base.resolve()
    found = []
    for f in base.rglob("*"):
        kind = DOCUMENT_KINDS.get(f.suffix.lower())
        if kind is None or not f.is_file() or SECRET_FILE.search(f.name):
            continue
        real = f.resolve()
        if root not in real.parents:            # a link out of the folder is not evidence of this run
            continue
        st = f.stat()
        found.append({"name": f.name, "path": f.relative_to(base).as_posix(), "kind": kind,
                      "size": st.st_size, "at": st.st_mtime})
    found.sort(key=lambda d: (-d["at"], d["path"]))
    return found[:MAX_DOCUMENTS]

SECRET_FILE = re.compile(r"secret|credential|password|\.env$|^\.env|\.key$|\.pem$", re.I)   # never shown, any root

TEXT_SUFFIXES = {".json", ".txt", ".log", ".md", ".py", ".xml",
                 ".html", ".csv", ".yaml", ".yml"}


EDIT_SLACK_S = 2        # a file written by the build itself is at most this older than its manifest


# ============================================================
# PipelineFiles
# ============================================================

class PipelineFiles:
    def __init__(self, paths, commands, store=None):
        from qeip.built_tests import BuiltTests
        self.paths = paths
        self.commands = commands
        self.store = store
        self.built = BuiltTests(paths)    # NEW-151: the platform's, scoped to the request's project

    # ---------------- tests ----------------

    def _rel(self, path):
        """paths.rel without resolving the path again: the listed files are already absolute (thousands per
        request, BUG-49)."""
        try:
            return str(Path(path).relative_to(self.paths.repo))
        except ValueError:
            return self.paths.rel(path)

    def tests_overview(self, names=None):
        """names: the selected application's tests (AppData.owned); None lists every test. Each test's file
        and run report are read again only when they changed; where builds publish is found once (BUG-49): the
        request's project's framework, in each test's application (built_tests, NEW-151)."""
        out = []
        suites = self.built.finder(names)
        generated = self.paths.generated
        for t in self.commands.test_cases():
            name = t["name"]
            if names is not None and name not in names:
                continue
            case = cached_summary(t["file"], "test_list", test_case_summary) or {"objective": None, "steps": 0}
            report = cached_summary(generated / name / "run_report.json", "run_report", run_report_summary)
            suite, built_at = suites(name)
            if report:
                report = dict(report, older_than_build=older_than_build(built_at, report.get("at")))
            out.append({"name": name, "file": self._rel(t["file"]),
                        "objective": case["objective"], "steps": case["steps"],
                        "published": self._rel(suite) if suite else None,
                        "built_at": built_at,
                        "last_report": dict(report) if report else None})
        return out

    # ---------------- test data (4.4.3) ----------------

    def test_data(self, test):
        """The test's data file, values and data decisions: its data in the request's project's framework (built_tests,
        NEW-182), never the installation's publish folder nor another project's; a project with no framework chosen
        has none, and says so (no_framework). KeyError for a test that is not the project's."""
        test_cases = self.commands.test_cases()
        self.built.require(test, test_cases)
        place = self.built.place_of(test)
        files = place.data_files(test) if place is not None else {}
        data_file = files.get("json") or files.get("excel")
        values = read_json(files["json"], {}) if files.get("json") else None
        secrets = _secret_values(values)
        if isinstance(values, dict):
            values = _mask_deep(values)
        review = read_json(self.paths.generated / test / "data_review.json", None)
        decisions = (review or {}).get("decisions") if isinstance(review, dict) else None
        if isinstance(decisions, list):
            # A decision quotes the step's value: a card number or a PIN is masked as in the data file.
            decisions = [{**d, "value": schema.MASK} if isinstance(d, dict) and str(d.get("value")) in secrets else d
                         for d in decisions]
        corrections = None
        for t in test_cases:
            if t["name"] == test:
                corr = Path(t["file"]).parent / "data_decisions.json"
                if corr.exists():
                    corrections = self.paths.rel(corr)
        out = {"test": test, "data_file": self.paths.rel(data_file) if data_file else None,
               "values": values, "decisions": decisions, "corrections_file": corrections}
        if self.built.scoped and self.built.framework() is None:
            from qeip.commands import NO_FRAMEWORK
            out["no_framework"] = NO_FRAMEWORK
        return out

    # ---------------- run result (4.5.2) ----------------

    def job_result(self, test, job_id):
        """RUN-D: (run_report.json path, results folder) a run job kept for the test; KeyError when it kept none."""
        folder = ingest.job_results_folder(self.paths.data, job_id, test)
        if folder is None or not (folder / "run_report.json").is_file() or not (folder / "results").is_dir():
            raise KeyError(test)
        root = (self.paths.data / ingest.JOB_RESULTS).resolve()
        if root not in folder.resolve().parents:
            raise KeyError(test)
        return folder / "run_report.json", folder / "results"

    def result(self, test, job=None):
        if job:
            report_path, kept = self.job_result(test, job)
        else:
            report_path, kept = self.paths.generated / test / "run_report.json", None
        report = read_json(report_path, None)
        if not isinstance(report, dict):
            raise KeyError(test)
        robot = report.get("run_result") or report.get("robot") or {}
        links = {}
        report_links = []
        screenshots = []
        base = kept if kept is not None else self.results_dir(test, report)
        if base is not None:
            # the report files the family maps name (frameworks.result_files): those this run wrote
            for link in result_files():
                if (base / link["file"]).exists():
                    links[link["file"]] = self.paths.rel(base / link["file"])
                    report_links.append({**link, "path": links[link["file"]]})
            # Robot / Browser library failure screenshots (browser/screenshot/*.png ...).
            # RES-C: only the pictures this run wrote (the folder keeps the earlier runs'), newest first. The run's
            # start is the report's write time less its seconds; a report without seconds cannot say, so none is cut.
            try:
                started = report_path.stat().st_mtime - float(report.get("seconds")) - SHOT_SLACK_S
            except (TypeError, ValueError):
                started = None
            every = sorted((p for p in base.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            shots = [p for p in every if started is None or p.stat().st_mtime >= started]
            # no picture passes the time cut although the run failed (a clock that disagrees, a report written long
            # after the run): show the folder's pictures, newest first, rather than none
            failed = str(robot.get("result") or "").upper() in job_result.FAILED_RUNS or bool(report.get("error"))
            if not shots and every and failed:
                shots = every
            for p in shots[:MAX_SCREENSHOTS]:
                screenshots.append({"name": p.name, "path": p.relative_to(base).as_posix(),
                                    "at": p.stat().st_mtime})
        steps = []
        for s in report.get("steps") or []:
            if isinstance(s, dict):
                steps.append({"step": s.get("step"), "label": s.get("label"),
                              "capability": s.get("capability"), "locate": s.get("status"),
                              "page": s.get("page"), "run": s.get("run"),
                              "message": s.get("run_message") or s.get("reason"),
                              "diagnosis": s.get("diagnosis")})
        at = report_path.stat().st_mtime
        return {"test": test, "at": at, "run": report.get("run"),
                "older_than_build": older_than_build(self.built.finder([test])(test)[1], at),
                "result": robot.get("result"), "mode": robot.get("mode"),
                "ran_of": partial_run.of_test({"run": robot.get("result"), "step_counts": robot.get("step_counts")}),
                "failure": robot.get("failure"), "step_counts": robot.get("step_counts"),
                "warnings": robot.get("warnings"), "steps": steps, "links": links, "report_links": report_links,
                "screenshots": screenshots,
                "documents": evidence_documents(base) if base is not None else [],
                "files_url": (f"/api/results/{quote(test)}/jobs/{quote(str(job))}/files/" if job
                              else f"/api/results/{quote(test)}/files/") if base is not None else None,
                "job": job or None,
                "left_out": (read_json(kept.parent / ingest.LEFT_OUT, []) or []) if kept is not None else [],
                "error": report.get("error"), "seconds": report.get("seconds")}

    def results_dir(self, test, report=None):
        """The test's Robot results folder (run_report.json outputs.results), or None."""
        if report is None:
            report = read_json(self.paths.generated / test / "run_report.json", None)
        results = ((report or {}).get("outputs") or {}).get("results") if isinstance(report, dict) else None
        if not isinstance(results, str):
            return None
        base = self.paths.resolve(results)
        if not base.exists():
            base = self.paths.agent / results
        return base if base.is_dir() else None

    def result_file(self, test, rel, job=None):
        """(bytes, content type) of a file in the test's results folder (log.html, screenshots ...); with a job, the
        folder that run job kept for it."""
        if test not in {t["name"] for t in self.commands.test_cases()}:
            raise KeyError(test)
        base = self.job_result(test, job)[1] if job else self.results_dir(test)
        if base is None:
            raise FileNotFoundError(rel)
        target = (base / rel).resolve()
        if base.resolve() not in target.parents:
            raise PermissionError("outside the results folder")
        ctype = RESULT_TYPES.get(target.suffix.lower())
        if ctype is None:
            raise PermissionError("not a results file the platform serves")
        if not target.is_file():
            raise FileNotFoundError(rel)
        return target.read_bytes(), ctype

    # ---------------- files ----------------

    def readable(self, rel):
        """The file a path names, resolved, when the platform may show it: inside a folder it may read, never a
        secret file or a hidden folder (PermissionError; ValueError: no path). The check of every file /api/file
        and /api/raw serve, and of each file a page opened there reaches by its results link (NEW-190)."""
        if not isinstance(rel, str) or not rel:
            raise ValueError("path required")
        target = self.paths.resolve(rel).resolve()
        if not any(target == root.resolve() or root.resolve() in target.parents
                   for root in self.paths.readable_roots()):
            raise PermissionError("outside the folders the platform may read")
        if SECRET_FILE.search(target.name) or any(part.startswith(".") for part in target.parts[-4:-1]):
            raise PermissionError("the platform never shows secret files or hidden folders")
        return target

    def read_file(self, rel):
        target = self.readable(rel)
        if not target.is_file():
            raise FileNotFoundError(rel)
        size = target.stat().st_size
        if target.suffix.lower() not in TEXT_SUFFIXES | neutral_paths().published_suffixes():
            raise PermissionError("not a text file the platform shows")
        data = target.read_bytes()[:MAX_FILE_BYTES]
        text = data.decode("utf-8", errors="replace")
        if target.suffix.lower() == ".json" and target.parent.name == "data":
            text = _mask_json_text(text)
        return {"path": self.paths.rel(target), "size": size, "truncated": size > MAX_FILE_BYTES,
                "suffix": target.suffix.lower(), "text": text, "modified": target.stat().st_mtime}


def _secret_values(value):
    """The values under secret-looking names anywhere in a data file (as text)."""
    return {str(v) for _, v in schema.secret_cells(value) if v not in (None, "")}


def _mask_deep(value):
    if isinstance(value, dict):
        masked = schema.mask_map({k: v for k, v in value.items() if not isinstance(v, (dict, list))})
        return {k: (_mask_deep(v) if isinstance(v, (dict, list)) else masked[k])
                for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_deep(v) for v in value]
    return value


def _mask_json_text(text):
    import json
    try:
        return json.dumps(_mask_deep(json.loads(text)), indent=2, ensure_ascii=False)
    except ValueError:
        return text
