"""Planning and running a scenario.

Each step is one run of its framework's family (its adapter, e2e/families.py) in its framework's folder, with that
framework's own settings, so every framework runs as it does on its own (its config, libraries, resources, common
data; one desktop application at a time): a Robot step one Robot run (e2e/robot_steps.py), a Playwright step one
Playwright run (e2e/playwright.py). With Robot Framework installed, every step's result is also in one log, report
and execution report; without it, each step's own result (its folder, run.json) is the record:

    Results/<scenario>-<time>/
        01 <step id>/          the step: its suite (copied or generated), app.json, Data/<suite>.<ext> (the data
                               sheet it ran with, with the values it wrote), variables.json, outputs.jsonl (what it
                               produced), output.xml, evidence/
        02 <step id>/ ...
        log.html, report.html, output.xml    every step's run in one log and report (rebot)
        report/                the execution report (Libraries/ExecutionReport.py): a page per step with its data,
                               validation points and screenshots, and index.html (EXECUTION_REPORT in config.json)
        run.json               per step: status, the data it got (and from where), what it produced
    With several scenario data rows, a Row <n> folder per row, each as above, and one log and report for all.

A step runs after the step before it has finished; when one fails the next ones are not run (the scenario's
"stop_on_failure": false runs them, as far as their data allows).

A step commented out ("disabled": true) is not run, nor are the steps before the one a run starts from (--from):
what such a step gives the later steps comes from the last run of the scenario that passed it (its run.json).
A run executed until a step (--until) ends after it: the steps after it are skipped, not failed.
A file STOP in the results folder stops the run: the step running is ended, the next ones are not run, and the
log, report and run.json are written as for any run.

Values for one run (a request from Teams...): {column: value} over every scenario data row, in place of the sheet's
values for those columns, for this run only; the data sheet and the frameworks' data are not changed. They come in
the environment variable E2E_VALUES (JSON), never on the command line or in a file: the portal keeps a job's command,
not its environment. run.json records them (secret columns masked) with who asked for the run ("requested_by").

One run at a time per Results folder (one SAP GUI): a run holds <results root>/.running.json - {pid, scenario,
results, requested_by, started} - while it runs, and a second run there is refused (RunBusy). Whoever starts runs
(the builder, the portal, run.ps1, a Teams listener) reads it with running() to wait its turn.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from e2e import datasheet, secret_columns
from e2e.config import project_folder, scenario_rows, timeout_seconds
from e2e.groups import (KILL_GRACE_SECONDS, PARALLEL_MAX, STOP_FILE, _Prefixed, kill_tree, last_values,  # noqa: F401
                        new_group, only_runs, read_earlier_runs, request_stop, run_group, usual_seconds)
from e2e.locks import (BESIDE_LOCK, BESIDE_LOCKS, LOCK_MAX_HOURS, RESERVED, RUN_LOCK, RunBusy, _HELD, _HELD_LOCK,  # noqa: F401
                         _beside_holder, _holder, _lock_holder, _row_file, free_row, pool_key, process_alive,
                         release_rows, reserve_rows, running, take_run_lock, data_pool)
from e2e.planning import (FIRST, StartRefused, _add_excel_columns, _add_json_columns, _framework_problem, _requirements, _secrets_of, data_needs, end_index, inside_branch, masked, new_context, plan_json, plan_scenario, precheck, print_plan, shown, start_index, template, unresolved)  # noqa: F401
from e2e.planner import MISSING, Planner, expected
from e2e.refs import RUN_EPOCH, Context, Pending, refs_in

EXECUTION_REPORT = Path(__file__).resolve().parent / "robot" / "ExecutionReport.py"
STOPPED = -1                    # run_step's return code of a step ended by a stop
TIMED_OUT = -2                  # _robot's return code of a step ended at its time limit (GAP-63)
VALUES_ENV = "E2E_VALUES"       # values for one run: JSON {column: value}



def values_from_env(environ=None):
    """The values for this run from E2E_VALUES ({} when it is not set); ValueError when it is not a JSON object of
    column -> text."""
    raw = (os.environ if environ is None else environ).get(VALUES_ENV, "")
    if not raw.strip():
        return {}
    try:
        values = json.loads(raw)
    except ValueError as error:
        raise ValueError(f"{VALUES_ENV} is not valid JSON: {error}") from None
    if not isinstance(values, dict) or not all(isinstance(k, str) and k.strip() for k in values):
        raise ValueError(f"{VALUES_ENV}: a JSON object of column -> value")
    return {k.strip(): "" if v is None else str(v) for k, v in values.items()}


def robot_installed():
    """Whether the robot package can be imported here: it makes the scenario's combined log and report (rebot) and a
    Playwright step's output.xml. A scenario plans, checks and runs without it."""
    try:
        import robot  # noqa: F401
    except ImportError:
        return False
    return True


RUN_NUMBERS = Path(tempfile.gettempdir()) / "valiqe-run-numbers"     # the numbers taken on this machine (BUG-80)
RUN_NUMBERS_KEPT = 86400                # numbers older than this many seconds are forgotten
_numbers_lock = threading.Lock()
_last_number = [0]


