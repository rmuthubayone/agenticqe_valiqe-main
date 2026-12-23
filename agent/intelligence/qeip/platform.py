"""
Platform: the platform object - it wires the store, the job runner, configuration and the readers
together, and holds the orchestration the routes ask for (jobs submitted, builds then runs, Scenario
Builder jobs, suite runs, health checks). Moved out of api.py (ARC-09), unchanged; api.py re-exports it.
ARC-51: this file holds the wiring (start-up, construction, close); the rest is three groups, one class each, that
Platform takes together: platform_core.py (CoreOps), platform_agents.py (AgentOps), platform_operations.py (RunOps).

The edition (qeip/editions.py, config/editions.json) decides what of it is served: full VALIQE, or the
Scenario Builder edition, which starts no background work of the other modules (schedules, the element catalog).

Usage:
    platform = Platform(paths)
    platform = Platform(paths, edition="scenario_builder")
"""

import shutil                      # noqa: F401  (tests patch qeip.platform.shutil)
import threading
from pathlib import Path

from qeip import at_server
from qeip.access_tokens import AccessTokens
from qeip.agent_config import AgentConfig
from qeip.alerts import FAILED_KINDS as ALERT_FAILED_KINDS, RUN_KINDS as ALERT_RUN_KINDS, Alerts
from qeip.app_data import AppData
from qeip.apps import Apps
from qeip.auth import Auth, PROJECT
from qeip.backup import Backups
from qeip.build_review import BuildReview
from qeip.command_center import CommandCenter
from qeip.commands import CommandBuilder
from qeip.api_case_jobs import ApiCaseJobs
from qeip.learning_measure import LearningMeasure
from qeip.concrete import ConcreteSteps
from qeip.config import Settings, audit_copy_target
from qeip.crawl_config_view import CrawlConfigView
from qeip.crawl_graphs import CrawlGraphs
from qeip.crawl_health import CrawlHealth
from qeip.duplicates import Duplicates
from qeip.e2e_bridge import E2EBuilder
from qeip.elements import Elements
from qeip.environments import Environments
from qeip.flakiness import Flakiness
from qeip.frameworks import Frameworks
from qeip.global_search import GlobalSearch
from qeip.groups import Groups
from qeip.housekeeping import Housekeeping
from qeip.local_sync import LocalSync
from qeip.ingest import ingest_check_job, ingest_crawl_job, ingest_orchestrator_job
from qeip.insights import KPI_JOB_KINDS, Insights
from qeip.jobs import InstanceLock, JobRunner, run_here_configured
from qeip.keyword_catalog import KeywordCatalog
from qeip.keyword_usage import KeywordUsage
from qeip.map_tools import MapTools
from qeip.model_routing import ModelRouting
from qeip.notifications import KINDS as NOTIFY_KINDS, PortalNotifications
from qeip.oidc import IdentityConfig, Oidc
from qeip.page_scans import PageScans
from qeip.pipeline_files import PipelineFiles
from qeip.platform_agents import AgentOps
from qeip.platform_core import CoreOps
from qeip.platform_operations import RunOps
from qeip.projects import AppRecords, Projects
from qeip.readiness import Readiness
from qeip.recordings import Recordings
from qeip import selfheal_runs
from qeip.reports import Reports
from qeip.roles import Roles
from qeip.run_history import RunHistory
from qeip.sap_recordings import SapRecordings
from qeip.sap_spy import SapSpy
from qeip.scheduler import Scheduler
from qeip.step_words import StepWords
from qeip.store import Store          # noqa: F401  (tests patch qeip.platform.Store)
from qeip.tasks import Tasks
from qeip.telemetry import Telemetry
from qeip.testcases import TestCases
from qeip.testdata import TestData
from qeip.triage import Triage
from qeip.triage_agent import TriageAgent
from qeip.request_load import RequestCounter, RequestLoad
from qeip.usage import Usage
from qeip.workspace_move import WorkspaceMove


