"""
Scheduling (GAP-19): schedules per project kept by its administrators, every N minutes / hours as well as at a
time of day, a missed-run policy (run once on start-up, or skip), and an "after deploy" webhook a deployment
pipeline calls with the project's token. Existing daily schedules keep working (test_core).

Run (agent/intelligence/tests):
    python -m unittest test_schedules -v
"""

import json
import time
import unittest
import urllib.error
import urllib.request

import helpers
from qeip.store import ALL_PROJECTS
from qeip.config import Settings
from qeip.scheduler import Scheduler
from test_identity import Server

at = lambda text: time.strptime(text, "%Y-%m-%d %H:%M")


class _Store:
    def __init__(self):
        self.audits = []

    def audit(self, action, target, before=None, after=None, actor="local"):
        self.audits.append((action, target, after))

    def event(self, *a, **k):
        pass


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.settings = Settings(self.paths)
        self.fired, self.store = [], _Store()
        self.s = Scheduler(self.settings, lambda kind, params: self.fired.append((kind, params)) or ["j1"], self.store)

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_a_scenarios_schedule_names_its_scenarios(self):
        """GAP-27: a schedule runs scenarios across frameworks, the independent ones side by side."""
        self.settings.save_schedules([{"name": "nightly flows", "kind": "scenarios", "time": "02:00", "enabled": True,
                                       "scenarios": ["Order to cash", "Returns"], "parallel": 2}])
        self.assertEqual(self.s.tick(at("2026-10-05 02:00")), ["nightly flows"])
        self.assertEqual(self.fired[-1], ("scenarios", {"scenarios": ["Order to cash", "Returns"], "parallel": 2}))
        with self.assertRaises(ValueError):
            self.settings.save_schedules([{"name": "x", "kind": "scenarios", "time": "02:00", "parallel": 9}])

    def test_a_database_newer_than_this_server_skips_the_run_with_a_message_and_the_loop_goes_on(self):
        """NEW-25: create_job raises SchemaNewer when another VALIQE upgraded the database; the tick must not crash."""
        from qeip.store import SchemaNewer
        events = []
        self.store.event = lambda kind, message, **k: events.append((kind, message))

        def submit(kind, params):
            raise SchemaNewer("the database was upgraded to schema version 9 by a newer VALIQE")
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True},
                                      {"name": "second", "kind": "run", "time": "02:00", "enabled": True}])
        self.assertEqual(self.s.tick(at("2026-10-05 02:00")), [])
        self.assertEqual([e[0] for e in events], ["schedule_failed", "schedule_failed"])
        self.assertIn("newer VALIQE", events[0][1])
        # NEW-29: the skipped runs are due again on the next tick, and run once the error clears (no double firing)
        self.s.submit = lambda kind, params: self.fired.append((kind, params)) or ["j1"]
        self.assertEqual(self.s.tick(at("2026-10-05 02:01")), ["nightly", "second"])
        self.assertEqual(len(self.fired), 2)
        self.assertEqual(self.s.tick(at("2026-10-05 02:02")), [])

    def test_an_approval_wait_and_a_deleted_schedule_clear_the_remembered_error(self):
        """NEW-29: a run waiting for approval is not failing, and a deleted schedule leaves nothing remembered."""
        events = []
        self.store.event = lambda kind, message, **k: events.append(message)
        state = ["error"]

        def submit(kind, params):
            if state[0] == "approval":
                exc = ValueError({"approval": "needs approval"})
                exc.approval = "a1"
                raise exc
            raise ValueError("broken")
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        self.s.tick(at("2026-10-05 02:00"))
        self.assertEqual(len(self.s._failing), 1)
        state[0] = "approval"
        self.s.tick(at("2026-10-05 02:01"))
        self.assertEqual(self.s._failing, {})
        self.assertEqual(events, ["nightly: broken"])
        self.s._failing[("", "gone")] = "gone: broken"               # a schedule deleted since it failed
        self.s.tick(at("2026-10-05 02:03"))
        self.assertEqual(self.s._failing, {})

    def test_a_run_waiting_for_approval_is_not_submitted_again_on_the_next_tick(self):
        """NEW-35: the approval starts the kept request itself, so the schedule stays marked as fired (a retry on the
        next tick would run it twice, once more after the approval)."""
        calls = []

        def submit(kind, params):
            calls.append(kind)
            exc = ValueError({"approval": "needs approval"})
            exc.approval = "a1"
            raise exc
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        self.s.tick(at("2026-10-05 02:00"))
        self.s.tick(at("2026-10-05 02:01"))
        self.assertEqual(calls, ["run"])

    def test_a_persisting_submit_error_is_logged_once_until_it_changes_or_clears(self):
        """NEW-29: the retry on each tick stays quiet."""
        events = []
        self.store.event = lambda kind, message, **k: events.append(message)
        error = ["the database is newer"]

        def submit(kind, params):
            if error:
                raise ValueError(error[0])
            return ["j1"]
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        for minute in ("02:00", "02:01", "02:02"):
            self.assertEqual(self.s.tick(at(f"2026-10-05 {minute}")), [])
        self.assertEqual(events, ["nightly: the database is newer"])
        error[0] = "another error"
        self.s.tick(at("2026-10-05 02:03"))
        self.s.tick(at("2026-10-05 02:04"))
        self.assertEqual(events[1:], ["nightly: another error"])
        error.clear()
        self.assertEqual(self.s.tick(at("2026-10-05 02:05")), ["nightly"])
        error.append("another error")                       # failing again after a success is news again
        self.s.settings.mark_fired("nightly", None)
        self.s.tick(at("2026-10-06 02:00"))
        self.assertEqual(events[2:], ["nightly: another error"])

    def test_a_scenario_builder_refusal_is_retried_and_the_other_schedule_of_the_tick_still_starts(self):
        """NEW-317: the Scenario Builder refuses with its own error (not a ValueError): the day is not lost. The mark
        is undone, the event names the schedule, the next schedule of the same tick still starts, and a later check
        the same day starts it once."""
        from qeip.web import ApiError
        events = []
        self.store.event = lambda kind, message, **k: events.append((kind, message))
        busy = [True]

        def submit(kind, params):
            if kind == "scenarios" and busy[0]:
                raise ApiError(409, "another run is going: one run at a time in this folder")
            return self.fired.append((kind, params)) or ["j1"]
        self.s.submit = submit
        self.settings.save_schedules([
            {"name": "nightly flows", "kind": "scenarios", "time": "02:00", "enabled": True, "scenarios": ["A"]},
            {"name": "nightly run", "kind": "run", "time": "02:00", "enabled": True}])
        self.assertEqual(self.s.tick(at("2026-10-05 02:00")), ["nightly run"], "the refusal stops only its schedule")
        self.assertEqual(events, [("schedule_failed", "nightly flows: another run is going: one run at a time in this folder")])
        self.assertIsNone(self.settings.schedules(ALL_PROJECTS)[0].get("last_fired"), "not run: not marked")
        busy[0] = False
        self.assertEqual(self.s.tick(at("2026-10-05 02:01")), ["nightly flows"], "started on a later check the same day")
        self.assertEqual(self.s.tick(at("2026-10-05 02:02")), [], "and only once")
        self.assertEqual([f[0] for f in self.fired], ["run", "scenarios"])

    def test_a_schedule_refused_again_and_again_gives_up_for_its_due_time_with_one_event(self):
        """NEW-317: bounded tries, one per check; then one event and the schedule waits for its next due time."""
        from qeip.scheduler import SUBMIT_TRIES
        from qeip.web import ApiError
        events, calls = [], []
        self.store.event = lambda kind, message, **k: events.append(message)

        def submit(kind, params):
            calls.append(kind)
            raise ApiError(409, "the scenario folder is busy")
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        for minute in range(SUBMIT_TRIES + 5):
            self.s.tick(at(f"2026-10-05 02:{minute:02d}"))
        self.assertEqual(len(calls), SUBMIT_TRIES, "no endless retry")
        self.assertEqual(len(events), 2, "the reason once, then the end of the tries once")
        self.assertEqual(events[0], "nightly: the scenario folder is busy")
        self.assertIn(f"nightly: not started, refused {SUBMIT_TRIES} times", events[1])
        self.assertIn("next time", events[1])
        self.s.tick(at("2026-10-06 02:00"))
        self.assertEqual(len(calls), SUBMIT_TRIES + 1, "the next day is tried again")
        self.assertEqual(events[2:], ["nightly: the scenario folder is busy"], "and its reason is told again")

    def test_the_reason_of_any_refusal_is_in_words_not_a_number(self):
        """NEW-317: an operating-system error (several arguments) is told by its words in both events; an error with
        no message by its type; a refusal with one message keeps its exact text."""
        from qeip.scheduler import SUBMIT_TRIES, refusal_words
        from qeip.web import ApiError
        events = []
        self.store.event = lambda kind, message, **k: events.append(message)

        def submit(kind, params):
            raise PermissionError(13, "Permission denied")
        self.s.submit = submit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        for minute in range(SUBMIT_TRIES):
            self.s.tick(at(f"2026-10-05 02:{minute:02d}"))
        self.assertEqual(events[0], "nightly: Permission denied")
        self.assertTrue(events[1].endswith("at its next time: Permission denied"), events[1])
        self.assertEqual(refusal_words(ConnectionRefusedError(10061, "No connection could be made")),
                         "No connection could be made")
        self.assertEqual(refusal_words(FileNotFoundError(2, "No such file or directory", "plan.json")),
                         "No such file or directory: plan.json")
        self.assertEqual(refusal_words(RuntimeError()), "RuntimeError")
        self.assertEqual(refusal_words(ValueError("")), "ValueError")
        self.assertEqual(refusal_words(RuntimeError("busy", "try later")), "busy: try later")
        self.assertEqual(refusal_words(ValueError("the database is newer")), "the database is newer")
        self.assertEqual(refusal_words(ApiError(409, "the scenario folder is busy")), "the scenario folder is busy")

    def test_an_every_n_schedule_that_gives_up_waits_for_its_next_interval(self):
        """NEW-317: the given-up mark of an interval schedule is its due time: the next try is one interval on."""
        from qeip.scheduler import SUBMIT_TRIES
        calls = []

        def submit(kind, params):
            calls.append(kind)
            raise RuntimeError("the database is not reachable")
        self.s.submit = submit
        self.settings.save_schedules([{"name": "often", "kind": "run", "every": 30, "unit": "minutes", "enabled": True}])
        for minute in range(SUBMIT_TRIES + 3):
            self.s.tick(at(f"2026-10-05 10:{minute:02d}"))
        self.assertEqual(len(calls), SUBMIT_TRIES)
        self.s.tick(at(f"2026-10-05 10:{SUBMIT_TRIES + 20:02d}"))
        self.assertEqual(len(calls), SUBMIT_TRIES, "not before its interval")
        self.s.tick(at(f"2026-10-05 10:{SUBMIT_TRIES - 1 + 30:02d}"))
        self.assertEqual(len(calls), SUBMIT_TRIES + 1)

    def test_a_started_job_is_never_started_again_when_its_audit_row_fails(self):
        """NEW-317: only a refused submit undoes the mark; an error after the job was queued never fires it twice."""
        def audit(*a, **k):
            raise ValueError("the audit table is not writable")
        self.store.audit = audit
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "enabled": True}])
        with self.assertRaises(ValueError):
            self.s.tick(at("2026-10-05 02:00"))
        self.s.tick(at("2026-10-05 02:01"))
        self.assertEqual(len(self.fired), 1)

    def test_every_n_minutes_or_hours(self):
        self.settings.save_schedules([
            {"name": "often", "kind": "run", "every": 15, "unit": "minutes", "enabled": True},
            {"name": "hourly", "kind": "crawl", "every": 2, "unit": "hours", "enabled": True, "days": ["Mon"]}])
        self.assertEqual(self.s.tick(at("2026-10-05 10:00")), ["often", "hourly"])         # a Monday
        self.assertEqual(self.s.tick(at("2026-10-05 10:14")), [])
        self.assertEqual(self.s.tick(at("2026-10-05 10:15")), ["often"])
        self.assertEqual(self.s.tick(at("2026-10-05 12:00")), ["often", "hourly"])
        self.assertEqual(self.s.tick(at("2026-10-06 12:00")), ["often"], "hourly runs on Mondays only")
        with self.assertRaises(ValueError) as caught:
            self.settings.save_schedules([{"name": "x", "kind": "run", "every": 2, "unit": "minutes"}])
        self.assertIn("at least every 5 minutes", json.dumps(caught.exception.args[0]))
        with self.assertRaises(ValueError):
            self.settings.save_schedules([{"name": "x", "kind": "run"}])          # no time, no interval, no deploy

    def test_a_run_missed_while_down_runs_once_or_is_skipped(self):
        self.settings.save_schedules([
            {"name": "catch-up", "kind": "run", "time": "09:00", "enabled": True},
            {"name": "skipped", "kind": "build", "time": "09:00", "enabled": True, "missed": "skip"},
            {"name": "often", "kind": "crawl", "every": 1, "unit": "hours", "enabled": True, "missed": "skip"}])
        self.s.tick(at("2026-10-05 08:00"))                        # running: often runs, the 09:00 ones not yet
        self.fired.clear()
        # down from 08:00, back at 15:00: the 09:00 runs and often's 09:00 came due while down
        out = self.s.start_up(at("2026-10-05 15:00"))
        self.assertEqual(out, {"ran": ["catch-up"], "skipped": ["skipped", "often"]})
        self.assertEqual(self.fired, [("run", {})], "run once, not once per missed hour")
        self.assertEqual(self.s.tick(at("2026-10-05 15:00")), [], "a skipped run does not come back on the next tick")
        self.assertEqual(self.s.tick(at("2026-10-05 16:00")), ["often"], "the interval starts again from start-up")
        self.assertEqual([a[0] for a in self.store.audits if a[1] == "skipped"], ["schedule_skipped"])
        self.assertEqual([a[2].get("by") for a in self.store.audits if a[1] == "catch-up"], ["missed run"])
        # down over a day's 09:00: that run is kept under its own day, so today's 09:00 still comes
        self.s.tick(at("2026-10-05 20:00"))
        out = self.s.start_up(at("2026-10-07 08:00"))
        self.assertEqual(out, {"ran": ["catch-up"], "skipped": ["skipped", "often"]})
        self.assertEqual(self.s.tick(at("2026-10-07 08:30")), [])
        self.assertEqual(sorted(self.s.tick(at("2026-10-07 09:00"))), ["catch-up", "often", "skipped"])

    def test_nothing_counts_as_missed_on_the_first_start_or_a_short_restart(self):
        self.settings.save_schedules([{"name": "n", "kind": "run", "time": "09:00", "enabled": True, "missed": "skip"}])
        self.assertEqual(self.s.start_up(at("2026-10-05 10:00")), {"ran": [], "skipped": []}, "never looked before")
        self.assertEqual(self.s.tick(at("2026-10-05 10:00")), ["n"], "the daily catch-up as before")
        self.assertEqual(self.s.start_up(at("2026-10-05 10:05")), {"ran": [], "skipped": []})

    def test_project_schedules_are_kept_apart_and_names_may_repeat_across_projects(self):
        self.settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "project": "a"}])
        self.settings.save_project_schedules("b", [{"name": "nightly", "kind": "crawl", "time": "03:00",
                                                    "project": "a"}])       # a project's own: always its project
        self.assertEqual([(x["project"], x["kind"]) for x in self.settings.schedules(ALL_PROJECTS)], [("a", "run"), ("b", "crawl")])
        self.assertEqual([x["kind"] for x in self.settings.schedules("b")], ["crawl"])
        with self.assertRaises(ValueError):
            self.settings.save_project_schedules("b", [{"name": "n", "kind": "run", "time": "02:00"}] * 2)
        self.settings.save_project_schedules("b", [])
        self.assertEqual([x["project"] for x in self.settings.schedules(ALL_PROJECTS)], ["a"], "a's stays")

    def test_schedules_and_tasks_with_no_project_are_never_every_projects_new_76(self):
        from qeip.tasks import Tasks
        from qeip.auth import PROJECT
        self.settings.save_schedules([{"name": "n1", "kind": "run", "time": "02:00", "project": "a"},
                                      {"name": "n2", "kind": "run", "time": "03:00"}])
        self.assertEqual([x["name"] for x in self.settings.schedules()], ["n2"], "no project chosen: Default's, not every one")
        self.assertEqual(sorted(x["name"] for x in self.settings.schedules(ALL_PROJECTS)), ["n1", "n2"])
        self.assertEqual([x["name"] for x in self.settings.schedules("a")], ["n1"])
        tasks = Tasks()
        tasks.define("t")
        mark = PROJECT.set("a")
        try:
            tasks.submit("t", lambda *a, **k: None, label="x", owner="ann", project="a")
        finally:
            PROJECT.reset(mark)
        self.assertEqual(tasks.of("ann"), [], "no project chosen: Default's tasks, not project a's")
        self.assertEqual(len(tasks.of("ann", "a")), 1)
        self.assertEqual(len(tasks.of("ann", ALL_PROJECTS)), 1)
        tasks.close()

    def test_an_after_deploy_schedule_starts_only_on_its_projects_webhook(self):
        self.settings.save_schedules([
            {"name": "smoke", "kind": "run", "on_deploy": True, "enabled": True, "project": "a", "env": "qa"},
            {"name": "full", "kind": "run", "on_deploy": True, "enabled": True, "project": "a", "time": "02:00"},
            {"name": "other", "kind": "run", "on_deploy": True, "enabled": True, "project": "b"}])
        self.assertEqual(self.s.tick(at("2026-10-05 01:00")), [], "no clock for a deploy-only schedule")
        self.assertEqual(self.s.deploy("a", now=at("2026-10-05 01:00")), ["smoke", "full"])
        self.assertEqual(self.fired[0], ("run", {"env": "qa"}))
        self.assertEqual(self.s.deploy("a", "smoke", now=at("2026-10-05 01:00")), ["smoke"])
        with self.assertRaises(KeyError):
            self.s.deploy("a", "other")


