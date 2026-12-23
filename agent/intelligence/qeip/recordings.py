"""
Recorder (4.3.7): a Record job opens a browser window on the application
(agent/src/page_recorder.py: the recorder's action capture, copied, no
extension). The person signs in themselves if needed and records a flow;
Stop (or closing the window) ends it.

    recording   <scenario>_<time>.recording.json in the application's
                recordings folder (crawl config "recordings", default
                agent/input/Recording): recording_reader.py reads each one
                as a crawler journey - the deep pages to crawl and the
                flow to drive with data
    page scans  one per page opened, into the page scan inbox (4.3.8)
                to compare with the crawl and save
    profile     data/by_project/<project>/recorder_profiles/<app>: the
                window keeps its cookies (a sign-in) between recordings
                (an older data/recorder_profiles/<app>: the project's
                owning the application, SEC-50)

Sessions: data/by_project/<project>/recordings/<id>/ (scans/, stop - the
file that asks the recorder to stop, session.json once the job ended); no
project: data/recordings/<id>/, where the older ones are too (SEC-52). A
session is its job's project's; an older job of no project is the
project's owning its application today (AppRecords.owns).

A recording's detail: its journey step by step (fragile steps: only the
element's place on the page names it), the values it types and what
replaces them (crawl config "journey_values"; emails and phone numbers
are pointed out), the environment variables its secrets come from (set in
the platform's environment or not: jobs get it), whether it reaches only
its start page, the last crawl of its checkpoints (site.json) and the
last try.

A recording made with the application's Recorder that starts on another
site (meta "app" names the application, its first page is on none of its
domains: a back office, a store system) is listed too, with no journey.

Move: move() gives a recording of another site to the application whose
domains it starts on (its meta "app"; the file is kept in the folder, the
previous copy in the backups) with its page scans not saved yet that are
on that application's domains.

Test case: test_case_draft() reads any listed recording as a test case in
the pipeline's format (agent/src/recording_steps.py) - steps, the values
it types as test data, what to review, the secrets it never kept; the
person edits it and saves it as a new test case (TestCases.create).

Try a journey: its steps replayed in a browser the crawler's way, without
crawling (health_check.py with the journey's last checkpoint as the one
page reached through steps), a "journey_try" job; the result says which
checkpoints were reached and the step that broke. Kept in
data/by_project/<project>/recordings/tries/<app>/<journey>.json (an older
data/recordings/tries/<app>: the project's owning the application).

Usage:
    rec = Recordings(paths, apps, settings, store, page_scans)
    session_dir = rec.new_session()
    rec.stop(job); rec.finish_job(job); rec.list("shop", "default")
    rec.detail("shop", "default", "x.recording.json")
    rec.test_case_draft("shop", "default", "x.recording.json")
    tail, folder, plan = rec.prepare_try("shop", "default", "shop_order_creation", crawl_health)
"""

import os
import re
import shutil
import time
import uuid
from pathlib import Path

from qeip import schema
from qeip.commands import load_pipeline_module
from qeip.config import profile_folders, read_json, write_json
from qeip.projects import BY_PROJECT, AppRecords