def new_run_number(now=None, folder=None):
    """{{run.number}} of a run's data row: the seconds from 2020 when it starts, or, when a run on this machine took
    that number already (runs side by side, rows started in the same second: BUG-80), the next one no run took. Each
    number is claimed by creating its file in folder (RUN_NUMBERS) alone, so runs of other processes never share one.
    A folder that cannot be written: the seconds, still never the same twice in this process."""
    number = int((time.time() if now is None else now) - RUN_EPOCH)
    folder = Path(folder or RUN_NUMBERS)
    with _numbers_lock:
        candidate = max(number, _last_number[0] + 1)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.iterdir():
                if old.name.isdigit() and int(old.name) < number - RUN_NUMBERS_KEPT:
                    old.unlink(missing_ok=True)
            while True:
                try:
                    os.close(os.open(folder / str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                    break
                except FileExistsError:
                    candidate += 1
        except OSError:
            pass
        _last_number[0] = candidate
        return candidate


# ---------------------------------------------------------------- run

class Runner:
    def __init__(self, scenario, frameworks, config, robot_options=(), rows=None, dryrun=False, out=sys.stdout,
                 start=None, until=None, browser=None, values=None, requested_by=None, environment=None,
                 lock=True, edition=None, earlier=None, manual=None):
        """start: the step (number from 1, or id) the run starts from; the steps before it are not run.
        until: the step the run ends with; the steps after it are not run.
        browser: "headed" / "headless" for every Playwright step (headed: Robot steps get -v HEADLESS:False,
        unless their options set HEADLESS); None: each test's own setting.
        values: {column: value} for this run, over every data row (values_from_env).
        requested_by: who asked for the run (a Teams user...), recorded in run.json.
        environment: the environment chosen for the run (GAP-26): every step that names none of its own runs in
        it, over frameworks.json's and the data's Environment; recorded in run.json.
        earlier: the names of the folder's runs whose values the steps not run may reuse (the platform's list of
        the project's own runs, NEW-215); None: every run of the folder.
        manual: the steps of this run done by hand (e2e/manual_steps.py: the run pauses there for Continue)."""
        self.scenario, self.frameworks, self.config = scenario, frameworks, config
        self.manual = manual or None
        self.manual_timed_out = False
        self.environment = environment or None
        self.edition = edition or None  # the edition that started the run (api_steps.EDITION_ENV): names its screens
        self.lock = lock                # False: a group of runs holds the Results folder's lock (run_group)
        self.values = dict(values or {})
        self.requested_by = requested_by or None
        self.earlier = only_runs(earlier)  # the runs it may reuse values from (None: every run of the folder)
        self.start_note = []
        self.start = start_index(scenario, start, self.start_note)
        self.end = end_index(scenario, until, self.start)
        self.stop_file = None
        self.was_stopped = False        # stopped, and the clean-up steps ran after it (GAP-27)
        self.run_dir = None
        self.robot_options = list(robot_options)
        self.browser = browser
        self.wanted_rows = rows
        self.dryrun = dryrun
        self.out = out
        self.planner = Planner(frameworks)
        # how long a step and the whole run may take (GAP-63): config.json's, else the plain defaults
        self.step_seconds = timeout_seconds(config, "STEP_TIMEOUT_MINUTES")
        self.run_seconds = timeout_seconds(config, "RUN_TIMEOUT_MINUTES")
        self.run_deadline = None        # set when the run starts
        self.timed_out = None           # what ran over its time, in words
        self._step_deadline = None      # of the step running now (_robot ends it then)
        self._step_timed_out = None     # why _robot ended the step running now

    def say(self, text=""):
        print(text, file=self.out, flush=True)

    def run(self, results=None):
        sheet, rows = scenario_rows(self.scenario, self.config)
        rows = [{**row, **self.values} for row in rows]       # this run's values win over the sheet's
        numbers = self.wanted_rows or list(range(1, len(rows) + 1))
        for n in numbers:
            if not 1 <= n <= len(rows):
                raise ValueError(f"the scenario data has {len(rows)} row(s); row {n} was asked for")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir = Path(results or project_folder() / "Results" / f"{self.scenario.file.stem}-{stamp}")
        lock = take_run_lock(run_dir.parent, {"scenario": self.scenario.name, "results": str(run_dir),
                                              "requested_by": self.requested_by or ""}) if self.lock else None
        held = []
        try:
            # its data rows, held while it runs (GAP-27): no other run takes them
            pool = data_pool(self.scenario.file, self.scenario.reservation)
            info = {"scenario": self.scenario.name, "results": str(run_dir)}
            if self.scenario.reservation.get("take") == "one free row" and not self.wanted_rows:
                number, held = free_row(run_dir.parent, pool, len(rows), info)
                numbers = [number]
            else:
                held = reserve_rows(run_dir.parent, pool, numbers, info)
            self.reserved = {"pool": pool, "rows": numbers}
            return self._run(sheet, rows, numbers, run_dir)
        finally:
            release_rows(held)
            if lock:
                lock.unlink(missing_ok=True)

    def hosts_refused(self):
        """The message that refuses the whole run (a server its API steps name is not allowed, DEC-07), or None. The
        steps it would run only."""
        from e2e import api_steps
        return api_steps.scenario_message(self.scenario, self.config, self.environment, self.start, self.end,
                                          self.edition)

    def _run(self, sheet, rows, numbers, run_dir):
        run_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir = run_dir
        self.stop_file = run_dir / STOP_FILE
        self.stop_file.unlink(missing_ok=True)
        self.run_deadline = time.monotonic() + self.run_seconds if self.run_seconds else None
        earlier = last_values(self.scenario.name, run_dir.parent, exclude=run_dir, hidden=self.earlier)
        summary = {"scenario": self.scenario.name, "file": str(self.scenario.file), "data": str(sheet or ""),
                   "started": datetime.now().isoformat(timespec="seconds"), "rows": []}
        if self.requested_by:
            summary["requested_by"] = self.requested_by
        if self.environment:
            summary["environment"] = self.environment
        if getattr(self, "reserved", None):
            summary["reserved"] = self.reserved
        if self.values:
            summary["values"] = {c: masked(c, v) for c, v in self.values.items()}
        outputs = []
        try:
            refused = self.hosts_refused()
            if refused:                         # DEC-07: before any step runs, a dry run too
                raise StartRefused(refused)
            for n in numbers:
                folder = run_dir if len(numbers) == 1 else run_dir / f"Row {n}"
                if len(numbers) > 1:
                    self.say(f"\n=== {self.scenario.name}: data row {n}")
                row_summary = self.run_row(rows[n - 1], folder, earlier.get(n, {}))
                row_summary["row"] = n
                summary["rows"].append(row_summary)
                merged = self.merge(folder, [s["output"] for s in row_summary["steps"] if s.get("output")],
                                    self.scenario.name if len(numbers) == 1 else f"Row {n}", log=len(numbers) == 1)
                if merged:
                    outputs.append(merged)
            if len(numbers) > 1 and outputs:
                self.merge(run_dir, outputs, self.scenario.name, log=True)
        except Exception as error:              # the run ends here, but with its record (BUG-39)
            summary["error"] = str(error) if isinstance(error, StartRefused) else f"{type(error).__name__}: {error}"
            self.say(f"\nERROR    the run stopped: {summary['error']}")
        summary["finished"] = datetime.now().isoformat(timespec="seconds")
        failed = sum(1 for r in summary["rows"] for s in r["steps"] if s["status"] not in ("PASS", "SKIPPED"))
        failed += bool(summary.get("error"))
        failed += sum(1 for r in summary["rows"] if r.get("error"))      # a loop that did not end (GAP-27)
        if self.timed_out:                      # a step or the run ran over its time (GAP-63): never a pass
            summary["timed_out"] = self.timed_out
            failed = max(failed, 1)
        summary["failed_steps"] = failed
        first = first_failed_step(summary)
        if first:
            summary["first_failure"] = first
        if self.halted():
            summary["stopped"] = True
        if self.manual_timed_out:
            from e2e.manual_steps import TIMED_OUT
            summary["stopped_because"] = TIMED_OUT
        if self.start:
            summary["started_from"] = self.start + 1
        if self.end < len(self.scenario.steps) - 1:
            summary["ended_at"] = self.end + 1
        if self.dryrun:
            summary["dry"] = True             # the dashboard counts live and dry runs apart (metrics.py)
        (run_dir / "run.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str) + "\n",
                                          encoding="utf-8")
        self.execution_report(run_dir)
        self.hide_secrets(run_dir)                  # RES-A: the merged log, the report and its pages too
        self.print_summary(summary, run_dir)
        return min(failed, 250), run_dir

    def execution_report(self, run_dir):
        """The execution report of the merged output.xml in run_dir/report (none for a dry run). A report that
        cannot be made is a warning on the console: the run's result stays as it is."""
        output = run_dir / "output.xml"
        if self.dryrun or not output.is_file():
            return
        self.out.flush()
        subprocess.run([sys.executable, str(EXECUTION_REPORT), str(output), *self.data_keyword_args()],
                       stdout=subprocess.DEVNULL, env=dict(os.environ, PYTHONUTF8="1"))

    def data_keyword_args(self):
        """--read / --write for the execution report: the keywords through which the scenario's frameworks read and
        write their data (each framework's own, over its family's: framework_maps/*.json)."""
        return data_keyword_args([step.framework for step in self.scenario.steps], self.frameworks)

    def stopped(self):
        return bool(self.stop_file and self.stop_file.is_file())

    def halted(self):
        """Stopped: now, or before the clean-up steps that run after a stop."""
        return self.was_stopped or self.stopped()

    def run_over(self):
        """The run has taken its time (RUN_TIMEOUT_MINUTES, GAP-63): no further step starts but the clean-up."""
        return bool(self.run_deadline and time.monotonic() >= self.run_deadline)

    def _run_over_words(self):
        return f"the run reached its time limit ({round(self.run_seconds / 60, 2):g} min)"

    def run_row(self, row, folder, earlier=None):
        """earlier: {step id: what it gave in the last run that passed it}, for the steps not run."""
        context = new_context(self.scenario, row, self.frameworks, self.environment)
        context.run_number = new_run_number()           # never one another run took (BUG-80)
        self.say(f"Run number {context.run_number} ({{{{run.number}}}})")
        for note in getattr(self, "start_note", []):
            self.say(note)
        steps, decisions = [], []
        state = {"failed": False, "left_out": {}, "rounds": {}, "next": 0}
        try:
            self._walk_row(context, folder, earlier, state, steps, decisions)
        except StartRefused:
            raise
        except Exception as error:              # a condition that cannot be checked (a bad pattern...): the row
            problem = f"the run could not go on at step {state['next'] + 1}: {error}"   # fails; the steps left are
            decisions.append({"problem": problem})                                      # not run, its clean-up
            state.update(failed=True, broken=problem)                                   # steps are (BUG-78)
            self.say(f"\nERROR    {problem}")
            if steps and "status" not in steps[-1]:         # the step it broke in
                steps[-1].update(status="FAIL", reason=problem)
                state["next"] += 1
            for i in range(state["next"], len(self.scenario.steps)):
                self._row_step(i, 1, context, folder, earlier, state, steps)
        out = {"steps": steps, "run_number": context.run_number}
        if decisions:
            out["flow"] = decisions
        problem = next((d["problem"] for d in decisions if d.get("problem")), None)
        if problem:                             # a loop that did not end in its rounds, a condition that could
            out["error"] = problem              # not be checked: the row failed
        return out

    def _walk_row(self, context, folder, earlier, state, steps, decisions):
        """The steps of a data row in their flow: branches decided, loops gone round. state["next"]: the first step
        not recorded yet."""
        flow = self.scenario.flow
        loops = {i: b for b in flow if b["kind"] != "if" for i in b["steps"]}
        branches = {b["first"]: b for b in flow if b["kind"] == "if"}
        index = 0
        while index < len(self.scenario.steps):
            state["next"] = index
            loop = loops.get(index)
            if loop and index == loop["first"] and not state["rounds"].get(loop["no"]) and self._goes_on(index, state):
                go, said = self._loop_again(loop, context, 0)
                decisions.append({"flow": loop["no"], "kind": loop["kind"], "round": 1, "runs": go, "condition": said})
                if not go:
                    for i in loop["steps"]:
                        step = self.scenario.steps[i]
                        steps.append({"id": step.id, "framework": step.framework, "kind": step.kind,
                                      "title": step.title, "status": "SKIPPED",
                                      "reason": f"the loop does not run: {said}"})
                        self.say(f"\n--- {i + 1:02d} {step.id} [{step.framework}]: skipped (the loop does not run: "
                                 f"{said})")
                    index = loop["last"] + 1
                    continue
            branch = branches.get(index)
            # a run that starts after the branch's first step (a rerun inside it, BUG-76): the branch is decided
            # all the same, from the values the last run gave (refused when it gave none of them)
            started_inside = branch and branch["first"] < self.start <= branch["last"] and index < self.start
            if branch and (self._goes_on(index, state) or started_inside):
                from e2e import conditions
                if started_inside:
                    missing = unresolved(branch["condition"], context)
                    if missing:
                        raise StartRefused(inside_branch(self.scenario, self.start, branch, missing))
                holds, said = conditions.check(branch["condition"], context)
                if started_inside:
                    said += " (from the values of the last run)"
                taken, other = (branch["then"], branch["otherwise"]) if holds else (branch["otherwise"], branch["then"])
                decisions.append({"flow": branch["no"], "kind": "if", "holds": holds, "condition": said,
                                  "runs": [self.scenario.steps[i].id for i in taken]})
                self.say(f"\n=== if {conditions.words(branch['condition'])}: {said}; runs "
                         f"{', '.join(self.scenario.steps[i].id for i in taken) or 'no step'}")
                for i in taken:
                    state["left_out"].pop(i, None)
                for i in other:
                    state["left_out"][i] = f"the branch not taken ({said})"
            round_no = state["rounds"].get(loop["no"], 0) + 1 if loop else 1
            self._row_step(index, round_no, context, folder, earlier, state, steps)
            state["next"] = index + 1
            if loop and index == loop["last"]:
                state["rounds"][loop["no"]] = round_no
                again = False
                if self._goes_on(index, state):
                    again, said = self._loop_again(loop, context, round_no)
                    if again and round_no >= loop["rounds"]:
                        again = False
                        if loop["kind"] == "while":
                            state["failed"] = True
                            decisions.append({"flow": loop["no"], "kind": "while", "round": round_no, "runs": False,
                                              "condition": said, "problem": f"the loop of flow {loop['no']} did not end: its "
                                                         f"condition still held after {round_no} rounds"})
                            self.say(f"\nERROR    the loop of flow {loop['no']} still goes on after {round_no} rounds "
                                     f"(its most): {said}")
                    elif loop["kind"] == "while":
                        decisions.append({"flow": loop["no"], "kind": "while", "round": round_no + 1, "runs": again,
                                          "condition": said})
                if again:
                    index = loop["first"]
                    continue
                state["rounds"][loop["no"]] = 0
            index += 1

    def _goes_on(self, index, state):
        """Whether the run goes on at the step at index (not stopped, not ended, no failure that stops it)."""
        return not self.halted() and not self.run_over() and self.start <= index <= self.end and \
            not ((state["failed"] and self.scenario.stop_on_failure) or state.get("setup_failed")
                 or state.get("broken"))

    def _loop_again(self, loop, context, done):
        """(another round, in words) of a loop that has done `done` rounds."""
        if loop["kind"] == "times":
            return done < loop["rounds"], f"round {done + 1} of {loop['rounds']}"
        from e2e import conditions
        holds, said = conditions.check(loop["condition"], context)
        return holds, said

    def _row_step(self, index, round_no, context, folder, earlier, state, steps):
        """The step at index in one data row (round_no: the round of its loop): run, or skipped / not run with why."""
        step, number = self.scenario.steps[index], index + 1
        step_dir = folder / (f"{number:02d} {step.id}" + (f" round {round_no}" if round_no > 1 else ""))
        entry = {"id": step.id, "framework": step.framework, "kind": step.kind, "title": step.title,
                 "folder": str(step_dir)}
        if round_no > 1 or index in {i for b in self.scenario.flow if b["kind"] != "if" for i in b["steps"]}:
            entry["round"] = round_no
        steps.append(entry)
        if step.stage == "cleanup" and not step.disabled:       # always run, after whatever ran (GAP-27)
            if not state.get("ran"):
                entry.update(status="NOT RUN", reason="no step ran: nothing to clean up")
                self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: not run (no step ran: nothing to clean up)")
                return
            if self.stopped():                      # the clean-up runs after a stop: the stop is kept as said
                self.was_stopped = True
                self.stop_file.unlink(missing_ok=True)
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}] {step.title} (clean-up)")
            self.execute(step, context, step_dir, entry)
            return
        if number - 1 > self.end:
            entry.update(status="SKIPPED", reason=f"the run ends at step {self.end + 1}")
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: skipped (the run ends at step {self.end + 1})")
            return
        if self.halted():
            entry.update(status="NOT RUN", reason="the run was stopped")
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: not run (the run was stopped)")
            return
        if step.disabled or number - 1 < self.start:
            why = "commented out" if step.disabled else f"the run starts from step {self.start + 1}"
            last = (earlier or {}).get(step.id)
            entry.update(status="SKIPPED", reason=why)
            if last:
                entry["produced"] = last["produced"]
                entry["values_from"] = last["run"]
                if last.get("at"):          # GAP-67: when the run it came from finished (never a guessed time)
                    entry["values_at"] = last["at"]
                context.record(step.id, last["produced"], last["data"])
                why += f"; what it gives: from run {last['run']}{', made ' + last['at'] if last.get('at') else ''}"
            else:
                why += "; no earlier run passed it: later steps get none of its values"
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: skipped ({why})")
            return
        if (state["failed"] and self.scenario.stop_on_failure) or state.get("setup_failed") or state.get("broken"):
            why = state.get("broken") or ("a set-up step failed" if state.get("setup_failed")
                                          else "an earlier step failed")
            entry.update(status="NOT RUN", reason=why)
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: not run ({why})")
            return
        if index in state["left_out"]:
            entry.update(status="SKIPPED", reason=state["left_out"][index])
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: skipped ({state['left_out'][index]})")
            return
        if self.run_over():                         # GAP-63: only the clean-up steps start after it
            self.timed_out = self.timed_out or self._run_over_words()
            entry.update(status="NOT RUN", reason=self._run_over_words())
            self.say(f"\n--- {number:02d} {step.id} [{step.framework}]: not run ({entry['reason']})")
            return
        self.say(f"\n--- {number:02d} {step.id} [{step.framework}] {step.title}"
                 + (f" (round {round_no})" if round_no > 1 else ""))
        state["ran"] = True
        passed = self.execute(step, context, step_dir, entry)
        state["failed"] = not passed or state["failed"]
        if not passed and step.stage == "setup":
            state["setup_failed"] = True

    def execute(self, step, context, step_dir, entry):
        """Runs one step (entry: its record in run.json); True when it passed. A step with "retry" is tried again
        after a failed run (its earlier tries are kept beside it, "<folder> try <n>"); one with "until" runs again,
        every few seconds, until its condition holds or its time is up (a wait for an event of a back-end: only its
        last run is kept). GAP-27."""
        from e2e import conditions
        if self.manual and step.id in self.manual["steps"]:       # done by hand: the run waits for Continue
            from e2e import manual_steps
            passed = manual_steps.run(self, step, context, step_dir, entry)
            self.say(f"    {entry['status']}  ({entry['seconds']} s)  {step_dir}")
            return passed
        started = time.monotonic()
        # A clean-up step still runs after the run's time limit (GAP-63): its retries and its wait go on too (NEW-06).
        over = (lambda: False) if step.stage == "cleanup" else self.run_over
        tries, polls = 1 + ((step.retry or {}).get("times") or 0), 0
        light = bool(step.until and step.until.get("check"))    # GAP-67: a poll is a light API check, not the step
        while True:
            passed = (self._light_check(step, context, step_dir, entry) if light and polls else
                      self._once(step, context, step_dir, entry))
            if entry.get("status") == "SKIPPED":        # it ran no test (BUG-79): not polled, not tried again
                break
            if passed and step.until:
                try:
                    holds, said = conditions.check(step.until["condition"], context, step.id)
                except conditions.ConditionError as error:      # a bad pattern from data: the step fails (BUG-78)
                    entry.update(status="FAIL", reason=f"its condition could not be checked: {error}")
                    self.say(f"    FAILED   {entry['reason']}")
                    entry.pop("rc_known", None)
                    break
                entry["until"] = said
                waited = time.monotonic() - started
                if holds:
                    self.say(f"    UNTIL    {said}, after {polls + 1} run(s) in {round(waited)} s")
                elif waited + step.until["every"] > step.until["within"] or self.stopped() or over():
                    entry.update(status="FAIL", reason=f"waited {round(waited)} s for "
                                                       f"{conditions.words(step.until['condition'])}: it did not "
                                                       f"hold ({said})")
                    self.say(f"    FAILED   {entry['reason']}")
                    passed = False
                else:
                    polls += 1
                    entry["polls"] = polls
                    self.say(f"    WAITING  {said}: runs again in {step.until['every']} s")
                    self.pause(step.until["every"], over)
                    if over():             # the run's time ended the wait (GAP-63)
                        self.timed_out = self.timed_out or self._run_over_words()
                        entry.update(status="FAIL", reason=f"{self._run_over_words()} while it waited for "
                                                           f"{conditions.words(step.until['condition'])} ({said})")
                        self.say(f"    FAILED   {entry['reason']}")
                        break
                    if not light:
                        shutil.rmtree(step_dir, ignore_errors=True)
                    continue
            if passed or not entry.get("rc_known") or tries <= 1 or self.stopped() or over():
                break
            tries -= 1
            entry["tries"] = entry.get("tries", 1) + 1
            self.say(f"    RETRY    {entry.get('reason') or 'it failed'}: tried again"
                     + (f" in {step.retry['pause']} s" if step.retry["pause"] else ""))
            kept = step_dir.with_name(f"{step_dir.name} try {entry['tries'] - 1}")
            shutil.rmtree(kept, ignore_errors=True)
            if step_dir.exists():
                step_dir.rename(kept)
            self.pause(step.retry["pause"], over)
        entry.pop("rc_known", None)
        entry["seconds"] = round(time.monotonic() - started, 1)
        self.say(f"    {entry['status']}  ({entry['seconds']} s)  {step_dir}")
        return entry["status"] in ("PASS", "SKIPPED")

    def pause(self, seconds, over=None):
        """Waits, ended early when the run is stopped or has taken its time (over: what says so; a clean-up step's
        wait ignores the run's time)."""
        over = over or self.run_over
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.stopped() and not over():
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))

    def _light_check(self, step, context, step_dir, entry):
        """A poll of a wait-until with a "check" (GAP-67): one API call, not the whole step run again; what it keeps
        updates the step's values the condition reads. True: the step still stands (a check that failed leaves the
        values as they were: the condition then does not hold, and the wait ends at its time)."""
        from types import SimpleNamespace

        from e2e import api_steps
        check = step.until["check"]
        poll = SimpleNamespace(step=SimpleNamespace(id=step.id, title=f"{step.title} (check)", api=check,
                                                     environment=step.environment),
                               context=context)
        produced, _, rc, _ = api_steps.run_step(self, poll, step_dir / f"check {entry.get('polls', 0)}")
        if rc == 0:
            context.produced[step.id] = {**context.produced.get(step.id, {}), **produced}
            entry["produced"] = {**entry.get("produced", {}),
                                 **{c: masked(c, v) for c, v in produced.items()}}
        else:
            self.say("    WARNING  the light check of the wait did not pass: the values stay as they were")
        entry["light_checks"] = entry.get("polls", 0)
        return True

    def _once(self, step, context, step_dir, entry):
        """One run of a step: planned with the values there now, run, its record and values kept; True: passed.
        rc_known in entry: it ran to a result (a failure of its tests, not of its plan), so it may be tried again."""
        for key in ("reason", "error", "screenshot", "trace", "rc_known"):
            entry.pop(key, None)
        started = time.monotonic()
        try:
            plan = self.planner.plan(step, context)
        except Exception as error:          # an unreadable suite or data file: this step fails, the run goes on
            self._step_broke(entry, step, context, error)       # and is recorded (BUG-39)
            return False
        entry["warnings"] = plan.warnings
        for warning in plan.warnings:
            self.say(f"    WARNING  {warning}")
        if not plan.ok:
            for error in plan.errors:
                self.say(f"    ERROR    {error}")
            entry.update(status="FAIL", reason="; ".join(plan.errors))
            context.record(step.id, {}, {})
            return False
        # its time (GAP-63): the step's own limit, and what is left of the run's (not for a clean-up step)
        limits = [time.monotonic() + self.step_seconds] if self.step_seconds else []
        if self.run_deadline and step.stage != "cleanup":
            limits.append(self.run_deadline)
        self._step_deadline, self._step_timed_out = (min(limits) if limits else None), None
        try:
            produced, sheet_after, rc, output = self.run_step(plan, step_dir)
        except Exception as error:          # a locked data file, a step folder that cannot be written (BUG-39)
            self._step_broke(entry, step, context, error)
            return False
        finally:
            self._step_deadline = None
            mask_step_files(step_dir, plan.framework.delimiter)  # the copies kept in Results hide secrets
            self.hide_secrets(step_dir, plan)                   # RES-A: and so do its logs and outputs
        if rc == STOPPED or self._step_timed_out:
            output = None                               # ended while writing it: not in the log
        entry["data"] = {c: masked(c, plan.sheet.get(c)) for c in plan.columns}
        entry["sources"] = {c: plan.sources.get(c) for c in plan.columns}
        entry["variables"] = {k: masked(k, v) for k, v in plan.variables.items()}
        entry["produced"] = {c: masked(c, v) for c, v in produced.items()}
        entry["rc"] = rc
        entry["output"] = str(output) if output else None
        entry["seconds"] = round(time.monotonic() - started, 1)
        entry["status"] = "PASS" if rc == 0 and output else "FAIL"
        answered = getattr(plan.framework.adapter, "answer", None)     # a step a person answers (a checkpoint):
        answer = answered(output) if answered and output else None     # who answered, and how, in the result
        if answer:
            entry["answer"] = answer
        if rc == STOPPED:
            entry.update(status="STOPPED", reason="the run was stopped during this step")
        elif self._step_timed_out:                      # ended, with what it started: it fails, not tried again
            entry.update(status="FAIL", reason=self._step_timed_out, timed_out=True)
            self.timed_out = self.timed_out or f"step {step.id}: {self._step_timed_out}"
            self.say(f"    FAILED   {self._step_timed_out}")
        elif entry["status"] == "PASS" and not self.dryrun and self._ran_nothing(plan, output, step_dir):
            # every test of the step was skipped (BUG-79): skipped, or failed when it is to give values
            gives = [c for c in plan.outputs if c not in produced]
            if gives:
                entry.update(status="FAIL", reason=f"every test of the step was skipped: it gave none of the "
                                                   f"values it gives ({', '.join(gives)})")
                self.say(f"    FAILED   {entry['reason']}")
            else:
                entry.update(status="SKIPPED", reason="every test of the step was skipped: it ran nothing")
        elif entry["status"] != "PASS":
            said = plan.framework.family["result"]          # the step's result in its family's words
            entry["reason"] = (f"{rc} test(s) failed" if 0 < rc <= 250 else said["exit"].format(rc=rc)) \
                if output else said["missing"]
            self._failure(entry, output, step_dir, step_dir.parent, rc, plan.framework)
        if self.dryrun:
            produced = {**{c: str(v) for c, v in expected(plan).items()}, **produced}
        context.record(step.id, produced, sheet_after or plan.sheet)
        for column, value in produced.items():
            self.say(f"    produced {column} = {shown(masked(column, value))[:80]}")
        entry["rc_known"] = rc != STOPPED and not self._step_timed_out
        return entry["status"] == "PASS"

    def hide_secrets(self, folder, plan=None):
        """RES-A: the secret values this run knows (what the step's plan holds under a secret name, the secrets it
        reads, QE_SECRET_* of the environment) are replaced in the text files the run wrote under folder (its log,
        output.xml, evidence), before they are served: the one redaction of agent/src/secret_values.py. A later
        call with no plan hides every value met so far (the run's merged log and report)."""
        known = self.__dict__.setdefault("_secret_run_values", set())
        try:                            # gathering too: a step's plan may lack a part (a wait or checkpoint step)
            if plan is not None:
                for source in (getattr(plan, "sheet", None) or {}, getattr(plan, "variables", None) or {}):
                    known |= {str(v) for c, v in source.items() if secret_columns.is_secret(c) and v not in (None, "")}
                known |= {str(v) for v in (getattr(plan, "secret_variables", None) or {}).values()
                          if v and v != "<secret>"}
                usage, framework = getattr(plan, "usage", None), getattr(plan, "framework", None)
                for name in (getattr(usage, "secrets", None) or ()) if framework is not None else ():
                    value = framework.secret(name)
                    if value:
                        known.add(str(value))
            known |= {v for k, v in os.environ.items() if k.startswith("QE_SECRET_") and v}
            return secret_columns.shared().redact_files(folder, sorted(v for v in known if len(v.strip()) >= 4))
        except Exception as error:      # noqa: BLE001 - hiding never fails the run, but is said
            self.say(f"    WARNING  could not hide secret values in {folder}: {error}")
            return []

    @staticmethod
    def _ran_nothing(plan, output, step_dir):
        """True when its family's adapter says every test of the step was skipped (an adapter without the
        question, an API step: never)."""
        ask = getattr(plan.framework.adapter, "all_skipped", None)
        try:
            return bool(ask and output and ask(output, step_dir))
        except Exception:                   # noqa: BLE001 - a result that cannot be read: the step's rc decides
            return False

    def _failure(self, entry, output, step_dir, folder, rc, fw):
        """What failed in the step, from its result (its family's adapter reads it: an output.xml by e2e/failure.py,
        a Playwright JSON report...): the reason becomes the first failing keyword or step and its message; the
        test, the message and the screenshot (relative to the run's folder) are kept apart for the runs list, the
        dashboard and the notifications. The console says it too."""
        from e2e.failure import reason_of
        found = fw.adapter.first_failure(output, step_dir) if output else None
        if not found:
            return
        entry["reason"] = reason_of(found, rc if 0 < rc <= 250 else None) or entry["reason"]
        entry["error"] = {k: found[k] for k in ("test", "keyword", "message")}
        if found.get("screenshot"):
            image = Path(step_dir) / found["screenshot"]
            try:
                entry["screenshot"] = image.resolve().relative_to(Path(self.run_dir or folder).resolve()).as_posix()
            except ValueError:
                entry["screenshot"] = None
            self.say(f"    SCREENSHOT  {image}")
        if found.get("trace"):                  # a Playwright step's trace of the failed test (GAP-66)
            trace = Path(step_dir) / found["trace"]
            try:
                entry["trace"] = trace.resolve().relative_to(Path(self.run_dir or folder).resolve()).as_posix()
            except ValueError:
                entry["trace"] = None
            self.say(f"    TRACE    {trace}")
        self.say(f"    FAILED   {entry['reason']}")

    def _step_broke(self, entry, step, context, error):
        """A step that could not run at all: FAIL with the reason, nothing produced, the console told."""
        reason = f"the step could not run: {type(error).__name__}: {error}"
        self.say(f"    ERROR    {reason}")
        entry.update(status="FAIL", reason=reason)
        context.record(step.id, {}, {})

    def run_step(self, plan, step_dir):
        """Runs the step by its framework's family (its adapter: e2e/robot_steps.py, e2e/playwright.py...); returns
        (produced, data row after, rc, the step's result file or None)."""
        return plan.framework.adapter.run_step(self, plan, step_dir)

    def _robot(self, command, cwd, env):
        """Runs robot (or a step of another family); ends it (and the browser, what it started) when the run is
        stopped: STOPPED; or when the step has taken its time (GAP-63): TIMED_OUT, the reason in _step_timed_out."""
        process = subprocess.Popen(command, cwd=cwd, env=env, **new_group())
        deadline = getattr(self, "_step_deadline", None)
        while True:
            try:
                return process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                if self.stopped():
                    kill_tree(process)
                    process.wait()
                    return STOPPED
                if deadline and time.monotonic() >= deadline:
                    kill_tree(process)
                    process.wait()
                    self._step_timed_out = (
                        f"{self._run_over_words()}: the step was ended" if self.run_over()
                        else f"it ran over its time limit ({round(self.step_seconds / 60, 2):g} min) and was ended")
                    return TIMED_OUT

    def merge(self, folder, outputs, name, log):
        """Rebot: the step outputs as one output.xml (and log / report) in folder."""
        if outputs and not robot_installed():
            if not getattr(self, "_told_no_log", False):
                self._told_no_log = True
                self.say("\nNo combined log and report: Robot Framework is not installed here (each step's result is "
                         "in its folder and in run.json)")
            return None
        outputs = [o for o in outputs if Path(o).suffix.lower() == ".xml"]     # a step's own JSON report: no log
        if not outputs:
            return None
        command = [sys.executable, "-m", "robot.rebot", "--name", name, "--outputdir", str(folder),
                   "--output", "output.xml"]
        command += ["--log", "log.html", "--report", "report.html"] if log else ["--log", "NONE", "--report", "NONE"]
        target = folder / "output.xml"
        subprocess.run(command + [str(o) for o in outputs], env=dict(os.environ, PYTHONUTF8="1"),
                       stdout=subprocess.DEVNULL)
        return target if target.is_file() else None

    def print_summary(self, summary, run_dir):
        self.say("\n" + "=" * 78)
        self.say(f"{summary['scenario']}")
        for row in summary["rows"]:
            prefix = f"row {row['row']}  " if len(summary["rows"]) > 1 else ""
            for number, step in enumerate(row["steps"], 1):
                reason = f"  ({step['reason']})" if step.get("reason") else ""
                self.say(f"  {prefix}{number:02d} {step['id']:<20} {step['framework']:<12} {step['status']:<8}{reason}")
        self.say("=" * 78)
        execution = execution_report_page(run_dir)
        for label, path in (("Log", run_dir / "log.html"), ("Report", run_dir / "report.html"),
                            ("Execution report", execution), ("Summary", run_dir / "run.json")):
            if path and path.is_file():
                self.say(f"{label + ':':<17} {path}")