class Platform(CoreOps, AgentOps, RunOps):
    def first_clean(self, background):
        """The clean-up due at start-up. A running portal does it off the start-up path (BUG-91): a big
        data folder must not hold the portal back; the clean-up holds its own lock, so the daily tick is safe."""
        def run():
            try:
                self.housekeeping.daily()
            except Exception as exc:                 # noqa: BLE001 - a clean-up never stops the portal
                self.store.event("cleanup_failed", f"the start-up clean-up failed: {exc}", severity="error")
        if background:
            self._first_clean = threading.Thread(target=run, name="first-clean", daemon=True)
            self._first_clean.start()
        else:
            run()

    def __init__(self, paths, start_threads=True, edition=None, allow_migrate=False):
        # One portal per data folder: the lock comes before anything opens (and migrates) the database, so a second
        # start leaves the running portal's database as it is (BUG-120). The job runner keeps the lock afterwards.
        self._instance = InstanceLock(Path(paths.logs).parent / "jobs.lock")
        self._instance.acquire()
        try:
            self._build(paths, start_threads, edition, allow_migrate)
        except BaseException:
            self._instance.release()
            raise

    def _build(self, paths, start_threads, edition, allow_migrate=False):
        from qeip import editions
        self.edition = editions.load(edition)
        self.paths = paths
        paths.ensure_agent_folders()           # a clone has no agent/input, output or reference (GAP-100)
        from qeip import database
        self.store = database.open_store(paths, allow_migrate=allow_migrate)   # an older database is upgraded only on request (GAP-91)
        try:
            from qeip import state_version
            for name in state_version.apply(paths.data):             # the state files' own version (GAP-93)
                self.store.event("state_migrated", f"state files upgraded: {name}")
        except RuntimeError:
            self.store.close()                  # newer state files than this code: refused, nothing changed
            raise
        from qeip import private_files                 # owner-only data folder and private files (SEC-114)
        tightened = private_files.secure(paths)
        if tightened:
            self.store.event("file_permissions", f"{len(tightened)} private file(s) or folder(s) could be read by "
                             "other accounts: made readable by this account only",
                             severity="warn", ref={"paths": [str(p) for p in tightened[:50]]})
        # slow work a request asks for (PDFs) runs here, never inside the request (ARC-08)
        self.tasks = Tasks(self.store.changes)
        self.tasks.define("pdf", workers=1)       # each PDF starts a browser: one at a time
        self.settings = Settings(paths, self.store)
        from qeip import frameworks as _frameworks           # NEW-83: self-healing is required on the server
        loading = _frameworks.selfheal_loading()
        folder, absent = loading.locate(self.settings.get("selfheal.folder"), paths.resolve)
        if absent:
            self.store.close()
            raise RuntimeError("VALIQE did not start: " + absent)
        loading.export_folder(folder)               # every job this portal starts finds it the same way
        from qeip import file_storage              # DEP-03: the files' storage (the data folder's, unless set)
        self.file_storage = file_storage.open_storage(paths, settings=self.settings)
        from qeip import data_location                 # ARC-76: the data belongs on a local disk
        remote = data_location.problems(paths.data)
        if remote:
            if self.settings.get("platform.refuse_remote_data"):
                self.store.close()
                raise RuntimeError("VALIQE did not start: " + data_location.sentence(remote)
                                   + " (Administration > Platform settings: refuse to start with the data on a network share)")
            self.store.event("data_location", data_location.sentence(remote), severity="warn",
                             ref={"kinds": [f["kind"] for f in remote]})
        self.store.audit_copy_path = lambda: audit_copy_target(self.settings.get("audit.copy_file"), paths)    # GAP-108
        self.agent_cfg = AgentConfig(paths)
        self.apps = Apps(paths)
        self.commands = CommandBuilder(paths, self.agent_cfg, self.apps, self.settings)
        self.files = PipelineFiles(paths, self.commands, self.store)
        self.app_data = AppData(paths, self.apps, self.commands, self.settings)
        self.commands.type_fixes = self.app_data.type_fixes     # a build reads the crawl's corrected page types (NEW-217)
        self.triage = Triage(paths)
        self.test_cases = TestCases(paths, self.commands)
        self.step_words = StepWords(paths, self.app_data, self.store)
        self.test_data = TestData(paths, self.commands)
        self.build_review = BuildReview(self.store)
        self.duplicates = Duplicates(paths, self.commands)
        self.elements = Elements(paths, self.commands, self.store, self.app_data, self.triage)
        self.page_scans = PageScans(paths, self.apps, self.app_data, self.settings, self.store)
        self.recordings = Recordings(paths, self.apps, self.settings, self.store, self.page_scans)
        self.insights = Insights(paths, self.apps, self.app_data, self.store, self.page_scans)
        self.frameworks = Frameworks(paths, self.settings, self.store)       # sets paths.framework first
        self.elements.framework_row = lambda: self.publish_target(None)     # the project's framework, for the locator editor
        # NEW-151: the one answer to "is this test built, where is its file and its data", from the test's own
        # project (its chosen framework, that framework's map, the test's application) - every screen reads it
        self.built = self.files.built
        self.built.framework_row = lambda: self.publish_target(None)
        self.built.app_folder = lambda app: self.agent_cfg.effective("orchestrator").get("framework") or app
        self.built.tests_by_app = self.app_data.tests_by_app
        self.app_data.built = self.test_data.built = self.elements.built = self.built
        self.sap_spy = SapSpy()
        self.sap_recordings = SapRecordings(paths, self.frameworks)
        self.triage_agent = TriageAgent(paths, self.settings, self.store, self.triage, self.frameworks, apps=self.apps)
        self.triage_agent.known_secrets = lambda job: self._run_secret_values(job)       # TRI-A: hidden in every item
        self.roles = Roles(paths, self.store)
        self.projects = Projects(paths, self.store)
        self.commands.owner_hook = self.projects.legacy_owner     # DEC-35: a job with no project files under its application's owner
        self.store.projects = self.projects                      # NEW-76: a read with no project chosen finds the application's owner
        self.apps.projects = self.projects                       # NEW-78: environment settings are filed per project
        self.usage = Usage(self.settings, self.store, self.projects)      # GAP-24: model use and limits per project
        self.usage.live_hook = self._live_model_rows
        self.request_counter = RequestCounter(self.store.request_minutes_add)     # the limiter tells it of each request
        self.request_load = RequestLoad(self.store, self.settings, self.request_counter)
        self.triage_agent.gate = lambda: self.usage.check("triage", PROJECT.get())    # GAP-56: a question stops at the limit
        paths.workspace_hook = self.projects.workspace_root    # the request's project's folders (ARC-01)
        # the request's project scopes what the platform lists and reads (projects.py)
        self.settings.overrides_hook = self.projects.overrides
        self.apps.allowed_hook = self.projects.allowed_apps
        self.frameworks.allowed_hook = self.projects.allowed_frameworks
        self.frameworks.projects_hook = lambda: self.projects.list(archived=True)
        self.auth = Auth(paths, self.settings, self.store, self.roles, self.projects)
        self.groups = Groups(paths, self.store, self.roles, self.projects, self.settings)     # GAP-25
        self.auth.groups = self.groups
        self.access_tokens = AccessTokens(paths.data, self.store)                 # CI pipelines' bearer tokens (GAP-16)
        self.auth.tokens = self.access_tokens
        from qeip.result_links import ResultLinks
        self.result_links = ResultLinks(self.auth, self.settings)     # a run's result pages reach each other (NEW-188)
        self.identity = IdentityConfig(paths, self.store)            # company sign-in, directory sync (GAP-25)
        self.oidc = Oidc(self.identity, self.settings)
        self.auth.oidc = self.oidc
        self.workspace_move = WorkspaceMove(paths, self.projects, self.apps, self.app_data, self.commands,
                                            self.store)
        self.keyword_catalog = KeywordCatalog(paths, self.settings)
        self._catalogs, self._catalog_lock = {}, threading.Lock()
        self.crawl_health = CrawlHealth(paths, self.apps, self.app_data, self.settings, self.store)
        self.crawl_config = CrawlConfigView(paths, self.apps, self.app_data, self.store, self.recordings)
        self.command_center = CommandCenter(paths, self.settings, self.store, self.apps, self.insights, self.crawl_health)
        self.readiness = Readiness(paths, self.apps, self.agent_cfg, self.files, self.settings, self.store)
        self.readiness.tests_overview = self.tests_overview
        self.readiness.frameworks = self.frameworks
        self.model_routing = ModelRouting(paths, self.agent_cfg, self.settings)
        self.readiness.routing = self.model_routing
        self.usage.claude_waits_hook = self.model_routing.claude_waits       # DEC-33: a plan limit a job reported,
        self.usage.needs_claude_hook = self.model_routing.uses_claude        # checked once, before a job starts
        self.run_history = RunHistory(self.store, self.triage, self.app_data)
        self.flakiness = Flakiness(paths, self.settings, self.store, self.app_data, self.run_history)
        self.telemetry = Telemetry(self.app_data, self.run_history, self.insights)
        self.reports = Reports(paths, self.settings, self.store, self.app_data, self.flakiness, self.telemetry)
        self.insights.flakiness = self.flakiness
        self.insights.run_history = self.run_history
        self.app_data.run_history = self.run_history
        self.app_data.quarantined = self.flakiness.quarantined      # PF-C: left out of tests passed on every screen
        self.app_data.pending_rebuilds = self.page_scans.pending_rebuilds       # PF-D: the portfolio's count
        # records kept per application: by the request's project and the application (SEC-42)
        for module in (self.insights, self.command_center, self.crawl_health,
                       self.page_scans, self.recordings, self.elements, self.frameworks,
                       self.app_data.type_fixes):  # SEC-50
            module.records = AppRecords(paths.data, self.projects)
        self.reports.report_records = AppRecords(paths.exports, self.projects)
        self.runner = JobRunner(self.store, paths.logs, instance=self._instance,
                                run_here=run_here_configured(self.settings))
        self.runner.run_here_hook = lambda: run_here_configured(self.settings)     # DEP-02: false: workers run jobs
        self.runner.env_hook = self._project_env
        self.runner.resolve_hook = paths.resolve                             # BUG-91: in-use markers
        # GAP-22: an environment's test data overrides and credentials for the jobs on it, and its approvals
        self.environments = Environments(paths, self.store, self.apps, auth_on=lambda: self.auth.enabled())
        self.runner.environment_hook = self.environments.run_variables
        self.runner.secret_hook = self._job_secret_names
        self.runner.timeout_hook = self._job_minutes_limit
        self.runner.disk_hook = self._disk_too_full
        self.runner.log_cap_hook = lambda: int(self.settings.get("jobs.max_log_mb") or 0) * 1024 * 1024
        self.runner.quiet_hook = lambda: int(self.settings.get("jobs.max_quiet_minutes") or 0) * 60
        self.runner.limit_hook = lambda: self.settings.get("server.max_running_jobs") or 1
        # ARC-05: from another computer, a job that would open a browser window on the server's screen is refused
        self.runner.submit_check = at_server.check_job
        self.runner.progress_hook = self._build_tick                         # NEW-26, GAP-68
        # NEW-244: before the results are read in, the build's reports list the scenarios that take a value by a name
        # a build changed (the Scenario Builder's own check; self.e2e is made below, before any job ends)
        self.runner.add_finish_hook("build", lambda job: self.e2e.note_renamed_values(job, paths.generated))
        self.runner.add_finish_hook("build", lambda job: ingest_orchestrator_job(self.store, job, paths))
        # before test data and locator fixes are put back: the files as the build published them
        self.local_sync = LocalSync(self)      # DEC-41: a build's files as a delivery for a tester's local program
        self.runner.add_finish_hook("build", self.local_sync.collect)
        self.runner.add_finish_hook("build", self._reapply_test_data)
        self.concrete = ConcreteSteps(paths, self.commands, self.test_cases, self.runner, self.store)
        self.api_case_jobs = ApiCaseJobs(paths, self.apps, self.runner, self.store, self.usage,
                                         lambda: self.publish_target(None), self.commands._framework_env,
                                         lambda name: next((r for r in self.frameworks.list() if r["name"] == name), {}))     # NEW-75
        self.runner.add_finish_hook("api_cases", self.api_case_jobs.finish)
        self.runner.add_finish_hook("api_build", self.api_case_jobs.finish_build)
        self.learning_measure = LearningMeasure(self)          # NEW-77: what the verified fixes are worth, per run
        self.runner.add_finish_hook("learning", self.learning_measure.finish)
        self.runner.add_finish_hook("build", self._reapply_locator_fixes)
        self.runner.add_finish_hook("build", self._queue_follow_up)     # NEW-145: a build without rounds: its run, with what it built
        self.runner.add_finish_hook("run", lambda job: ingest_orchestrator_job(self.store, job, paths, self.settings,
                                                                                    lambda j: self._run_secret_values(j)))
        self.runner.add_finish_hook("run", self._queue_follow_up)       # NEW-113: after the results are in: is a framework run needed?
        self.runner.add_finish_hook("run", lambda job: selfheal_runs.reports(paths, job))      # ARC-54 (3): a pass with an accepted fix verifies it quietly
        for kind in ("run", "suite", "e2e"):        # selfheal's own model calls are model use: in the ledger, with the limits
            self.runner.add_finish_hook(kind, lambda job: selfheal_runs.meter(self.store, paths, job))
        self.runner.add_finish_hook("crawl", lambda job: ingest_crawl_job(self.store, job, paths))
        self.runner.add_finish_hook("crawl", self.page_scans.finish_recrawl_job)
        self.runner.add_finish_hook("crawl", self.crawl_health.finish_crawl)
        self.runner.add_finish_hook("crawl", lambda job: self.warm_catalog([job["app"]] if job.get("app") else None))
        self.runner.add_finish_hook("build", self.page_scans.clear_built)
        self.runner.add_finish_hook("scan", self.page_scans.finish_scan_job)
        self.runner.add_finish_hook("record", self.recordings.finish_job)
        self.runner.add_finish_hook("journey_try", self.recordings.finish_try)
        self.runner.add_finish_hook("health", self.crawl_health.finish_job)
        self.runner.add_finish_hook("suite", self._finish_suite_run)
        for kind in ("run", "e2e"):        # DEC-32: whatever way a job ends, the typed secrets file does not stay
            self.runner.add_finish_hook(kind, self._drop_typed_secrets_of)
        for kind in KPI_JOB_KINDS:     # last: after the ingestors, a KPI snapshot for the feed (the kinds _busy watches)
            self.runner.add_finish_hook(kind, self.insights.after_job)
        self.runner.add_finish_hook("check", lambda job: ingest_check_job(self.store, job, paths))
        self.e2e = E2EBuilder(paths, self.settings, self.frameworks, self.runner, self.store)
        # GAP-55: the scenario lane runs up to server.scenario_jobs_at_once jobs, never two on one scenario or data row
        self.runner.width_hook = lambda lane: self.e2e.jobs_at_once() if lane == "scenario" else 1
        self.runner.beside_hook = self.e2e.may_run_beside
        self.e2e.environments = self.environments          # a scenario run's approval (GAP-27, GAP-22)
        self.e2e.commands = self.commands                  # a scenario run's standalone selfheal (NEW-74)
        self.e2e.usage = self.usage                        # and its model use, counted like other model use
        self.environments.on_refused = self.e2e.release_values    # DEC-23: a refused approval's held values are dropped
        self.e2e.projects = self.projects      # the bridge reads the platform's projects (SEC-43)
        self.projects.step_applications = self.e2e.step_applications_of     # what a persona may name
        self.e2e.result_links = self.result_links      # and opens a run's result pages through their link (NEW-188)
        self.e2e.edition = self.edition["name"]
        self.e2e.crawl = CrawlGraphs(paths, self.apps, self.app_data)     # the scenarios' crawl checks (ARC-26c)
        # keyword usage: the framework's tests and, when asked, the keyword steps of the project's scenarios (ARC-26)
        self.keyword_usage = KeywordUsage(self.keyword_catalog, self.e2e.keyword_steps)
        self.global_search = GlobalSearch(self)       # FEA-10
        self.map_tools = MapTools(self.app_data, self.e2e.keyword_steps)       # FEA-03/04/05: tests of a page, paths, crawl compare
        # last: a finished run's message to the project's Teams / Slack / Zoom channels, once its results are read
        self.notifications = PortalNotifications(paths, self.settings, self.store, self.projects)
        shown = self.edition.get("notifications") or {}      # what the edition's page links to and offers
        self.notifications.routes.update(shown.get("routes") or {})
        self.notifications.results = tuple(shown.get("results") or self.notifications.results)
        self.notifications.open_label = shown.get("open_label") or self.notifications.open_label
        self.notifications.sent_scope = shown.get("sent_scope")
        for kind in NOTIFY_KINDS:
            self.runner.add_finish_hook(kind, self.notifications.after_job)
        # each project's yes / no per event and channel; email, webhooks, failed builds and crawls (GAP-17)
        self.alerts = Alerts(paths, self.store, self.projects, chat=self.notifications)
        self.notifications.alerts = self.alerts
        self.auth.mailer = self.alerts.mail                   # password reset links (GAP-25)
        self.e2e.alerts = self.alerts                         # a run waiting for steps done by hand
        self.e2e.email_of = lambda name: (self.auth.get_user(name) or {}).get("email") or ""
        self.auth.link_base = lambda: (self.notifications.channels.link_base()
                                       if self.notifications.channels else "")
        for kind in (*ALERT_RUN_KINDS, *ALERT_FAILED_KINDS):
            self.runner.add_finish_hook(kind, self.alerts.after_job)
        self.housekeeping = Housekeeping(paths, self.settings, self.store)
        self.housekeeping.frameworks = self.frameworks
        self.backups = Backups(paths, self.store, self.projects, self.settings)   # backup and restore (GAP-20)
        self.backups.runner = self.runner
        self.backups.platform = self
        self.housekeeping.backups = self.backups
        from qeip.backend_watch import BackendWatch          # GAP-107: the model backends, looked at on a timer
        self.backend_watch = BackendWatch(self)

        def every_check():
            self.housekeeping.daily()
            self.backend_watch.tick()
            self.e2e.keep_finished_runs()        # NEW-262: finished runs counted by the platform, not by a read
            self.learning_measure.tick()
            self.e2e.manual_notices()            # a run waiting for steps done by hand says so
        self.scheduler = Scheduler(self.settings, self.submit, self.store, daily=every_check)
        self.port = self.settings.get("server.port")
        self.first_clean(background=start_threads)
        try:                                         # GAP-98: folders from another machine are said at start
            from qeip import path_check
            gone = path_check.missing(self)
            if gone:
                self.store.event("paths_missing", f"{len(gone)} folder(s) the settings point at do not exist here: "
                                 + ", ".join(f"{g['kind']} {g['name']}" for g in gone[:10]), severity="warn")
        except Exception:                            # noqa: BLE001 - a check never stops the start
            pass
        lost = self.runner._lost
        if lost:                                     # GAP-95: what the jobs left running wrote is read, in the background
            if start_threads:
                threading.Thread(target=self.runner.read_lost, daemon=True, name="read-lost-jobs").start()
            else:
                self.runner.read_lost()
        if start_threads:
            self.request_counter.start()             # the one flusher of the request counts (request_load.py)
            self.runner.start_remote_watch()         # DEP-02: the finish hooks of jobs a worker ended
        if start_threads and self.edition.get("background", True):
            self.scheduler.start()
            self.warm_catalog()

    def close(self):
        first = getattr(self, "_first_clean", None)
        if first is not None and first is not threading.current_thread():
            first.join(timeout=5)               # the start-up clean-up is let finish, not cut off mid-write
        self.sap_spy.spy(False)
        self.scheduler.stop()
        self.runner.stop()
        self.tasks.close()
        try:
            self.request_counter.stop()         # the flusher ends and what is in memory is written, before the database closes
        except Exception:
            pass
        self.store.close()
