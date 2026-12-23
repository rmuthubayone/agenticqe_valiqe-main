"""
The Audit log's merged view (AUD-A/B/C): audit records, platform events and jobs in one list, newest first.

Chosen and paged by the database (search, person, project, date range, group), so a search reaches every row, not the newest
few hundred. One row per job: the job row carries who, status and link, so the audit record "job_started" and the
event "job_finished" of a job that is shown are folded away (both are still written: the Command Center reads the
first, Insights the second). The groups are decided here, on the server; the screen only shows their names.
The export writes through qeip/csv_out.py, the platform's one CSV writer.
"""

from qeip.db import any_of, at_least, below, condition, none_of, project_is, search, starts_with


# group id -> (name, exact audit actions, audit action prefixes). Platform events and any audit action not named
# in another group are "platform". "jobs" also holds every job row.
GROUPS = {
    "settings": ("Settings and setup",
                 {"config_saved", "notifications_saved", "notification_events_saved", "mail_server_saved",
                  "quota_saved", "quota_lifted", "quota_restored", "deploy_token_made", "deploy_token_removed",
                  "environment_credentials_saved", "maintenance_on", "cleanup", "identity_changed",
                  "app_created", "app_archived", "app_restored", "backup_made", "backup_restored",
                  "backup_uploaded", "backup_downloaded", "project_created", "project_imported",
                  "project_exported", "project_moved_to_workspace", "framework_activated", "framework_added",
                  "framework_removed", "framework_refused", "my_framework_saved", "my_framework_removed",
                  "access_token_made", "access_token_revoked", "access_token_permissions_added",
                  "test_data_saved", "test_data_synced", "audit_exported"}, ()),
    "people": ("People and access",
               {"signed_in", "signed_out", "request_refused", "approval_refused_no_sign_in",
                "run_refused_no_sign_in", "directory_sync_refused", "company_account_linked", "users_migrated",
                "password_changed", "password_reset", "password_reset_asked", "group_created", "group_deleted",
                "role_changed", "role_created", "role_deleted"},
               ("user_", "mfa_")),
    "work": ("Work on tests and pages",
             {"baseline_promoted", "baseline_promotion_requested", "baseline_recorded", "builder_imported",   # baseline_* and result_promoted: written by earlier versions, still read
              "checkpoint_decided", "concrete_step_decided", "exported", "health_finding_known",
              "locator_fix_manual", "locator_fix_reverted", "recorder_profile_deleted", "recording_moved",
              "recording_stopped", "report_written", "result_promoted", "scan_browser_open",
              "supervisor_fix_undone", "test_quarantined", "test_released"},
             ("test_case_", "scenario_", "page_", "sap_")),
    "jobs": ("Jobs",
             {"job_started", "job_cancelled", "schedule_fired", "schedule_skipped", "deploy_hook_called",
              "run_approval_asked", "run_approved", "run_approved_not_started"}, ()),
    "platform": ("Platform events", set(), ()),
}
# Values used before the groups: config = every audit record, job = jobs, event = platform events.
LEGACY = {"config": "audit", "job": "jobs", "event": "platform"}
GROUP_NAMES = {k: v[0] for k, v in GROUPS.items()}
PAGE_MAX = 500


# DEC-17 (NEW-09): failed sign-in rows written before SEC-112 are chained and hold the name that was typed (it may be
# a password typed into the wrong box) as target and actor, and the caller's address in "after". They stay in the
# database untouched (the chain stays valid); every read goes through the database's feed.audit statement, which shows
# them in the form SEC-112 writes (UNKNOWN_NAME, no address), so a filter or a search cannot find a row by the hidden
# name either. New rows have no chain; a matched reset ask names a real account and is not hidden.
UNKNOWN_NAME = "unknown name"   # what a failed sign-in's row says for a name that is no account (SEC-112); auth reads it here


def _audit_in(group):
    """The filter for the audit actions of a group; platform: those no other group names."""
    def one(name):
        _, exact, prefixes = GROUPS[name]
        parts = [{"action": sorted(exact)}] if exact else []
        return parts + [{"action": starts_with(pre)} for pre in prefixes]
    if group != "platform":
        return any_of(*one(group))
    return none_of(*[w for name in GROUPS if name != "platform" for w in one(name)])


def feed(store, *, kind="", q="", project="", actor="", since=None, until=None, limit=50, offset=0):
    """{"rows", "total", "offset", "limit"}: one page of the merged view. kind: a group id (GROUPS), a value of
    LEGACY or "" (everything); since/until: seconds, until exclusive; limit is held to 1..PAGE_MAX. An unknown
    kind raises ValueError."""
    kind = LEGACY.get(kind, kind) or ""
    if kind and kind != "audit" and kind not in GROUPS:
        raise ValueError(f"unknown group: {kind}")
    limit = max(1, min(PAGE_MAX, int(limit)))
    offset = max(0, int(offset))
    def narrow(ts_col, actor_col, extra=None):
        where = [extra] if extra else []
        if project:
            where.append({"project": project_is(project)})
        if actor:
            where.append({actor_col: actor})
        if since is not None:
            where.append({ts_col: at_least(float(since))})
        if until is not None:
            where.append({ts_col: below(float(until))})
        return where

    def text(cols, where):
        if q:
            where.append(any_of(*({c: search(q)} for c in cols)))

    # audit records; a job's "job_started" is folded into its job row
    parts = []
    where = narrow("ts", "actor", _audit_in(kind) if kind in GROUPS else None)
    where.append(condition("feed.audit_job_folded"))
    text(["action", "target", "actor", "before", "after"], where)
    parts.append(("audit", where))
    if kind in ("", "platform") and not actor:       # events name no person; a job's "job_finished" is folded
        where = narrow("ts", "actor")
        where.append(condition("feed.event_job_folded"))
        text(["kind", "app", "message"], where)
        parts.append(("event", where))
    if kind in ("", "jobs"):
        where = narrow("created_at", "started_by")
        text(["kind", "id", "title", "status", "started_by", "app"], where)
        parts.append(("job", where))
    total, rows = store.feed(parts, limit, offset, UNKNOWN_NAME)
    return {"rows": rows, "total": total, "offset": offset, "limit": limit}
