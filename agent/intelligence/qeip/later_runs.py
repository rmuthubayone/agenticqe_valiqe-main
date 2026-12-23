"""
A built test's runs outside the pipeline (NEW-247 part 2): no fresh data can be made inside a build, so a build's pass
marks the test "checked once" and its next live run counts as the second pass (agent/src/second_pass.py, the one
rule). A built test also runs outside the pipeline's own run stage - in the framework's own runner (a "suite" job: a
build's run when the family map's build_run job is "suite", the Run button, a schedule) and as a step of a live
scenario run. Each such run is kept as a run of the built test it ran, and a test that passed before and failed on
its latest run is held back from live scenario runs (second_pass.held_back) until it passes again on its own run,
or is built again.

A run's file is a built test of the project when it is the file a build of the project published (its
run_report.json outputs.final_suite, whatever the framework): the same file, or - given the framework's root and the
file's path in it - one whose path ends in that path (a framework a person keeps in another place). Only the
request's project's builds (paths.generated) are read and written. A run keeps one result per built test: a
failure when any of its results for the test failed (two browsers, two data rows of one run are one run, never two
passes). A run that ran only part of a test (a scenario step leaving components out, a partial row) is no run of it.

    record(generated, outcomes, by, run)  outcomes: [((root, path), "PASS" | "FAIL", keyword)] of one live run;
                                          {test: CHECKED entry} of the built tests it ran
    not_ready(generated, files)           the built tests of these files held back: [{"test", "state", "why",
                                          "step"?, "keyword"?, "varying"?}]
    scenario_files(steps)                 {step id: (framework root, suite path)} of a scenario's whole-test steps
    refusal_text(held)                    the words of a live run refused for them
"""

import json
from pathlib import Path

from qeip.commands import load_pipeline_module

SRC = Path(__file__).resolve().parents[2] / "src"


def second_pass():
    return load_pipeline_module(SRC / "second_pass.py")


def _published(generated):
    """{test folder: the file its build published} of the project's built tests."""

    found = {}
    for path in sorted(Path(generated).glob("*/run_report.json")) if generated and Path(generated).is_dir() else []:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        final = (report.get("outputs") or {}).get("final_suite") if isinstance(report, dict) else None
        if final and not report.get("error"):
            found[path.parent] = Path(final)
    return found


def _parts(path):
    return [p.casefold() for p in Path(path).parts]


def _same(published, root, path):
    """The published file is this file: the same path, or one ending in its path in its framework (root given)."""

    try:
        if (Path(root) / path if root else Path(path)).resolve() == published.resolve():
            return True
    except OSError:
        pass
    tail = _parts(path) if root and not Path(path).is_absolute() else []
    return bool(tail) and _parts(published)[-len(tail):] == tail


def _folder(published, file):
    root, path = file
    return next((f for f, done in published.items() if path and _same(done, root, path)), None)


def built_tests(generated, files):
    """{key: built test folder} of these files ({key: (framework root or None, path)}) that a build published."""

    published = _published(generated)
    found = {key: _folder(published, file) for key, file in files.items()} if published else {}
    return {key: folder for key, folder in found.items() if folder}


def record(generated, outcomes, by=None, run=None):
    """One live run's results kept as runs of the built tests it ran (one per test: a failure when any failed).
    run: the run's id (its results folder): kept once, whoever reads the run again. Returns {test: CHECKED entry}."""

    sp = second_pass()
    published = _published(generated)
    results = {}
    for file, result, keyword in outcomes if published else []:
        folder = _folder(published, file) if result in (sp.RUN_PASS, sp.RUN_FAIL) else None
        if folder and results.get(folder, (None,))[0] != sp.RUN_FAIL:
            results[folder] = (result, keyword)
    states = {}
    for folder, (result, keyword) in results.items():
        state = sp.record_run(folder, result, keyword=keyword, by=by, run=run)
        if state:
            states[folder.name] = state
    return states


def not_ready(generated, files):
    """The built tests of these files held back from live scenario runs (second_pass.held_back)."""

    sp = second_pass()
    out = []
    for folder in dict.fromkeys(built_tests(generated, files).values()):
        state = sp.state(folder)
        if sp.held_back(state):
            out.append({"test": folder.name, **{k: state[k] for k in ("state", "why", "step", "keyword", "varying")
                                                 if state.get(k)}})
    return out


def scenario_files(steps):
    """{step id: (framework root, suite path)} of a scenario's steps ([(e2e Step, its framework's root)]) that run
    whole tests: a step leaving components of its test out (skip) runs part of it, and is left out."""

    return {step.id: (root, str(step.test)) for step, root in steps
            if getattr(step, "test", None) and not getattr(step, "skip", None) and root}


def confirmed_names(value):
    """The held-back tests a person confirmed to run anyway (a request's "run_anyway": the names the refusal listed and
    the person saw). [] when none; ValueError when it is anything but a list of names."""

    if value in (None, False, ""):
        return []
    if not isinstance(value, list) or not all(isinstance(n, str) and n.strip() for n in value):
        raise ValueError("run_anyway: the names of the held-back tests the person confirmed")
    return [n.strip() for n in value]


def unconfirmed(held, confirmed):
    """The held-back tests that this one confirmation does not name: a test that became held after the person looked
    is not run unseen."""

    return [t for t in held if t["test"] not in set(confirmed)]


def refusal_text(held):
    """The words of a live run refused for its held-back tests."""

    def one(t):
        where = f" at step {t['step']}" if t.get("step") else f" at {t['keyword']}" if t.get("keyword") else ""
        varied = f" (varied: {', '.join(map(str, t['varying']))})" if t.get("varying") else ""
        return f"{t['test']} passed before and failed on a later run{where}{varied}"

    return ("The run was not started: " + "; ".join(one(t) for t in held)
            + ". A test that fails on a later run holds something that differs between runs: it is not ready for "
              "scenarios until it passes again on its own run, or is built again.")