class DeployHookTests(Server):
    """Over the real server: a project's administrators keep its schedules and its webhook token."""

    def setUp(self):
        super().setUp()
        self.started = []
        self.p.scheduler.submit = lambda kind, params: self.started.append((kind, params)) or ["j9"]
        self.add_user("pam", "project_admin")
        self.pam = self.chosen_password("pam")
        status, body, _ = self.call("/api/projects", "POST", {"name": "Other"}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.other = body["id"]

    def hook(self, pid, token, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if data else {})}
        req = urllib.request.Request(f"{self.base}/api/deploy-hook/{pid}", data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def test_a_project_admin_keeps_their_projects_schedules_and_a_deploy_starts_them(self):
        items = [{"name": "smoke", "kind": "run", "on_deploy": True, "enabled": True},
                 {"name": "often", "kind": "run", "every": 30, "unit": "minutes", "enabled": True}]
        status, body, _ = self.call("/api/projects/default/schedules", "PUT", {"schedules": items}, cookie=self.pam)
        self.assertEqual(status, 200, body)
        self.assertEqual([x["project"] for x in body["schedules"]], ["default", "default"])
        self.assertEqual(self.call(f"/api/projects/{self.other}/schedules", cookie=self.pam)[0], 403,
                         "another project's schedules are not theirs")
        self.assertEqual(self.call(f"/api/projects/{self.other}/schedules", "PUT", {"schedules": items},
                                   cookie=self.pam)[0], 403)
        self.assertEqual(self.call("/api/projects/default/schedules", cookie=self.admin)[0], 200, "platform admins: all")
        self.assertEqual([x["project"] for x in self.p.settings.schedules(ALL_PROJECTS)], ["default", "default"])
        # the webhook: no token yet, then the project's token only
        self.assertEqual(self.hook("default", "made-up")[0], 401, "no project's token: refused (GAP-40: 401)")
        status, body, _ = self.call("/api/projects/default/schedules/deploy-token", "POST", {}, cookie=self.pam)
        self.assertEqual(status, 200, body)
        token = body["new_token"]
        self.assertNotIn(token, self.p.scheduler.hooks.file.read_text(encoding="utf-8"), "only its hash is kept")
        self.assertTrue(self.p.scheduler.hooks.file.name.endswith(".secrets.json"))
        self.assertNotIn(token, json.dumps(self.p.store.rows("audit")))
        self.assertTrue(self.call("/api/projects/default/schedules", cookie=self.pam)[1]["deploy_hook"]["token"])
        self.assertEqual(self.hook(self.other, token)[0], 403, "the token is one project's: valid, not allowed here")
        status, body = self.hook("default", token)
        self.assertEqual((status, body), (200, {"started": ["smoke"], "jobs": {"smoke": ["j9"]}}))
        self.assertEqual(self.started, [("run", {})])
        self.assertEqual(self.hook("default", token, {"schedule": "often"})[0], 404, "not an after-deploy schedule")
        called = self.audit("deploy_hook_called")
        self.assertEqual((called[0]["actor"], called[0]["after"]), ("deploy webhook", {"started": ["smoke"]}))
        self.assertEqual(self.audit("schedule_fired")[0]["after"]["by"], "deploy")
        self.call("/api/projects/default/schedules/deploy-token/remove", "POST", {}, cookie=self.pam)
        self.assertEqual(self.hook("default", token)[0], 401, "a removed token stops working")

    def test_platform_settings_keep_every_projects_schedules(self):
        self.call(f"/api/projects/{self.other}/schedules", "PUT",
                  {"schedules": [{"name": "nightly", "kind": "run", "time": "02:00"}]}, cookie=self.admin)
        status, body, _ = self.call("/api/settings", cookie=self.admin)
        self.assertEqual([(x["project"], x["name"]) for x in body["schedules"]], [(self.other, "nightly")])
        self.assertEqual(self.call("/api/settings", cookie=self.pam)[0], 403)

    def test_a_schedule_is_checked_when_saved_not_when_it_fires(self):
        """SET-C: an unknown project, an application the project does not have, an environment the application
        does not have: refused when saved, naming the value; nothing is saved from a refused list."""
        self.p.apps.create("shop", "http://127.0.0.1:9/")
        self.p.apps.save_environments("shop", [{"name": "staging", "start_url": "http://127.0.0.1:9/"}])
        good = {"name": "n", "kind": "run", "time": "02:00", "app": "shop", "env": "staging"}
        status, body, _ = self.call("/api/projects/default/schedules", "PUT", {"schedules": [good]}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        for field, value, word in (("app", "shpo", "'shpo'"), ("env", "stagng", "'stagng'")):
            bad = {**good, field: value}
            status, body, _ = self.call("/api/projects/default/schedules", "PUT", {"schedules": [bad]},
                                        cookie=self.admin)
            self.assertEqual(status, 400, body)
            self.assertIn(word, json.dumps(body["detail"]), "the message names the bad value")
            self.assertIn(f"0.{field}", body["detail"])
        self.assertEqual(self.p.settings.schedules(ALL_PROJECTS)[0]["env"], "staging", "a refused list saves nothing")
        # platform settings: each row names its project
        status, body, _ = self.call("/api/settings", "PUT", {"schedules": [{**good, "project": "nope"}]},
                                    cookie=self.admin)
        self.assertEqual(status, 400, body)
        self.assertIn("'nope'", body["detail"]["0.project"])
        status, body, _ = self.call("/api/settings", "PUT", {"schedules": [{**good, "project": self.other, "app": "shop"}]},
                                    cookie=self.admin)
        self.assertEqual(status, 400, "an application another project does not have")
        self.assertIn("'shop'", body["detail"]["0.app"])
        status, body, _ = self.call("/api/settings", "PUT", {"schedules": [{**good, "kind": "dance"}]}, cookie=self.admin)
        self.assertEqual(status, 400)
        self.assertIn("0.kind", body["detail"])
        status, body, _ = self.call("/api/settings", "PUT", {"schedules": [good, {**good, "name": "m", "env": "default"}]},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)

    def test_the_live_lists_for_selects_are_for_those_who_manage_a_project(self):
        """SET-C: the settings forms' selects are fed by /api/choices: a project's own applications and their
        environments; a person who manages no project gets nothing."""
        self.p.apps.create("shop", "http://127.0.0.1:9/")
        self.p.apps.save_environments("shop", [{"name": "staging", "start_url": "http://127.0.0.1:9/"}])
        status, body, _ = self.call("/api/choices", cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertIn("shop", body["apps"])
        self.assertEqual(body["environments"]["shop"], ["default", "staging"])
        self.assertIsInstance(body["models"], list)
        self.assertEqual(self.call("/api/choices", cookie=self.pam)[0], 200, "a project administrator: their own project's")
        self.assertEqual(self.call(f"/api/choices?project={self.other}", cookie=self.admin)[1]["apps"], [],
                         "a platform administrator may ask for another project's lists")
        self.assertIn("shop", self.call(f"/api/choices?project={self.other}", cookie=self.pam)[1]["apps"],
                      "anyone else is given their own project's, whatever is asked for")
        self.add_user("zed", "viewer")
        self.assertEqual(self.call("/api/choices", cookie=self.chosen_password("zed"))[0], 403)


if __name__ == "__main__":
    unittest.main()
