"""
Concrete steps from the platform (agent/src/concrete_steps.py): Claude's
proposal of a test case's concrete steps (a job, two Claude calls on the
user's plan), the person's decision on each abstract step, and the new
test case the decisions make. The abstract test case is never changed;
the pipeline's own functions do the work, this module checks requests.

Usage:
    concrete = ConcreteSteps(paths, commands, test_cases, runner, store)
    concrete.start("Logged_in")                     # job id
    concrete.get("Logged_in")                       # {"proposals", "job"}
    concrete.decide("Logged_in", 3, "edit", ['Click on "Sign In"'])
    concrete.save("Logged_in", "Logged_in_concrete")
"""

from qeip.commands import TEST_NAME, load_pipeline_module
from qeip.config import read_json, write_json
from qeip.jobs import python_exe

JOB_KIND = "concrete"
PROPOSALS = "concrete_steps.json"


class ConcreteSteps:
    def __init__(self, paths, commands, test_cases, runner, store):
        self.paths = paths
        self.commands = commands
        self.test_cases = test_cases
        self.runner = runner
        self.store = store

    def _module(self):
        return load_pipeline_module(self.paths.src / "concrete_steps.py")

    def _test(self, test):
        """The test case's entry ({name, file}); KeyError when there is none."""
        found = next((t for t in self.commands.test_cases() if t["name"] == test), None) \
            if isinstance(test, str) and TEST_NAME.fullmatch(test) else None
        if found is None:
            raise KeyError(test)
        return found

    def _file(self, test):
        return self.paths.generated / test / PROPOSALS

    def _jobs(self, test):
        """The request's project's jobs of the test (two projects may each have a test of one name: SEC-48)."""
        from qeip.projects import current
        return [j for j in self.store.list_jobs(kind=JOB_KIND, limit=50, project=current())
                if (j.get("params") or {}).get("test") == test]

    # ---------------- the proposal ----------------

    def start(self, test, actor="local", app=None):
        from qeip.projects import current
        entry = self._test(test)
        running = next((j for j in self.store.active_jobs(kind=JOB_KIND, project=current())    # every one (NEW-214)
                        if (j.get("params") or {}).get("test") == test), None)
        if running:
            raise ValueError({"test": f"job {running['id']} is proposing its steps already"})
        argv = [python_exe(self.paths.repo), str(self.paths.src / "concrete_steps.py"),
                "--test-case", str(entry["file"]), "--scans-dir", str(self.commands.scans_dir()),
                "--out", str(self._file(test))]
        job_id = self.runner.submit(JOB_KIND, argv, cwd=self.paths.repo, title=f"Concrete steps: {test}",
                                    app=app, params={"test": test, **({"app": app} if app else {})})
        self.store.audit("job_started", job_id, after={"kind": JOB_KIND, "test": test}, actor=actor)
        return job_id

    def get(self, test):
        self._test(test)
        job = next(iter(self._jobs(test)), None)
        return {"test": test, "proposals": read_json(self._file(test), None),
                "job": {"id": job["id"], "status": job["status"]} if job else None}

    # ---------------- the person's decisions ----------------

    def _proposals(self, test):
        self._test(test)
        proposals = read_json(self._file(test), None)
        if not proposals:
            raise ValueError({"test": "no proposed steps yet: ask Claude first"})
        return proposals

    def decide(self, test, index, decision, steps=None):
        proposals = self._proposals(test)
        if not isinstance(index, int) and not str(index or "").isdigit():
            raise ValueError({"index": "a step number"})
        if steps is not None and (not isinstance(steps, list) or not all(isinstance(s, str) for s in steps)):
            raise ValueError({"steps": "a list of sentences"})
        try:
            record = self._module().decide(proposals, int(index), decision, steps)
        except ValueError as exc:
            raise ValueError({"decision": str(exc)})
        write_json(self._file(test), proposals)
        return record

    def save(self, test, name):
        """The decisions as a new test case named `name` (TestCases.create checks the name)."""
        proposals = self._proposals(test)
        try:
            case = self._module().concrete_case(proposals)
        except ValueError as exc:
            raise ValueError({"steps": str(exc)})
        created = self.test_cases.create(name, case)
        proposals["saved_as"] = name
        write_json(self._file(test), proposals)
        return created