SAVED_LINE = re.compile(r"^saved (.+\.recording\.json):", re.M)
ENV_REF = re.compile(r"\$\{env:([\w.-]+)\}")
BROKE_AT = re.compile(r"broke at step (\d+)")
# Typed values that look like a person's: pointed out on a recording (a crawl types them at every run).
PERSONAL = (("email", re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")),
            ("phone", re.compile(r"^\+?[\d\s().-]{7,}$")))


class Recordings:
    def __init__(self, paths, apps, settings, store, page_scans):
        self.paths, self.apps, self.settings, self.store = paths, apps, settings, store
        self.page_scans = page_scans
        self.root = paths.data / "recordings"
        self.profiles = paths.data / "recorder_profiles"
        for folder in (self.root, self.profiles):
            folder.mkdir(parents=True, exist_ok=True)
        self.records = AppRecords(paths.data)     # the platform files them by project and application (SEC-50)

    def reader(self):
        return load_pipeline_module(self.paths.src / "recording_reader.py")

    def folder(self, app, env="default"):
        """The application's recordings folder (where recording_reader looks), or None when off."""
        config = self.page_scans.config(app, env)
        return self.reader().recordings_folder(config)

    def steps_reader(self):
        return load_pipeline_module(self.paths.src / "recording_steps.py")

    def _own(self, app, config, folder):
        """[(file, recording, on_site)]: the recordings on the application's domains, and the ones its
        Recorder made on another site (meta "app" is the application)."""
        reader = self.reader()
        on_site = reader.recordings_for(config, folder)
        names = {f.name for f, _ in on_site}
        rows = [(f, r, True) for f, r in on_site]
        for file in sorted(Path(folder).glob(reader.RECORDING_GLOB)) if folder and Path(folder).is_dir() else []:
            if file.name in names:
                continue
            try:
                recording = reader.read_recording(file)
            except (OSError, ValueError):
                continue
            if reader.is_recording(recording) and str((recording.get("meta") or {}).get("app") or "").lower() == app.lower():
                rows.append((file, recording, False))
        return rows

    def belongs_to(self, file, apps):
        """Whether a recording file is one of these applications' (their recordings list shows it): the owner a
        file read checks (SEC-74)."""
        target = Path(file).resolve()
        for app in apps:
            try:
                config = self.page_scans.config(app, "default")
                folder = self.reader().recordings_folder(config)
                if folder and any(f.resolve() == target for f, _r, _s in self._own(app, config, folder)):
                    return True
            except Exception:  # noqa: BLE001 - an application whose config cannot be read owns nothing here
                continue
        return False

    @staticmethod
    def _start_host(recording):
        start = next((e.get("url") for e in sorted(recording.get("events") or [], key=lambda e: e.get("seq") or 0)
                      if e.get("type") == "goto" and e.get("url")), "")
        return re.sub(r"^https?://([^/]+).*$", r"\1", start or "")

    def _site_app(self, app, recording):
        start = next((e.get("url") for e in sorted(recording.get("events") or [], key=lambda e: e.get("seq") or 0)
                      if e.get("type") == "goto" and e.get("url")), "")
        return self.page_scans.site(app, start)["site_app"]

    def move(self, app, env, file, to):
        """The recording (made with app's Recorder on another site) given to `to`, the application its first
        page is on, with its page scans not saved that are on to's domains. Returns {"to", "scans"}."""
        config = self.page_scans.config(app, env)
        folder = self.reader().recordings_folder(config)
        found = next(((f, r, s) for f, r, s in self._own(app, config, folder) if f.name == file), None) if folder else None
        if found is None:
            raise KeyError(file)
        path, recording, on_site = found
        if on_site:
            raise ValueError({"file": f"it starts on {app}'s domains: it is {app}'s"})
        if to not in self.apps.names():
            raise ValueError({"to": f"no application {to}"})
        if self._site_app(app, recording) != to and not self.page_scans.on_hosts(
                next((e.get("url") for e in recording.get("events") or [] if e.get("type") == "goto"), ""),
                self.page_scans.hosts(to)):
            raise ValueError({"to": f"it does not start on {to}'s domains"})
        recording = {**recording, "meta": {**(recording.get("meta") or {}), "app": to}}
        write_json(path, recording, backup_dir=self.paths.backups)
        moved = []
        for item in self.page_scans.list(app, light=True)["items"]:
            if item.get("recording") == file and item.get("status") in ("pending", "failed") \
                    and self.page_scans.on_hosts(item.get("url"), self.page_scans.hosts(to)):
                moved.append(self.page_scans.move(item["id"], to)["id"])
        auto = self.page_scans.save_new(moved)
        self.store.event("recording_moved", f"{file}: {app} -> {to}, {len(moved)} page scans, "
                                            f"{len(auto['saved'])} saved as new pages", app=to)
        return {"to": to, "scans": moved, **auto}

    def test_case_draft(self, app, env, file):
        """The recording as a test case to review: {"test_case", "review", "secrets", "name", "on_site"}."""
        config = self.page_scans.config(app, env)
        folder = self.reader().recordings_folder(config)
        found = next(((f, r, s) for f, r, s in self._own(app, config, folder) if f.name == file), None) if folder else None
        if found is None:
            raise KeyError(file)
        path, recording, on_site = found
        draft = self.steps_reader().test_case_from_recording(recording)
        name = re.sub(r"[^A-Za-z0-9_\-.]+", "_", str(draft.get("scenario") or path.stem.split("_")[0])).strip("_.-")
        return {**draft, "name": name or "recorded_test", "file": file, "on_site": on_site,
                "start_host": self._start_host(recording)}

    def tries_folder(self, app):
        """Where the request's project's tries of the application are written."""
        return self.records.folder("recordings/tries", app) / _safe(app)

    def tried_file(self, app, journey):
        """A journey's last try: the project's own, else the older one when it owns the application."""
        return self.records.file("recordings/tries", f"{_safe(app)}/{journey}.json", app)

    def recorded(self, config):
        """The recordings' journeys named as a crawl names them. config is crawler.load_config's, which
        added them already: read again without those (their names would be taken), the names and
        steps are the crawler's ("Crawl journey" and a try name its pages)."""
        own = {**config, "journeys": [j for j in config.get("journeys") or [] if not (isinstance(j, dict) and j.get("source"))]}
        return self.reader().recorded_journeys(own, selector_of=self.page_scans.crawler().element_selector)

    def max_minutes(self):
        return int(self.settings.get("recorder.max_minutes") or 240)

    def new_session(self, app=None):
        """A recording session's folder, in the request's project's recordings folder (SEC-52)."""
        session = self.records.folder("recordings", app) / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        session.mkdir(parents=True)
        return session

    def session_of(self, job):
        """A record job's session folder when it is one (data/recordings/<id>, or the job's project's
        data/by_project/<project>/recordings/<id>) and the job is the request's project's; else None."""
        params = job.get("params") or {}
        if not params.get("session") or not self.records.owns(job.get("project"), params.get("app")):
            return None
        session = self.paths.resolve(params["session"]).resolve()
        pid = job.get("project")
        homes = [self.root] + ([self.paths.data / BY_PROJECT / pid / "recordings"] if pid else [])
        if not session.is_dir() or session.name == "tries" or session.parent not in [h.resolve() for h in homes]:
            return None
        return session

    def profile(self, app):
        """The application's recorder profile of the request's project (an older one when it owns it)."""
        return self.records.file("recorder_profiles", _safe(app), app)

    def delete_profile(self, app):
        """Deletes the application's recorder profile (its saved sign-in and cookies) of the request's project, so
        the next recording signs in again (NEW-10; before, only retention removed one). KeyError: none;
        ValueError: a queued or running job opens it."""
        folder = Path(self.profile(app))
        if not folder.is_dir():
            raise KeyError(app)
        target = folder.resolve()
        for job in self.store.active_jobs():            # every one, not the newest 500 (NEW-214)
            for value in profile_folders(job.get("command") or []):
                try:
                    if Path(self.paths.resolve(value)).resolve() == target:
                        raise ValueError({"profile": "a recording or scan is using it now: try again when it ends"})
                except OSError:
                    pass
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            raise ValueError({"profile": f"could not remove it ({exc.strerror or exc}): close the browser using it"})
        return True

    # ---------------- a running session ----------------

    def stop(self, job):
        """Asks a running recorder to stop: it flushes the typing in progress and saves."""
        if job.get("kind") != "record" or job.get("status") not in ("RUNNING", "QUEUED"):
            raise ValueError({"job": "not a running recording"})
        session = self.session_of(job)
        if session is None:
            raise ValueError({"job": "the recording has no session folder"})
        (session / "stop").write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
        return True

    def finish_job(self, job):
        """Record job hook: its page scans into the scan inbox, session.json, the job summary."""
        params = job.get("params") or {}
        session = self.paths.resolve(params.get("session") or "")
        log = ""
        if job.get("log_path") and Path(job["log_path"]).exists():
            log = Path(job["log_path"]).read_text(encoding="utf-8", errors="replace")
        saved = SAVED_LINE.findall(log)
        recording = Path(saved[-1].strip()) if saved else None
        listed = read_json(session / "scans" / "scans.json") if session.is_dir() else None
        imported, failed = [], []
        for row in (listed or {}).get("scans") or []:
            folder = session / "scans" / row.get("folder", "")
            if row.get("error") or not (folder / "crawl_report.json").exists():
                failed.append({"url": row.get("url"), "error": row.get("error") or "no scan written"})
                continue
            item = self.page_scans.add_folder(params.get("app"), params.get("env") or "default", row["url"], folder,
                                              origin="recording", recording=recording.name if recording else None,
                                              job=job["id"])
            imported.append(item["id"])
        # A page the application has not got is saved as a new page; the others wait in the inbox.
        auto = self.page_scans.save_new(imported)
        events = actions = None
        if recording and recording.exists():
            data = read_json(recording) or {}
            events = data.get("events") or []
            actions = sum(1 for e in events if e.get("type") not in ("goto", "newTab", "closeTab", "observe", "reload"))
            events = len(events)
        summary = {"recording": self.paths.rel(recording) if recording else None, "events": events, "actions": actions,
                   "page_scans": len(imported), "page_scans_saved": len(auto["saved"]),
                   "page_scans_left": auto["left"], "scans_failed": failed}
        if session.is_dir():
            write_json(session / "session.json", {"job": job["id"], **summary, "scan_items": imported})
        summary["job"] = job["id"]
        self.store.update_job(job["id"], summary=summary)
        self.store.event("recording_saved" if recording else "recording_empty",
                         f"{params.get('scenario')}: {actions if actions is not None else 0} actions, "
                         f"{len(imported)} page scans, {len(auto['saved'])} saved as new pages", app=params.get("app"),
                         severity="info" if recording else "warn", ref={"job": job["id"]})
        return summary

    # ---------------- recordings of an application ----------------

    def list(self, app, env="default"):
        """The application's recordings, each with the crawler journey it gives (recording_reader)."""
        config = self.page_scans.config(app, env)
        reader = self.reader()
        folder = reader.recordings_folder(config)
        if folder is None:
            return {"app": app, "folder": None, "recordings": [],
                    "note": "The crawl config turns recordings off (\"recordings\": false)."}
        journeys = {j.get("source"): j for j in self.recorded(config)}
        crawled = self._crawled_rows(app)
        rows = []
        for file, recording, on_site in self._own(app, config, folder):
            meta = recording.get("meta") or {}
            events = recording.get("events") or []
            journey = journeys.get(file.name)
            facts = self._journey_facts(journey, crawled, app) if journey else {}
            rows.append({
                "file": file.name, "path": self.paths.rel(file).replace("\\", "/"),
                "scenario": meta.get("scenario"), "description": meta.get("description"),
                "recorded_at": meta.get("recordedAt"), "ended_at": meta.get("endedAt"),
                "with": "platform" if meta.get("recordedWith") else "recorder extension",
                "events": len(events),
                "actions": sum(1 for e in events if e.get("type") in ("click", "fill", "select", "press", "check",
                                                                       "uncheck", "drag", "upload", "dblclick")),
                "start_url": next((e.get("url") for e in events if e.get("type") == "goto"), None),
                "on_site": on_site, "start_host": None if on_site else self._start_host(recording),
                "site_app": None if on_site else self._site_app(app, recording),
                "journey": {"name": journey["name"], "steps": sum(1 for s in journey["steps"] if s.get("type")),
                            "checkpoints": [s["crawl"] for s in journey["steps"] if "crawl" in s],
                            "notes": journey.get("notes") or [], **facts} if journey else None,
            })
        rows.sort(key=lambda r: r.get("recorded_at") or "", reverse=True)
        return {"app": app, "folder": self.paths.rel(folder).replace("\\", "/"), "recordings": rows,
                "note": "Each recording on this application's domains is read as a crawler journey: "
                        "Crawl journey crawls its checkpoints (recording_reader.py). A site crawl includes only "
                        "the ones the crawl config's \"recorded_journeys\" names."}

    # ---------------- one recording ----------------

    def detail(self, app, env, file):
        """A recording's journey step by step, the values it types, its secrets, its last crawl and try."""
        config = self.page_scans.config(app, env)
        reader = self.reader()
        folder = reader.recordings_folder(config)
        found = next(((f, r, s) for f, r, s in self._own(app, config, folder) if f.name == file), None) if folder else None
        if found is None:
            raise KeyError(file)
        path, recording, on_site = found
        journey = next((j for j in self.recorded(config) if j.get("source") == file), None) if on_site else None
        meta = recording.get("meta") or {}
        out = {"app": app, "env": env, "file": file, "path": self.paths.rel(path).replace("\\", "/"),
               "scenario": meta.get("scenario"), "description": meta.get("description"),
               "recorded_at": meta.get("recordedAt"), "journey": None,
               "on_site": on_site, "start_host": None if on_site else self._start_host(recording),
               "site_app": None if on_site else self._site_app(app, recording)}
        if not journey:
            return out
        raw = self.apps.raw_config(app)
        replaced = raw.get("journey_values") if isinstance(raw.get("journey_values"), dict) else {}
        steps, values, secrets = [], {}, {}
        for n, step in enumerate(journey["steps"], start=1):
            row = _step_row(n, step)
            steps.append(row)
            value = step.get("value")
            if not isinstance(value, str):
                continue
            for name in ENV_REF.findall(value):
                secrets.setdefault(name, {"name": name, "set": name in os.environ, "steps": []})["steps"].append(n)
            if step.get("type") in ("fill", "select") and value and "${" not in value:
                v = values.setdefault(value, {"value": value, "steps": [], "replaced_by": replaced.get(value),
                                              "looks_like": next((k for k, rx in PERSONAL if rx.match(value)), None)})
                v["steps"].append(n)
        out["journey"] = {"name": journey["name"], "url": journey.get("url"), "steps": steps,
                          "notes": journey.get("notes") or [], "values": list(values.values()),
                          "env_vars": list(secrets.values()),
                          **self._journey_facts(journey, self._crawled_rows(app), app)}
        return schema.mask_deep(out)

    def _journey_facts(self, journey, crawled, app):
        """Fragile steps, environment variables not set, start page only, the last crawl of its checkpoints, the last try."""
        checkpoints = [s["crawl"] for s in journey["steps"] if "crawl" in s]
        pages = journey.get("checkpoint_pages") or {}
        missing = sorted({name for s in journey["steps"] if isinstance(s.get("value"), str)
                          for name in ENV_REF.findall(s["value"]) if name not in os.environ})
        last = {cp: crawled[f"{journey['name']}_{cp}"] for cp in checkpoints if f"{journey['name']}_{cp}" in crawled}
        tried = read_json(self.tried_file(app, journey["name"]), None)
        raw = self.apps.raw_config(app)
        replaced = raw.get("journey_values") if isinstance(raw.get("journey_values"), dict) else {}
        # What a try or a crawl would type as recorded: values that look like a person's, with no replacement.
        personal = sorted({s["value"] for s in journey["steps"] if s.get("type") in ("fill", "select")
                           and isinstance(s.get("value"), str) and "${" not in s["value"] and s["value"] not in replaced
                           and any(rx.match(s["value"]) for _, rx in PERSONAL)})
        return {"fragile_steps": sum(1 for s in journey["steps"] if (s.get("target") or {}).get("fragile")),
                "env_missing": missing, "personal_unreplaced": personal,
                "env_missing_step": next((n for n, s in enumerate(journey["steps"], start=1) if isinstance(s.get("value"), str)
                                          and any(m in missing for m in ENV_REF.findall(s["value"]))), None),
                "start_page_only": bool(pages) and all(v == journey.get("start_page") for v in pages.values()),
                "last_crawl": last, "last_try": tried}

    def _crawled_rows(self, app):
        """{page name: {status, reason, folder}} of the application's crawl (site.json)."""
        rows = read_json(self.paths.crawl_out / app / "site.json", None)
        out = {}
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict) and r.get("page"):
                out[r["page"]] = {"status": r.get("status"), "reason": r.get("reason"), "folder": r.get("folder")}
        return out

    # ---------------- try a journey ----------------

    def prepare_try(self, app, env, journey_name, crawl_health):
        """Writes the plan of a try (the journey's last checkpoint, reached through all its steps)."""
        config = self.page_scans.config(app, env)
        journey = next((j for j in self.recorded(config) if j["name"] == journey_name), None)
        if journey is None:
            raise ValueError({"journey": f"{app} has no recorded journey {journey_name!r}"})
        last = [s["crawl"] for s in journey["steps"] if "crawl" in s][-1]
        plan = crawl_health.base_plan(app, env)
        plan.update(urls=[{"url": journey.get("url") or plan.get("start_url"), "page": f"{journey_name}_{last}",
                           "reach": {"journey_page": f"{journey_name}_{last}"}}], workers=1,
                    checkpoints=[[n, s["crawl"]] for n, s in enumerate(journey["steps"], start=1) if "crawl" in s])
        folder = self.tries_folder(app) / f"{journey_name}-{time.strftime('%Y%m%d-%H%M%S')}"
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "plan.json", plan)
        script = self.paths.platform / "qeip" / "health_check.py"
        return [str(script), str(folder / "plan.json"), str(folder / "results.json")], folder, plan

    def finish_try(self, job):
        """journey_try job hook: the checkpoints reached, the step that broke; kept for the screen."""
        params = job.get("params") or {}
        folder = self.paths.resolve(params.get("folder") or "")
        results = read_json(folder / "results.json", None) if folder.is_dir() else None
        page = ((results or {}).get("pages") or [None])[0]
        steps = params.get("steps") or []
        if not page:
            summary = {"journey": params.get("journey"), "reached": False,
                       "error": ((results or {}).get("setup") or {}).get("error") or "no result written (see the job log)"}
        else:
            error = page.get("error")
            broke = BROKE_AT.search(error or "")
            broke_at = int(broke.group(1)) if broke else None
            checkpoints = [(n, s) for n, s in steps]
            reached = [cp for n, cp in checkpoints if not error or (broke_at is not None and n < broke_at)]
            summary = {"journey": params.get("journey"), "reached": not error, "error": error, "broke_at_step": broke_at,
                       "checkpoints_reached": reached, "checkpoints": [cp for _, cp in checkpoints],
                       "final_url": page.get("final_url"), "seconds": page.get("seconds"),
                       "setup": "error" not in ((results or {}).get("setup") or {"error": 1})}
        summary.update(at=time.time(), job=job["id"])
        write_json(self.tries_folder(params.get("app") or "app") / f"{params.get('journey')}.json", summary)
        self.store.update_job(job["id"], summary=summary)
        self.store.event("journey_tried", f"{params.get('journey')}: " + (
            "every step done" if summary.get("reached") else f"stopped - {summary.get('error')}"),
            app=params.get("app"), severity="info" if summary.get("reached") else "warn", ref={"job": job["id"]})
        return summary


def _safe(app):
    return re.sub(r"[^\w\-.]+", "_", str(app))


def _step_row(n, step):
    """A journey step as the screen lists it."""
    target = step.get("target") or {}
    if "crawl" in step:
        return {"n": n, "kind": "checkpoint", "checkpoint": step["crawl"], "stop": bool(step.get("stop"))}
    if "expect" in step:
        return {"n": n, "kind": "expect", "expect": step["expect"]}
    return {"n": n, "kind": step.get("type"), "target": target.get("css"), "frame": target.get("frame"),
            "fallbacks": target.get("fallbacks") or [], "fragile": bool(target.get("fragile")),
            "value": step.get("value"), "key": step.get("key"), "url": step.get("url"),
            "optional": bool(step.get("optional"))}
