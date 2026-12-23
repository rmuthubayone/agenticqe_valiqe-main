"""Usage and quotas per project (GAP-24): the view by day and stage, costs from the price table, limits, refusal, lift."""

import os
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import auth, ingest, permissions
from qeip.api import Platform
from qeip.usage import QUOTA_OFF, QuotaReached, parse_prices

DAY = 86400


class UsageTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.now = time.time()

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def job(self, project, kind="build"):
        token = auth.PROJECT.set(project)
        try:
            return self.p.store.create_job(kind, app="demo", title=kind, command=["x"])
        finally:
            auth.PROJECT.reset(token)

    def calls(self, job, rows):
        self.p.store.add_rows("model_calls", [{"job_id": job, "test": "t", **r} for r in rows])

    def more_claude(self, project, calls):
        """Claude use for a project: only Claude's counts toward a limit (owner, 29 Nov)."""
        self.calls(self.job(project), [{"agent": "supervisor", "model": "claude", "calls": calls, "recorded_at": self.now - 1,
                                        "detail": {"backend": "claude", "prompt_tokens": 10, "output_tokens": 1}}])

    def fill(self):
        a, b = self.job("alpha"), self.job("beta")
        self.calls(a, [
            {"agent": "planner", "model": "qwen", "calls": 4, "seconds": 8, "recorded_at": self.now - 2 * DAY,
             "detail": {"backend": "local", "prompt_tokens": 1000, "output_tokens": 200}},
            {"agent": "supervisor", "model": "claude", "calls": 2, "seconds": 5, "recorded_at": self.now - 1,
             "detail": {"backend": "claude", "prompt_tokens": 1000000, "output_tokens": 100000}},
            {"agent": "locator", "model": "qwen", "calls": 3, "seconds": 2, "recorded_at": self.now - 1}])
        self.calls(b, [{"agent": "planner", "model": "qwen", "calls": 50, "recorded_at": self.now - 1}])

    def test_prices_are_read_from_a_text_a_person_can_edit(self):
        self.assertEqual(parse_prices("sonnet=3/15; opus = 15/75 ; junk; x=1"), {"sonnet": (3.0, 15.0), "opus": (15.0, 75.0)})

    def test_a_project_sees_its_own_use_by_day_stage_and_model(self):
        self.fill()
        u = self.p.usage.usage("alpha", 30, self.now)
        t = u["total"]
        self.assertEqual((t["local"]["calls"], t["claude"]["calls"], t["all"]["calls"]), (7, 2, 9))
        self.assertEqual((t["local"]["prompt_tokens"], t["local"]["output_tokens"]), (1000, 200))
        self.assertEqual(t["local"]["calls_without_tokens"], 3)               # unknown stays unknown
        self.assertEqual(t["claude"]["cost"], 4.5)                             # 1M in x 3 + 0.1M out x 15
        self.assertEqual(t["local"]["cost"], 0.0)
        self.assertEqual(len(u["by_day"]), 2)
        self.assertEqual({(r["stage"], r["backend"]) for r in u["by_stage"]},
                         {("planner", "local"), ("supervisor", "claude"), ("locator", "local")})
        self.assertEqual(self.p.usage.usage("beta", 30, self.now)["total"]["all"]["calls"], 50)
        self.assertEqual(self.p.usage.usage("alpha", 1, self.now)["total"]["all"]["calls"], 5)    # the period

    # BUG-90
    def test_cache_reads_and_writes_are_priced_apart_from_fresh_input(self):
        job = self.job("alpha")
        self.calls(job, [{"agent": "triage", "model": "claude", "calls": 1, "recorded_at": self.now - 1,
                          "detail": {"backend": "claude", "prompt_tokens": 1000000, "output_tokens": 0,
                                     "cache_read_tokens": 800000, "cache_write_tokens": 100000}}])
        self.p.settings.save({"usage.prices": "claude=3/15"})
        cost = self.p.usage.usage("alpha", 30, self.now)["total"]["claude"]["cost"]
        # 100k fresh x 3 + 800k read x 0.3 + 100k written x 3.75 = 0.3 + 0.24 + 0.375 (dollars)
        self.assertAlmostEqual(cost, 0.915, places=6)

    def test_claude_without_a_price_is_counted_not_costed(self):
        self.fill()
        self.p.settings.save({"usage.prices": "opus=15/75"})
        t = self.p.usage.usage("alpha", 30, self.now)["total"]["claude"]
        self.assertEqual((t["calls"], t["cost"], t["unpriced_calls"]), (2, 0.0, 2))

    def test_a_warning_then_a_refusal_which_an_administrator_lifts(self):
        self.fill()
        self.more_claude("alpha", 7)                  # Claude: 2 + 7 = 9 (the local model's 7 calls never count)
        self.p.usage.set_quota("alpha", {"calls": 10})
        s = self.p.usage.status("alpha", self.now)
        self.assertEqual((s["state"], s["measures"][0]["percent"]), ("warning", 90.0))
        self.p.usage.check("build", "alpha", self.now)                        # a warning does not refuse
        self.assertTrue(any(e["kind"] == "quota_warning" for e in self.p.store.rows("events")))
        self.p.usage.set_quota("alpha", {"calls": 9})
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", self.now)
        self.assertIn("lift", raised.exception.args[0]["quota"])
        self.p.usage.check("crawl", "alpha", self.now)                        # a job without the model still runs
        self.p.usage.check("build", "beta", self.now)                         # another project is not affected
        self.p.usage.lift("alpha", "admin", self.now)
        self.assertEqual(self.p.usage.check("build", "alpha", self.now)["lifted"]["by"], "admin")
        self.assertFalse(self.p.usage.status("alpha", self.now + 40 * DAY)["lifted"])   # until the month ends
        self.p.usage.unlift("alpha", self.now)
        with self.assertRaises(QuotaReached):
            self.p.usage.check("build", "alpha", self.now)

    def running_build(self, project, lines, status="RUNNING", tests=None, backend="claude"):
        """A build job with a model log its stages have written (generated/<test>/logs/model_usage.jsonl)."""
        import json
        job = self.job(project)
        self.p.store.update_job(job, status=status, started_at=self.now - 60)
        token = auth.PROJECT.set(project)
        try:
            log = self.paths.generated / "t1" / "logs" / "model_usage.jsonl"
            log.parent.mkdir(parents=True, exist_ok=True)
            at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.now - 5))
            log.write_text("".join(json.dumps({"at": at, "stage": "plan", "backend": backend, "model": "sonnet" if backend == "claude" else "qwen",
                                               "prompt_tokens": 100, "output_tokens": 20, "seconds": 1.5}) + chr(10)
                                   for _ in range(lines)), encoding="utf-8")
        finally:
            auth.PROJECT.reset(token)
        return job

    def test_new26_a_running_builds_model_use_is_seen_while_it_runs_and_not_twice_after(self):
        job = self.running_build("alpha", 3)
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"], {"calls": 3, "tokens": 360})
        self.assertEqual(self.p.usage.usage("alpha", 30, self.now)["by_stage"][0]["calls"], 3)
        self.assertEqual(self.p.usage.status("beta", self.now)["used"]["calls"], 0, "another project's: none")
        self.p.store.update_job(job, status="DONE")
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"]["calls"], 0,
                         "ended: the ledger holds its rows (ingest), the log is not counted again")
        self.calls(job, [{"agent": "planner", "model": "sonnet", "calls": 3, "recorded_at": self.now - 1}])
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"]["calls"], 3)

    def test_dec33_ingest_replaces_a_jobs_usage_rows_and_keeps_the_runners_stop_reason(self):
        import json
        from qeip.ingest import ingest_orchestrator_job
        job = self.job("alpha")
        self.p.store.update_job(job, status="FAILED", started_at=self.now - 60, ended_at=self.now,
                                summary={"note": "stopped: the monthly model limit was reached"})
        self.calls(job, [{"agent": "old", "model": "x", "calls": 7, "recorded_at": self.now - 30}])   # from an earlier ingest
        token = auth.PROJECT.set("alpha")
        try:
            report = self.paths.generated / "t1" / "run_report.json"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({"stages": {}, "model_usage": {"by_stage_backend": [
                {"stage": "plan", "backend": "claude", "model": "m", "calls": 2, "prompt_tokens": 10,
                 "output_tokens": 5}]}}), encoding="utf-8")
            for _ in range(2):                                         # ingested twice: still the one source
                summary = ingest_orchestrator_job(self.p.store, self.p.store.get_job(job), self.paths)
        finally:
            auth.PROJECT.reset(token)
        rows = self.p.store.rows("model_calls", {"job_id": job})
        self.assertEqual([(r["agent"], r["calls"]) for r in rows], [("plan", 2)])
        self.assertEqual(summary["note"], "stopped: the monthly model limit was reached")
        self.assertEqual(self.p.store.get_job(job)["summary"]["note"], "stopped: the monthly model limit was reached")
        with self.assertRaises(ValueError):
            self.p.store.delete_rows("audit", {})

    def test_new107_a_run_with_discovery_rounds_counts_its_claude_use_by_the_same_recorder_as_a_build(self):
        import json
        from qeip.ingest import ingest_orchestrator_job
        report = self.paths.generated / "t1" / "run_report.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"stages": {}, "model_usage": {"by_stage_backend": [
            {"stage": "plan", "backend": "claude", "model": "m", "calls": 4, "prompt_tokens": 20000,
             "output_tokens": 2000}]}}), encoding="utf-8")
        job = self.job("alpha", kind="run")
        self.p.store.update_job(job, status="DONE", started_at=self.now - 60, ended_at=self.now)
        token = auth.PROJECT.set("alpha")
        try:
            for _ in range(2):                                   # ingested twice: still once
                ingest_orchestrator_job(self.p.store, self.p.store.get_job(job), self.paths)
        finally:
            auth.PROJECT.reset(token)
        rows = self.p.store.rows("model_calls", {"job_id": job})
        self.assertEqual([(r["agent"], r["calls"]) for r in rows], [("plan", 4)])
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"], {"calls": 4, "tokens": 22000},
                         "the Usage screen and the monthly limit see it")
        self.assertEqual(self.p.usage.status("beta", self.now)["used"]["calls"], 0, "only its own project's")
        # a run that made no model call adds nothing
        quiet = self.job("alpha", kind="run")
        report.write_text(json.dumps({"stages": {}, "model_usage": {"by_stage_backend": []}}), encoding="utf-8")
        self.p.store.update_job(quiet, status="DONE", started_at=self.now - 30, ended_at=self.now)
        token = auth.PROJECT.set("alpha")
        try:
            ingest_orchestrator_job(self.p.store, self.p.store.get_job(quiet), self.paths)
        finally:
            auth.PROJECT.reset(token)
        self.assertEqual(self.p.store.rows("model_calls", {"job_id": quiet}), [])

    def test_new26_follow_up_a_cancelled_build_without_a_report_keeps_its_model_use(self):
        from qeip.ingest import ingest_orchestrator_job
        job = self.running_build("alpha", 3)
        self.p.store.update_job(job, status="CANCELLED", ended_at=self.now)
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"]["calls"], 0, "ended: no live count")
        token = auth.PROJECT.set("alpha")
        try:
            ingest_orchestrator_job(self.p.store, self.p.store.get_job(job), self.paths)
            ingest_orchestrator_job(self.p.store, self.p.store.get_job(job), self.paths)      # twice: still once
        finally:
            auth.PROJECT.reset(token)
        self.assertEqual(self.p.usage.status("alpha", self.now)["used"], {"calls": 3, "tokens": 360})
        self.assertEqual(self.p.usage.status("beta", self.now)["used"]["calls"], 0)

    def test_gap68_a_build_past_its_limit_is_told_to_stop_and_one_under_it_is_not(self):
        job = self.running_build("alpha", 3)
        row = self.p.store.get_job(job)
        file = self.p.runner.quota_file(job)
        self.p.usage.set_quota("alpha", {"calls": 100})
        self.p._build_tick(row)
        self.assertFalse(file.exists(), "under the limit nothing changes")
        self.p.usage.set_quota("alpha", {"calls": 3})
        self.p._build_tick(row)
        self.assertIn("alpha", file.read_text(encoding="utf-8"))
        self.assertIn("at its limit", file.read_text(encoding="utf-8"))
        self.assertEqual(len(self.p.store.rows("events", {"kind": "build_quota_stop"})), 1)
        self.p._build_tick(row)
        self.assertEqual(len(self.p.store.rows("events", {"kind": "build_quota_stop"})), 1, "told once")
        self.p.usage.lift("alpha", "ann") if hasattr(self.p.usage, "lift") else None
        self.p.usage.set_quota("alpha", {"calls": 100})
        self.p._build_tick(row)
        self.assertFalse(file.exists(), "a raised limit lets it go on")

    def test_owner_29_nov_the_stage_boundary_stop_follows_the_claude_only_figure(self):
        job = self.running_build("alpha", 3, backend="local")
        row = self.p.store.get_job(job)
        file = self.p.runner.quota_file(job)
        self.p.usage.set_quota("alpha", {"calls": 1})
        self.p._build_tick(row)
        self.assertFalse(file.exists(), "local use never stops a build")

    def test_a_token_limit_and_the_platform_default(self):
        self.fill()
        self.p.settings.save({"usage.default_tokens": 1000000})
        self.assertEqual(self.p.usage.status("alpha", self.now)["state"], "reached")
        self.p.usage.set_quota("alpha", {"tokens": 0})                         # the project's own: no limit
        self.assertEqual(self.p.usage.status("alpha", self.now)["measures"], [])
        with self.assertRaises(ValueError):
            self.p.usage.set_quota("alpha", {"warn_percent": 150})

    def test_starting_a_build_is_refused_at_the_limit(self):
        self.fill()
        self.more_claude("alpha", 3)
        self.p.usage.set_quota("alpha", {"calls": 5})
        token = auth.PROJECT.set("alpha")
        try:
            with self.assertRaises(QuotaReached):
                self.p.submit("build", {"app": "demo"})
        finally:
            auth.PROJECT.reset(token)

    def test_every_model_use_stops_at_the_limit(self):
        """GAP-56: a triage question and a healing run are refused like a build; a run without a model is not."""
        from unittest import mock
        self.fill()
        self.more_claude("alpha", 3)
        self.p.usage.set_quota("alpha", {"calls": 5})
        token = auth.PROJECT.set("alpha")
        try:
            with self.assertRaises(QuotaReached) as raised:
                self.p.triage_agent.gate()
            self.assertIn("alpha", raised.exception.args[0]["quota"])
            with self.assertRaises(QuotaReached):
                self.p.triage_agent.explain({"tests": ["t"], "signature": "s"})
            # a ticked box never blocks a run: a run whose only model use is healing goes ahead without healing
            with (mock.patch.object(self.p.commands, "selfheal", return_value={"folder": "x"}),
                  mock.patch.object(self.p, "_submit", return_value=["j1"]) as submitted):
                self.p.submit("run", {"app": "demo"})
                self.assertEqual(submitted.call_args.args[1]["_selfheal_off"], "the project's model limit is reached")
                self.assertEqual(self.p.commands.selfheal_or_why(submitted.call_args.args[1])[1],
                                 "the project's model limit is reached", "the run's page says why")
            with mock.patch.object(self.p.commands, "selfheal", return_value=None):
                with self.assertRaises(QuotaReached):
                    self.p.submit("build", {"app": "demo"})             # a build asks a model for itself: refused still
            with mock.patch.object(self.p.commands, "selfheal", return_value=None):
                self.assertFalse(self.p._asks_model("run", {"app": "demo"}))
                self.p.usage.check("run", "alpha")                  # no model: not stopped
            self.p.usage.lift("alpha", "admin")
            self.p.triage_agent.gate()                              # lifted: asks again
        finally:
            auth.PROJECT.reset(token)

    def test_triage_question_over_http_is_refused_clearly_at_the_limit(self):
        """GAP-56: POST /api/triage/explain at the limit answers 400 with the limit's text, not a 500."""
        import json, threading, urllib.error, urllib.request
        from unittest import mock
        from qeip.api import register_routes
        from qeip.web import Router, make_server
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        router = Router()
        register_routes(router, self.p)
        server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            self.p.usage.set_quota("default", {"calls": 0})
            self.p.usage.check = mock.Mock(side_effect=QuotaReached("default", "limit reached"))
            def report(source, explain=False):
                self.p.usage.check("triage", "default")
            with (mock.patch.object(self.p.triage_agent, "sources", return_value=[{"id": "job:x"}]),
                  mock.patch.object(self.p.triage_agent, "report", side_effect=report)):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_address[1]}/api/triage/explain", data=b"{}", method="POST",
                    headers={"Content-Type": "application/json", "X-Requested-With": "test"})
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    urllib.request.urlopen(req, timeout=30)
                with raised.exception as exc:
                    self.assertEqual(exc.code, 400)
                    self.assertNotIn("QuotaReached", exc.read().decode())
        finally:
            server.shutdown()
            server.server_close()

    def test_a_scenario_run_calls_no_model(self):
        """GAP-56: scenario runs replay built steps (no model); only a build from words is gated, as a build."""
        self.assertFalse(self.p._asks_model("e2e", {"model": "x"}))
        self.assertFalse(self.p._asks_model("scenarios", {"scenarios": ["a"]}))

    def test_who_may_see_and_change(self):
        need = permissions.rule_for
        self.assertEqual(need("GET", "/api/projects/{pid}/usage"), "project.manage")
        self.assertEqual(need("GET", "/api/usage"), "platform")
        self.assertEqual(need("PUT", "/api/projects/{pid}/quota"), "platform")
        self.assertEqual(need("POST", "/api/projects/{pid}/quota/lift"), "project.manage")   # GAP-56: with the setting

    def test_the_build_ledger_keeps_the_tokens_and_the_claude_calls(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            report = {"model_usage": {"by_stage_backend": [
                {"stage": "plan", "backend": "local", "model": "qwen", "calls": 2, "failed_calls": 1,
                 "prompt_tokens": 500, "output_tokens": 50, "seconds": 3.0},
                {"stage": "locate", "backend": "claude", "model": "claude-x", "calls": 2, "failed_calls": 0,
                 "prompt_tokens": 900, "output_tokens": 90, "seconds": 4.0}]}}
            rows = ingest.model_rows("j1", "t", Path(tmp), report)
        local, claude = rows[0], rows[1]
        self.assertEqual((local["calls"], local["failed_calls"], local["detail"]["recorded"]), (2, 1, True))
        self.assertEqual((local["detail"]["prompt_tokens"], local["detail"]["backend"]), (500, "local"))
        self.assertEqual((claude["agent"], claude["calls"], claude["detail"]["backend"], claude["detail"]["output_tokens"]),
                         ("locate", 2, "claude", 90))


class BeforeAJobStartsTests(unittest.TestCase):
    """DEC-33 follow-up: the model limit and Claude's plan limit are checked once, before a job starts (never per call)."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.now = time.time()
        self.token = auth.PROJECT.set("alpha")

    def tearDown(self):
        auth.PROJECT.reset(self.token)
        self.p.close()
        self._repo.__exit__(None, None, None)

    def finished(self, kind="build", tests=2, calls=4, tokens=2000, backend="claude"):
        job = self.p.store.create_job(kind, app="demo", title=kind, command=["x"])
        self.p.store.update_job(job, status="DONE", summary={"tests": [{"test": f"t{i}"} for i in range(tests)]})
        self.p.store.add_rows("model_calls", [{"job_id": job, "test": "t0", "agent": "planner", "model": "claude" if backend == "claude" else "qwen",
                                               "calls": calls, "recorded_at": self.now - 60,
                                               "detail": {"backend": backend, "prompt_tokens": tokens // 2,
                                                          "output_tokens": tokens // 2}}])
        return job

    def hold_claude(self, until=None, needs=True):
        wait = {"message": "Claude limit reached, resumes at 14:05", "since": self.now - 60, "until": until or self.now + 600}
        self.p.usage.claude_waits_hook = lambda: [wait]
        self.p.usage.needs_claude_hook = lambda kind: needs
        return wait

    def test_a_build_the_months_limit_cannot_fit_is_refused_with_the_estimate(self):
        for _ in range(3):
            self.finished()                                  # 1000 tokens and 2 calls a test; 6000 tokens used
        self.p.usage.set_quota("alpha", {"tokens": 10000})
        estimate = self.p.usage.estimate("build", "alpha", 5)
        self.assertEqual((estimate["tokens"], estimate["calls"], estimate["jobs"]), (5000, 10, 3))
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", units=5)
        self.assertEqual(raised.exception.args[0]["quota"],
                         "Not enough model use left for this build: about 5000 tokens needed, 4000 left this month "
                         "(limit 10000). An administrator can lift the limit.")
        self.p.usage.check("build", "alpha", units=4)       # 4000 fits exactly
        self.p.usage.lift("alpha", "admin")
        self.p.usage.check("build", "alpha", units=50)      # lifted: not refused
        self.p.usage.unlift("alpha")
        with mock.patch.object(self.p, "_build_units", return_value=5), \
                mock.patch.object(self.p, "_submit", return_value=["j"]) as queued:
            with self.assertRaises(QuotaReached):
                self.p.submit("build", {"app": "demo"})
            queued.assert_not_called()                       # refused before the job is queued

    def test_owner_29_nov_a_limit_counts_claude_only(self):
        self.finished(backend="local", calls=500, tokens=900000)
        self.p.usage.set_quota("alpha", {"calls": 10, "tokens": 5000})
        status = self.p.usage.status("alpha", self.now)
        self.assertEqual((status["used"], status["state"]), ({"calls": 0, "tokens": 0}, "ok"), "local use never counts")
        self.p.usage.check("build", "alpha", self.now)
        self.finished(backend="claude", calls=10, tokens=1000)         # mixed: only Claude's 10 calls and 1000 tokens
        status = self.p.usage.status("alpha", self.now)
        self.assertEqual((status["used"], status["state"]), ({"calls": 10, "tokens": 1000}, "reached"))
        with self.assertRaises(QuotaReached):
            self.p.usage.check("build", "alpha", self.now)
        self.assertEqual(self.p.usage.usage("alpha", 30, self.now)["total"]["local"]["calls"], 500, "still shown as a figure")

    def test_owner_29_nov_the_estimate_is_claude_only_and_a_local_build_needs_nothing(self):
        for _ in range(3):
            self.finished(backend="local", calls=500, tokens=900000)
        estimate = self.p.usage.estimate("build", "alpha", 10)
        self.assertEqual((estimate["possible"], estimate["calls"], estimate["tokens"]), (True, 0, 0))
        self.p.usage.set_quota("alpha", {"tokens": 100})
        self.p.usage.check("build", "alpha", units=10)                  # needs nothing from the limit
        for _ in range(3):
            self.finished(backend="claude", calls=4, tokens=2000)
        self.assertEqual(self.p.usage.estimate("build", "alpha", 2)["tokens"], 1000, "local builds count as none")
        for _ in range(4):
            self.finished(backend="claude", calls=4, tokens=2000)
        self.assertEqual(self.p.usage.estimate("build", "alpha", 2)["tokens"], 2000)

    def test_s2_the_date_shows_when_the_reset_is_not_today(self):
        noon = time.mktime((2026, 11, 29, 12, 0, 0, 0, 0, -1))
        held = {"since": noon - 600, "until": noon + 3600, "guess": False}
        today = self.p.usage._claude_text(held, noon)[0]
        later = self.p.usage._claude_text({**held, "until": noon + 20 * 3600}, noon)[0]
        self.assertTrue(today.endswith("it resets at 13:00."), today)
        self.assertTrue(later.endswith("it resets at Mon 30 Nov 08:00."), later)

    def test_the_calls_limit_is_estimated_in_calls(self):
        for _ in range(3):
            self.finished()
        self.p.usage.set_quota("alpha", {"calls": 20})       # 12 calls used; a test is 2 calls
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", units=5)
        self.assertIn("about 10 calls needed, 8 left this month (limit 20)", raised.exception.args[0]["quota"])

    def test_without_history_only_the_reached_check_applies_and_says_the_estimate_was_not_possible(self):
        self.finished()
        self.finished()                                      # two builds: too few
        self.p.usage.set_quota("alpha", {"tokens": 5000})
        status = self.p.usage.check("build", "alpha", units=500)     # an estimate would not fit; none is possible
        self.assertEqual((status["estimate"]["possible"], status["estimate"]["jobs"]), (False, 2))
        self.assertEqual(status["estimate"]["note"], "too few earlier builds to estimate how much this one needs")
        self.p.usage.set_quota("alpha", {"tokens": 3000})            # 4000 used: reached
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", units=1)
        self.assertNotIn("too few", raised.exception.args[0]["quota"], "a plain limit reached says nothing of estimates")
        self.p.usage.set_quota("alpha", {"tokens": 100000})
        for kind, noun in (("api_cases", "jobs"), ("learning", "jobs")):         # no history of these kinds
            note = self.p.usage.check(kind, "alpha", uses_model=True)["estimate"]["note"]
            self.assertIn(f"too few earlier {noun} to estimate", note)
        self.assertNotIn("estimate", self.p.usage.check("triage", "alpha"), "triage has no job history: no estimate")

    def test_a_plan_limit_claude_reported_refuses_a_build_that_needs_claude_until_the_reset(self):
        self.hold_claude()
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", now=self.now)
        said = raised.exception.args[0]["quota"]
        clock = lambda at: time.strftime("%H:%M", time.localtime(at))
        self.assertIn(f"Claude's plan limit was reached at {clock(self.now - 60)}; it resets at {clock(self.now + 600)}. "
                      "The build can start after that.", said)
        self.assertIn("cannot ask Claude for the balance in advance", said)
        self.p.usage.claude_waits_hook = None                # the job that reported it is gone: the platform remembers
        with self.assertRaises(QuotaReached):
            self.p.usage.check("build", "alpha", now=self.now + 300)
        self.p.usage.needs_claude_hook = lambda kind: False   # every stage routed to the local model: no Claude needed
        self.p.usage.check("build", "alpha", now=self.now + 300)
        self.p.usage.needs_claude_hook = lambda kind: True
        self.p.usage.check("build", "alpha", now=self.now + 601)            # the reset has passed
        self.assertIsNone(self.p.usage.claude_limit(self.now + 601))

    def test_runs_and_scenario_runs_start_with_healing_off_under_each_limit(self):
        heal = {"folder": "x"}
        reasons = {}
        for name in ("model", "claude"):
            if name == "model":
                self.p.usage.set_quota("alpha", {"calls": 1})
                self.finished(calls=5)                       # the model limit: used up
            else:
                self.p.usage.lift("alpha", "admin")
                self.hold_claude()
            with mock.patch.object(self.p.commands, "selfheal", return_value=heal), \
                    mock.patch.object(self.p, "_submit", return_value=["j1"]) as queued:
                self.p.submit("run", {"app": "demo"})
                reasons[name] = self.p.commands.selfheal_or_why(queued.call_args.args[1])[1]
            with self.assertRaises(QuotaReached) as raised:          # what a scenario run's check raises
                self.p.usage.check("e2e", "alpha", uses_model=True)
            self.assertEqual(raised.exception.off_reason, reasons[name])
        self.assertEqual(reasons["model"], QUOTA_OFF)
        self.assertTrue(reasons["claude"].startswith("Claude's plan limit was reached at "), reasons)
        self.assertNotIn("VALIQE cannot", reasons["claude"])
        with mock.patch.object(self.p.commands, "selfheal", return_value=None), \
                mock.patch.object(self.p, "_submit", return_value=["j2"]) as queued:      # no healing asked: unaffected
            self.p.submit("run", {"app": "demo", "selfheal": False})
            self.assertNotIn("_selfheal_off", queued.call_args.args[1])

    def test_every_model_kind_goes_through_the_one_check(self):
        self.hold_claude()
        for kind in ("build", "triage", "api_cases", "learning"):
            with self.assertRaises(QuotaReached, msg=kind):
                self.p.usage.check(kind, "alpha", now=self.now)
        with self.assertRaises(QuotaReached):
            self.p.triage_agent.gate()
        with mock.patch.object(self.p, "_submit", return_value=["j"]) as queued, self.assertRaises(QuotaReached):
            self.p.submit("learning", {"last": 1})
        queued.assert_not_called()
        import inspect
        from qeip import api_case_jobs
        self.assertIn("self.usage.check(JOB_KIND", inspect.getsource(api_case_jobs.ApiCaseJobs.start))

    def real_routing(self, activities):
        """The real model_backend and model_config.json in the temporary repository (as test_model_routing does)."""
        from test_model_routing import MODEL_CONFIG, copy_backend
        copy_backend(self.paths.src)
        helpers.write(self.paths.agent / "model_config.json", {**MODEL_CONFIG, "activities": activities})
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("QE_MODEL_CONFIG", None)

    def write_hit(self, folder="jx", name="claude_limit_hit.json", hours=20, guess=False):
        import json
        path = self.paths.data / "work" / folder
        path.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(json.dumps({"until": self.now + hours * 3600, "message": "m", "since": self.now - 60,
                                             "guess": guess}), encoding="utf-8")
        return path

    def test_m1_a_hit_record_refuses_a_claude_build_is_remembered_and_expires_with_the_reset(self):
        import shutil
        from test_model_routing import MODEL_CONFIG
        self.real_routing(MODEL_CONFIG["activities"])                # test_case and supervisor use Claude
        folder = self.write_hit(hours=20)                            # the reset is 20 hours away: too far to wait for
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha")
        said = raised.exception.args[0]["quota"]
        self.assertIn("Claude's plan limit was reached at", said)
        day = lambda at: time.strftime("%Y-%m-%d", time.localtime(at))
        if day(self.now + 20 * 3600) != day(self.now):
            self.assertIn(time.strftime("%a %d %b", time.localtime(self.now + 20 * 3600)), said, "the date shows (not today)")
        else:
            self.assertNotIn(time.strftime("%a %d %b", time.localtime(self.now)), said, "today: the time only")
        shutil.rmtree(folder)                                        # housekeeping removed the job folder
        with self.assertRaises(QuotaReached):
            self.p.usage.check("build", "alpha")                     # remembered in data/usage.json
        self.assertTrue(self.p.usage._state().get("claude_limit"))
        with self.assertRaises(QuotaReached):                        # through the platform's own start
            self.p.submit("build", {"app": "demo"})
        self.p.usage.check("crawl", "alpha")                         # a job without the model is not touched
        self.p.usage.check("build", "alpha", now=self.now + 21 * 3600)   # reset passed
        # a build whose stages are all routed to the local model needs no Claude
        self.real_routing({n: {"use": "local"} for n in MODEL_CONFIG["activities"]})
        self.p.usage.check("build", "alpha")

    def test_m1_the_waiting_marker_and_the_hit_record_are_read_by_the_one_reader_and_a_local_build_passes(self):
        from test_model_routing import MODEL_CONFIG
        self.real_routing({n: {"use": "local"} for n in MODEL_CONFIG["activities"]})
        self.write_hit("j1", "claude_limit.json", hours=1)
        self.write_hit("j2", "claude_limit_hit.json", hours=5)
        self.assertEqual(sorted(round((w["until"] - self.now) / 3600) for w in self.p.model_routing.claude_waits()), [1, 5], "both kinds")
        self.p.usage.check("build", "alpha")                         # local only: allowed
        self.assertEqual(round((self.p.usage.claude_limit()["until"] - self.now) / 3600), 5, "the later reset is kept")
        import inspect
        from qeip.routes import jobs
        self.assertNotIn("remember", inspect.getsource(jobs), "a page read writes nothing")

    def test_s1_a_guessed_reset_says_about_and_an_administrator_clears_the_limit_audited(self):
        import json, threading, urllib.request
        from qeip.api import register_routes
        from qeip.web import Router, make_server
        self.hold_claude()
        self.p.usage.claude_waits_hook = lambda: [{"message": "m", "since": self.now - 60, "until": self.now + 600, "guess": True}]
        with self.assertRaises(QuotaReached) as raised:
            self.p.usage.check("build", "alpha", now=self.now)
        self.assertIn("it resets at about ", raised.exception.args[0]["quota"])
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        router = Router()
        register_routes(router, self.p)
        server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/usage/claude-limit/clear",
                                         data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json", "X-Requested-With": "test"})
            self.assertEqual(json.loads(urllib.request.urlopen(req, timeout=30).read()), {"ok": True, "cleared": True})
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(len(self.p.store.rows("audit", {"action": "claude_limit_cleared"})), 1)
        self.p.usage.check("build", "alpha", now=self.now)           # the same old hit is not remembered again
        self.assertIsNone(self.p.usage.claude_limit(self.now))

    def test_s5_the_later_reset_wins_when_limits_are_remembered_at_once(self):
        import threading
        waits = [{"message": "m", "since": self.now, "until": self.now + 100 + i, "guess": False} for i in range(12)]
        threads = [threading.Thread(target=self.p.usage.remember_claude_limit, args=(w,)) for w in waits]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.p.usage.claude_limit(self.now)["until"], self.now + 111)

    def test_s4_nothing_is_estimated_or_read_when_no_limit_is_set(self):
        with mock.patch.object(self.p.usage, "estimate") as estimate, \
                mock.patch.object(self.p, "_build_units", side_effect=AssertionError("counted")):
            self.p.usage.needs_claude_hook = lambda kind: self.fail("the routing was read")
            self.p.usage.check("build", "alpha", units=lambda: self.p._build_units("build", {}))
            estimate.assert_not_called()
        self.p.usage.set_quota("alpha", {"tokens": 5000})
        with mock.patch.object(self.p.usage, "estimate") as estimate:
            self.p.usage.check("triage", "alpha")
            estimate.assert_not_called()                             # triage has no job history

    def test_s5_build_units(self):
        cases = [{"name": f"t{i}", "file": f"t{i}.json"} for i in range(4)]
        with mock.patch.object(self.p.commands, "test_cases", return_value=cases):
            with mock.patch.object(self.p.app_data, "owned", return_value=None):
                self.assertEqual(self.p._build_units("build", {"tests": "all"}), 4, "all, no application")
                self.assertEqual(self.p._build_units("build", {}), 4)
            with mock.patch.object(self.p.app_data, "owned", return_value={"t1", "t2"}):
                self.assertEqual(self.p._build_units("build", {"app": "demo", "tests": "all"}), 2, "all of an application")
            self.assertEqual(self.p._build_units("build", {"tests": ["t0", "t3"]}), 2, "named")
            self.assertEqual(self.p._build_units("build", {"tests": []}), 1, "empty: left to its own refusal")
            self.assertEqual(self.p._build_units("build", {"tests": ["nope"]}), 1, "unknown: left to its own refusal")
            self.assertEqual(self.p._build_units("run", {"tests": ["t0", "t3"]}), 1, "not a build")

    def test_nothing_is_checked_per_model_call(self):
        source = (Path(__file__).resolve().parents[2] / "src" / "model_backend.py").read_text(encoding="utf-8")
        for name in ("QuotaReached", "import qeip", "from qeip", "usage.check", "Usage("):
            self.assertNotIn(name, source)


if __name__ == "__main__":
    unittest.main()
