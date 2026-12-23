"""The one table of job kinds (ACT-A, FEED-B): the readable word and the screen of each kind of job.

Every screen and message that names a job's kind or links to its job reads this table: the Activity screen and its
filter, the Intelligence feed, the alerts, the chat and email messages, the portal's own menus (the browser gets the
table with the session). A kind the table does not list still shows a readable word and a link that opens a real
screen, so a new kind is never shown as an internal code name or a dead link.
"""

from qeip.links import part

# kind: (the word people read, the screen of its jobs: a job's address is the screen + "/" + the job's id)
KINDS = {
    "crawl": ("Crawl", "#/disc/crawl"),
    "build": ("Build", "#/build/builds"),
    "run": ("Test run", "#/exec/runs"),
    "check": ("Model check", "#/admin/models"),
    "scan": ("Page scan", "#/disc/scan/job"),
    "record": ("Recording", "#/disc/recorder/job"),
    "journey_try": ("Journey try", "#/disc/recorder/job"),
    "scenario": ("Script run", "#/asb/scenario/job"),    # a single-framework script run from before ARC-26 (screen removed)
    "e2e": ("Scenario run", "#/asb/runs/job"),
    "health": ("Health check", "#/disc/health/job"),
    "suite": ("Suite run", "#/exec/suites/job"),
    "concrete": ("Propose concrete steps", "#/build/cases/job"),
    "api_cases": ("API test cases", "#/build/cases/job"),
    "api_build": ("Build API tests", "#/build/cases/job"),
    "learning": ("Measure learning", "#/build/cases/job"),
}
# the kinds of job that are a run of tests: they end as Pass, Fail, Error or Stopped, not Done (qeip/job_result.py)
RESULT_KINDS = ("run", "suite", "e2e", "scenario")
# "a run" (NEW-328): a run of the built tests, whatever runs them - the pipeline (run), the framework's own runner
# (suite: what the Runs form starts in a framework whose family map runs it so, a build's run, a suite run) or a
# script run from before ARC-26 (scenario). The Runs history (/api/jobs?runs=1) and the run history behind Results
# and Reports (run_history.py) read these; a scenario run across frameworks (e2e) has its own screen.
RUN_KINDS = ("run", "suite", "scenario")
# the events that are a job's own result and say more than its "job finished" line (the feed and the alerts show one
# line per job: this event, and the job line only when the job has none). Other events that carry a job id (queued,
# requeued, ingest or KPI failures, fixes put back) are not results.
RESULT_EVENTS = ("page_scanned", "recording_saved", "recording_empty", "crawl_health")

# a kind the table does not list: the screen that lists every kind of job
FALLBACK_ROUTE = "#/cc/activity"


def word(kind):
    """The readable word of a kind; an unlisted one is its code name in plain words ("some_kind" -> "Some kind")."""
    if kind in KINDS:
        return KINDS[kind][0]
    text = str(kind or "job").replace("_", " ").strip() or "job"
    return text[:1].upper() + text[1:]


def route(kind):
    """The screen of a kind's jobs (a job's id follows after a slash), or the fallback screen."""
    return KINDS[kind][1] if kind in KINDS else FALLBACK_ROUTE


def link(kind, job_id):
    """The address of a job: its kind's screen and the id; an unlisted kind opens the fallback screen (no id)."""
    return f"{KINDS[kind][1]}/{part(job_id)}" if kind in KINDS else FALLBACK_ROUTE


def prefix(kind):
    """route + "/" for a message that appends the encoded id itself, or None for an unlisted kind."""
    return KINDS[kind][1] + "/" if kind in KINDS else None


def event_word(kind):
    """The readable word of a feed item's kind: "crawl_finished" -> "Crawl finished", "test_broke" -> "Test broke"."""
    text = str(kind or "")
    if text.endswith("_finished") and len(text) > len("_finished"):
        return f"{word(text[:-len('_finished')])} finished"
    return word(text)


def table():
    """What the browser reads: the listed kinds {kind: {"word", "route"}} and the fallback screen."""
    return {"kinds": {k: {"word": w, "route": r} for k, (w, r) in KINDS.items()}, "fallback": FALLBACK_ROUTE}