# ============================================================
# Stopping, starting from a step, ending at one, the values of the steps not run
# ============================================================

def mask_step_files(step_dir, delimiter=","):
    """After a step ran: its copies in the run's results folder hide secret values (e2e/secret_columns.py) - the
    data sheet under Data/, the values it produced (outputs.jsonl, values.jsonl) and its variables.json. The step
    has read them already; the run summary keeps its own masked copy (run.json)."""
    step_dir = Path(step_dir)
    variables = step_dir / "variables.json"
    if variables.is_file():
        try:
            data = json.loads(variables.read_text(encoding="utf-8"))
            if isinstance(data, dict) and any(secret_columns.is_secret(k) for k in data):
                variables.write_text(json.dumps({k: masked(k, v) for k, v in data.items()}, indent=2,
                                                ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass
    for name in ("outputs.jsonl", "values.jsonl"):
        values = step_dir / name
        if not values.is_file():
            continue
        lines, changed = [], False
        for line in values.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                lines.append(line)
                continue
            if isinstance(item, dict) and "value" in item and any(
                    secret_columns.is_secret(item.get(k)) for k in ("column", "name", "keyword", "step") if item.get(k)):
                item["value"], changed = secret_columns.MASK, True
            lines.append(json.dumps(item, ensure_ascii=False, default=str))
        if changed:
            values.write_text("\n".join(lines) + "\n", encoding="utf-8")
    data_dir = step_dir / "Data"
    for sheet in sorted(data_dir.glob("*")) if data_dir.is_dir() else []:
        if sheet.suffix.lower() not in (".xlsx", ".json", ".csv"):
            continue
        try:
            rows = datasheet.read_rows(sheet, delimiter)
        except Exception:                                   # noqa: BLE001 - a sheet the step left unreadable
            continue
        columns = list(dict.fromkeys(c for row in rows for c in row))
        if any(secret_columns.is_secret(c) for c in columns):
            datasheet.write_sheet(sheet, [secret_columns.masked_row(row) for row in rows], columns)


def first_failed_step(summary):
    """The first step of a run summary (run.json) that failed: {row, no, step, title, framework, reason, screenshot}
    (screenshot: relative to the run's folder, or None); None when none failed. A run that stopped on an error of its
    own: that error."""
    for row in summary.get("rows", []):
        for number, step in enumerate(row.get("steps", []), 1):
            if step.get("status") == "FAIL":
                return {"row": row.get("row", 1), "no": number, "step": step.get("id", ""),
                        "title": step.get("title", ""), "framework": step.get("framework", ""),
                        "reason": step.get("reason", ""), "screenshot": step.get("screenshot")}
    for row in summary.get("rows", []):
        if row.get("error"):                    # a loop that did not end in its rounds (GAP-27)
            return {"row": row.get("row", 1), "no": None, "step": "", "title": "", "framework": "",
                    "reason": row["error"], "screenshot": None}
    if summary.get("error"):
        return {"row": None, "no": None, "step": "", "title": "", "framework": "", "reason": summary["error"],
                "screenshot": None}
    return None


# ============================================================
# A run's progress, for the page while it runs
# ============================================================

def run_progress(scenario_file, frameworks, results, steps=True, hidden=None):
    """What the page shows of a run in progress: the scenario's steps (steps=True; id, framework, title), where
    Robot is now (progress.json of the step running last: test n of N, line n of N, the keyword) and the usual
    seconds of each step (the median of the scenario's last runs that passed it; hidden: groups.visible)."""
    results = Path(results)
    out = {"progress": None}
    files = [*results.glob("*/progress.json"), *results.glob("Row */*/progress.json")] if results.is_dir() else []
    if files:
        latest = max(files, key=lambda f: f.stat().st_mtime)
        try:
            out["progress"] = {**json.loads(latest.read_text(encoding="utf-8")), "folder": latest.parent.name}
        except (OSError, ValueError):
            pass                                            # being written: the next poll reads it
    if steps:
        from e2e.config import load_scenario
        try:
            scenario = load_scenario(Path(scenario_file), frameworks)
            out["steps"] = [{"id": s.id, "framework": s.framework, "title": s.title, "disabled": s.disabled}
                            for s in scenario.steps]
            out["usual"] = usual_seconds(scenario.name, results.parent, hidden=hidden)
        except Exception as error:  # noqa: BLE001 - the run goes on; the page shows its console only
            out["steps"], out["usual"], out["steps_error"] = [], {}, str(error)
    return out


def data_keyword_args(names, frameworks):
    """--read / --write for the execution report: the keywords through which the frameworks named read and write
    their data (each framework's own, over its family's: framework_maps/*.json), each pair once."""
    pairs = {}
    for name in dict.fromkeys(names):
        keywords = frameworks[name].keywords if name in frameworks else {}
        for option in ("read", "write"):
            if keywords.get(option):
                pairs[(f"--{option}", keywords[option])] = True
    return [part for pair in pairs for part in pair]


def _suites_in(suite):
    yield suite
    for child in suite.suites:
        yield from _suites_in(child)


def report_again(run_dir, frameworks):
    """A finished run's execution report made again from what the run kept (NEW-269): nothing runs, and only the
    report's pages (run_dir/report) are written - the run's own results (output.xml, log, report, each step's
    folder, run.json) stay as they are. The run's merged output.xml is read in a temporary folder, each step there
    given what its family's adapter adds from the step's own result (records_into: a Playwright step's recorded
    values), the secret values the run hid hidden again (recorded_secrets: found from what the run kept, QE_SECRET_*
    and the platform's known ones), and the report made of it as the run makes it. Returns the pages written; ValueError when the run
    has not finished or kept no output.xml. frameworks: the project's (load_frameworks)."""
    from robot.api import ExecutionResult
    run_dir = Path(run_dir).resolve()
    summary_file, output = run_dir / "run.json", run_dir / "output.xml"
    if not summary_file.is_file():
        raise ValueError("the run has not finished: its report is made when it ends")
    if not output.is_file():
        raise ValueError("the run kept no output.xml to make its report from")
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    rows = summary.get("rows") or []
    result = ExecutionResult(str(output))
    secrets, names = set(), []
    for row in rows:
        top = result.suite if len(rows) == 1 else             next((s for s in result.suite.suites if s.name == f"Row {row.get('row', 1)}"), None)
        suites = {suite.name: suite for suite in _suites_in(top)} if top is not None else {}
        for step in row.get("steps") or []:
            name, folder = step.get("framework"), Path(str(step.get("folder") or "")).name
            names.append(name)
            step_dir = ((run_dir / f"Row {row.get('row', 1)}") if len(rows) > 1 else run_dir) / folder
            adapter = frameworks[name].adapter if folder and name in frameworks else None
            if adapter is None or not step_dir.resolve().is_relative_to(run_dir) or not step_dir.is_dir():
                continue
            keywords = frameworks[name].keywords
            suite = suites.get(f"{folder} ({name})")
            if suite is not None and hasattr(adapter, "records_into"):
                adapter.records_into(suite, step_dir, keywords.get("read") or "", keywords.get("write") or "")
            if hasattr(adapter, "recorded_secrets"):
                secrets |= adapter.recorded_secrets(step_dir, {**(step.get("data") or {}), **(step.get("produced") or {})})
    secrets |= {v for k, v in os.environ.items() if k.startswith("QE_SECRET_") and v}
    written = []
    with tempfile.TemporaryDirectory(prefix="e2e-report-again-") as temp:
        temp = Path(temp)
        result.save(str(temp / "output.xml"))
        secret_columns.shared().redact_files(temp, sorted(v for v in secrets if len(v.strip()) >= 4))
        subprocess.run([sys.executable, str(EXECUTION_REPORT), str(temp / "output.xml"), "--out", str(temp / "report"),
                        "--base", str(run_dir), *data_keyword_args(names, frameworks)],
                       stdout=subprocess.DEVNULL, env=dict(os.environ, PYTHONUTF8="1"))
        secret_columns.shared().redact_files(temp / "report", sorted(v for v in secrets if len(v.strip()) >= 4))
        pages = sorted(p for p in (temp / "report").glob("*") if p.is_file()) if (temp / "report").is_dir() else []
        if pages:
            (run_dir / "report").mkdir(exist_ok=True)
        for page in pages:
            shutil.copyfile(page, run_dir / "report" / page.name)
            written.append(run_dir / "report" / page.name)
    return written


def execution_report_page(run_dir):
    """The page to open of a run's execution report: its index, or the only page; None when there is none."""
    folder = Path(run_dir) / "report"
    if (folder / "index.html").is_file():
        return folder / "index.html"
    pages = sorted(folder.glob("*.html")) if folder.is_dir() else []
    return pages[0] if len(pages) == 1 else None

