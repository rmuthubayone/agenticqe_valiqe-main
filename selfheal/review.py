"""
Review: the run's report served on this computer, so its buttons work.

    python -m selfheal review <output dir> [--port 8770] [--no-browser]

    GET  /                 the report (written again first, so it is current)
    GET  /<file>           its screenshots
    GET  /api/ping         the page asks whether it is served
    POST /api/accept {id}  the proposal's change made (editors.apply: Robot or files; apply_flow): a backup
                           kept, the suite dry-run checked (a failing check puts it back)
    POST /api/reject {id}  the proposal marked rejected (nothing changed); a flow answer is
                           forgotten, so the next runs do not use it
    POST /api/undo {id}    the accepted change put back
    POST /api/describe {id, text}   the missing step in a person's words, kept in flows.json
                           for the next run (describe.py); empty text: the description removed
    POST /api/fix {id, text}        Run and fix: the description kept, and the failing test run
                           again now (config rerun.command; one at a time): Claude does the
                           described steps when the test reaches the step -> {"job"}
    GET  /api/fix/<job>    the fix run: {"status": running | done, "seconds", "console" (its last
                           lines), "result": {"passed", "fixed", "code", "steps", "error", "log"}}
    POST /api/fix/<job>/accept | /undo   the fix run's code written into the script, or put back

A fix run's results: <output dir>/selfheal/fixes/<time>/ (its log, its own selfheal report).
Only 127.0.0.1 is listened on; every request is checked (localserver.py, SEC-94): the Host is this server's,
an Origin is its own, an API call carries the session's token (X-Selfheal-Token, from the ?token= of the
address opened) and a POST is JSON. Decisions: <output dir>/selfheal/decisions.json.
"""

import collections
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from selfheal import config as settings
from selfheal import localserver
from selfheal import report
from selfheal.records import FIXES, FOLDER
from selfheal.report import DECISIONS

PATCHES = "patches"                 # <output dir>/selfheal/patches: what Accept writes when files are not changed
MAX_TEXT = 2000
CONSOLE_LINES = 40
WILDCARDS = {"*": "[*]", "?": "[?]", "[": "[[]"}


def test_pattern(name):
    """A test name as robot --test takes it: its wildcards matched as themselves."""

    return "".join(WILDCARDS.get(ch, ch) for ch in str(name))


def rerun_env():
    """The fix run's environment: this one, plus the folder holding this selfheal package when it is a checkout
    (not installed), so the run's listener (selfheal.Listener) is found; an installed selfheal adds nothing."""

    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    root = Path(__file__).resolve().parents[1]
    if root.name.lower() not in ("site-packages", "dist-packages"):
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(root), env.get("PYTHONPATH", "")) if p)
    return env


def rerun_command(config, record, output_dir):
    """The command that runs the record's test again (config rerun.command, its placeholders filled in)."""

    suite, test = record.get("suite") or "", record.get("test") or ""
    short = test[len(suite) + 1:] if suite and test.startswith(suite + ".") else test.rsplit(".", 1)[-1]
    listener = "selfheal.Listener;ask=off" + (f";config={config['_file']}" if config.get("_file") else "")
    values = {"python": sys.executable, "listener": listener, "outputdir": str(output_dir),
              "test": test_pattern(short), "suite": record.get("suite_source") or "", "root": record.get("root") or "."}
    command = []
    for part in config["rerun"]["command"]:
        if part == "{test}" and command[-1:] == ["--test"] and (not short or "(suite setup" in test):
            command.pop()                   # a step of a suite setup: the whole suite runs
            continue
        command.append(part.format(**values))
    return command


class Review:
    """The served report: its proposals, and the decisions made on them."""

    def __init__(self, output_dir, config=None):
        self.output_dir = Path(output_dir)
        self.folder = self.output_dir / FOLDER
        self.config = settings.apply_state_dir(settings.merge(settings.DEFAULTS, config)) if config else settings.load()
        self.page = report.write(self.output_dir, self.config)
        self.report = json.loads((self.folder / report.REPORT_JSON).read_text(encoding="utf-8"))
        self.lock = threading.Lock()
        self.fixes = {}                 # job id -> a fix run (fix)
        self.write_override = None      # True: Accept writes the files whatever the settings (a pull request's branch)

    def decisions(self):
        try:
            return json.loads((self.folder / DECISIONS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def decide(self, proposal_id, entry):
        found = self.decisions()
        found[proposal_id] = entry
        (self.folder / DECISIONS).write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")

    def proposal(self, proposal_id):
        return next((p for p in self.report["proposals"] if p["id"] == proposal_id), None)

    def state_dir(self, proposal):
        """The run's state folder (relative to the folder the run started in)."""

        record = next((r for r in self.report["records"] if r["id"] in proposal["records"]), {})
        from selfheal.editors import common
        return common.state_dir_of(self.config, record.get("root"))

    def accept(self, proposal_id, auto=False, write=None):
        """The proposal's change made - or, when the settings do not let selfheal change the tester's files
        (accept.write_files, SELFHEAL_WRITE_FILES), a patch for the tester to apply: nothing is touched.
        auto: by the run itself (config accept.auto), not a person. write: True/False overrides the setting (a
        pull request writes on its own branch)."""

        from selfheal.editors import common

        write = self.write_override if write is None else write
        if (settings.write_files(self.config) if write is None else write):
            return self.accept_into_files(proposal_id, auto)
        with common.patch_only(self.folder / PATCHES):
            return self.accept_into_files(proposal_id, auto, patch=True)

    def accept_into_files(self, proposal_id, auto=False, patch=False):
        from selfheal import editors

        proposal = self.proposal(proposal_id)
        if not proposal or proposal["action"] not in ("locator", "flow") or not proposal.get("editable"):
            return {"ok": False, "message": "this proposal has no change to accept"}
        if (self.decisions().get(proposal_id) or {}).get("decision") == "accepted":
            return {"ok": False, "message": "this change is already accepted: Undo puts it back"}
        if patch and (self.decisions().get(proposal_id) or {}).get("decision") == "patch":
            return {"ok": False, "message": "a patch for this change was written already: apply it, or Reject"}
        try:
            if proposal["action"] == "flow" and (proposal.get("target") or {}).get("bdd"):
                from selfheal.editors import bdd_flow
                change = bdd_flow.apply_bdd(proposal["answer"], self.state_dir(proposal), self.config,
                                            root=proposal["answer"].get("root"), record_id=proposal_id,
                                            target=proposal.get("target"))
            elif proposal["action"] == "flow" and (proposal.get("adapter") or editors.ROBOT) != editors.ROBOT:
                from selfheal.editors import code_flow
                change = code_flow.apply_flow(proposal["answer"], self.state_dir(proposal), self.config,
                                              root=proposal["answer"].get("root"), record_id=proposal_id,
                                              target=proposal.get("target"))
            elif proposal["action"] == "flow":
                from selfheal.editors import robot as robot_editor
                from selfheal.flows import for_library
                change = robot_editor.apply_flow(proposal["answer"], self.state_dir(proposal),
                                                 for_library(self.config, proposal.get("library")),
                                                 suite=proposal.get("suite_source"), record_id=proposal_id)
            else:
                change = editors.apply(proposal.get("adapter") or editors.ROBOT, proposal["target"],
                                       proposal.get("write") or proposal["new"], self.state_dir(proposal),
                                       config=self.config,
                                       suite=proposal.get("suite_source"), root=proposal.get("root"),
                                       record_id=proposal_id)
        except (OSError, ValueError) as error:
            return {"ok": False, "message": str(error)}
        if change["ok"] and patch:
            where = f"{Path(change['file']).name}:{change['line']}"
            patches = change.get("patches") or [change["patch"]]
            self.decide(proposal_id, {"decision": "patch", "where": where, "file": change["file"],
                                      "line": change["line"], "patches": patches,
                                      **({"auto": True} if auto else {})})
            message = f"Patch written, nothing changed: {', '.join(patches)} (apply it to {where})"
        elif change["ok"]:
            where = f"{Path(change['file']).name}:{change['line']}"
            self.decide(proposal_id, {"decision": "accepted", "change": change["id"], "where": where,
                                      "file": change["file"], "line": change["line"], "also": change.get("also") or [],
                                      **({"auto": True} if auto else {})})
            message = f"Accepted: {where} changed"
        else:
            message = change["reason"]
        return {"ok": change["ok"], "message": message, "diff": change["diff"], "dryrun": change["dryrun"],
                "file": change.get("file"), "files": change.get("files") or [change.get("file")]}

    # -------------------------------------------------------- Accept without a person (config accept.auto)

    def auto_reason(self, proposal, tests):
        """None when the run itself may accept this proposal (config accept), else why a person decides it."""

        accept = self.config["accept"]
        if proposal["action"] == "flow":
            if not accept["flows"]:
                return "new steps are a person's to accept (accept.flows is off)"
            if (proposal.get("answer") or {}).get("answer") != "steps":
                return "removing a step is a person's to accept"
        elif proposal["action"] != "locator":
            return "there is no change to accept"
        elif not proposal.get("healed"):
            return "the selector was suggested, not used by the run (mode report)"
        elif accept["layers"] and proposal.get("by") not in accept["layers"]:
            return f"it was found by {proposal.get('by')}, not one of accept.layers ({', '.join(accept['layers'])})"
        if not proposal.get("editable"):
            return proposal.get("why") or "where it is written is not known"
        runs = proposal.get("confirmed") or {}
        if proposal["action"] == "locator" and accept["min_runs"] > 1 and runs.get("failed"):
            return f"a test failed with this change in {runs['failed']} of {runs['runs']} run(s)"
        if proposal["action"] == "locator" and accept["min_runs"] > 1 and runs.get("passed", 0) < accept["min_runs"]:
            return (f"healed the same way with its tests passing in {runs.get('passed', 0)} run(s); "
                    f"accept.min_runs asks for {accept['min_runs']}")
        if accept["require_passed"]:
            old = proposal.get("old")
            used_in = list(proposal["tests"]) + [name for name, result in tests.items()
                                                 if old and old in result["reused"] and name not in proposal["tests"]]
            for name in used_in:
                if name not in tests:
                    return f"the result of '{name}' is not known (a step outside a test: a suite setup)"
                if tests[name]["failed"]:
                    return f"'{name}' failed after the change was used"
        return None

    def auto_accept(self):
        """
        Every proposal the settings allow accepted now (not one a person
        already decided). Returns {"accepted": [...], "left": [...],
        "lines": what to tell the person running the tests}.
        """

        from selfheal.records import read_tests

        tests = read_tests(self.output_dir)
        decided = self.decisions()
        accepted, left = [], []
        for proposal in self.report["proposals"]:
            if proposal["action"] not in ("locator", "flow"):
                continue
            if (decided.get(proposal["id"]) or {}).get("decision") in ("accepted", "rejected", "undone", "patch"):
                continue
            why = self.auto_reason(proposal, tests)
            if why is None:
                result = self.accept(proposal["id"], auto=True)
                if result["ok"]:
                    accepted.append({"id": proposal["id"], "message": result["message"], "file": result.get("file"),
                                     "files": result.get("files"),
                                     "old": proposal.get("old"), "new": proposal.get("new")})
                    continue
                why = result["message"]
            self.decide(proposal["id"], {"decision": "left", "why": why})
            left.append({"id": proposal["id"], "why": why})
        self.page = report.write(self.output_dir, self.config)          # the report shows what was done
        lines = [f"accepted automatically: {a['old']} -> {a['new']} ({a['message'][len('Accepted: '):]})"
                 if a["old"] else f"accepted automatically: {a['message'][len('Accepted: '):]}" for a in accepted]
        if left:
            lines.append(f"{len(left)} change(s) left for a person to review (the report says why)")
        return {"accepted": accepted, "left": left, "lines": lines}

    def reject(self, proposal_id):
        from selfheal.flows import FlowStore

        proposal = self.proposal(proposal_id)
        if not proposal:
            return {"ok": False, "message": "no such proposal"}
        self.decide(proposal_id, {"decision": "rejected"})
        if proposal["action"] == "flow" and FlowStore(self.state_dir(proposal)).remove(proposal["answer"].get("key")):
            return {"ok": True, "message": "Rejected: nothing changed, and the next runs will not do these steps"}
        return {"ok": True, "message": "Rejected: nothing changed"}

    def describe(self, proposal_id, text):
        """The missing step in a person's words, kept for the next run of the test (flows.json: "described")."""

        from selfheal.flows import FlowStore

        proposal = self.proposal(proposal_id)
        spot = (proposal or {}).get("describe")
        if not spot:
            return {"ok": False, "message": "this proposal has no missing step to describe"}
        text = " ".join(str(text or "").split())
        store = FlowStore(self.state_dir(proposal))
        if not text:
            saved = store.get(spot["key"]) or {}
            if saved.get("answer") == "described":
                store.remove(spot["key"])
            self.decide(proposal_id, {"decision": "described", "text": ""})
            return {"ok": True, "message": "Cleared: the next runs fail this step as before"}
        if len(text) > MAX_TEXT:
            return {"ok": False, "message": f"keep the description under {MAX_TEXT} characters"}
        why = self.cannot_describe()
        store.save(spot["key"], {"answer": "described", "text": text, "optional": False, "test": spot["test"],
                                 "source": spot["source"], "line": spot["line"], "page": spot["page"]})
        self.decide(proposal_id, {"decision": "described", "text": text})
        return {"ok": True, "message": "Saved. When the next run of this test reaches the step, Claude does what you "
                                       "described on the live page, selfheal finds each element's locator, and that "
                                       "run's report proposes the code to Accept."
                + (f" Note: {why} - the next run cannot do it until that is fixed." if why else "")}

    def cannot_describe(self):
        """None, or why a described step cannot be done (turned off, no Claude Code)."""

        if not self.config["describe"].get("enabled", True):
            return "describe.enabled is off in the settings"
        from selfheal.describe import Describer
        return Describer(self.config).available()

    # -------------------------------------------------------- Run and fix

    def fix(self, proposal_id, text):
        """
        Run and fix: the description kept, and the failing test run again
        now, so Claude does the described steps when it reaches the step;
        the fix run's code is then shown (fix_state). One at a time.
        """

        proposal = self.proposal(proposal_id)
        spot = (proposal or {}).get("describe")
        if not spot:
            return {"ok": False, "message": "this proposal has no missing step to describe"}
        if not " ".join(str(text or "").split()):
            return {"ok": False, "message": "describe the missing step first"}
        busy = next((job for job in self.fixes.values() if job["status"] == "running"), None)
        if busy:
            return {"ok": False, "message": f"a fix run is going ({busy['test']}): wait for it to end"}
        why = self.cannot_describe()
        if why:
            return {"ok": False, "message": f"Claude cannot do the step: {why}"}
        saved = self.describe(proposal_id, text)
        if not saved["ok"]:
            return saved
        record = next((r for r in self.report["records"] if r["id"] in proposal["records"]), {})
        job_id = time.strftime("%Y%m%d-%H%M%S")
        out = self.folder / FIXES / job_id
        out.mkdir(parents=True, exist_ok=True)
        command = rerun_command(self.config, record, out)
        try:
            process = subprocess.Popen(command, cwd=record.get("root") or None, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                       env=rerun_env())
        except OSError as error:
            return {"ok": False, "message": f"the test could not be started: {error}"}
        job = {"id": job_id, "proposal": proposal_id, "key": spot["key"], "test": spot["test"], "out": out,
               "status": "running", "started": time.time(), "finished": None, "rc": None,
               "lines": collections.deque(maxlen=CONSOLE_LINES), "command": command, "result": None}
        self.fixes[job_id] = job
        threading.Thread(target=self.follow, args=(job, process), daemon=True).start()
        return {"ok": True, "job": job_id, "message": f"Running {spot['test']} again..."}

    def follow(self, job, process):
        """Reads the fix run's console until it ends (stopped after rerun.timeout_s), then its result."""

        timer = threading.Timer(self.config["rerun"]["timeout_s"], process.kill)
        timer.start()
        try:
            for line in process.stdout:
                job["lines"].append(line.rstrip("\n"))
            job["rc"] = process.wait()
        finally:
            timer.cancel()
            process.stdout.close()
        try:
            job["result"] = self.fix_result(job)
        except Exception as error:          # a result that cannot be read is said, not a stuck "running"
            job["result"] = {"fixed": False, "error": f"the fix run's result could not be read: {error}"}
        job["finished"] = time.time()
        job["status"] = "done"

    def fix_result(self, job):
        """What the fix run came to: the test's status, and the code for the step (its own report)."""

        out = job["out"]
        result = {"passed": None, "message": "", "fixed": False, "code": None, "steps": [], "error": None,
                  "log": f"{FIXES}/{job['id']}/log.html" if (out / "log.html").is_file() else None}
        if (out / "output.xml").is_file():
            from robot.api import ExecutionResult
            tests = list(ExecutionResult(str(out / "output.xml")).suite.all_tests)
            if tests:
                result["passed"] = all(t.status == "PASS" for t in tests)
                result["message"] = next((t.message for t in tests if t.status != "PASS"), "")
        if not (out / FOLDER).is_dir():
            result["error"] = "the fix run wrote no selfheal records: " + (
                "the test did not run" if result["passed"] is None else "selfheal's listener was not on")
            return result
        fixed = Review(out, self.config)
        job["review"] = fixed
        proposal = next((p for p in fixed.report["proposals"] if p["action"] == "flow"
                         and (p.get("answer") or {}).get("key") == job["key"]), None)
        if proposal:
            result.update(fixed=True, proposal=proposal["id"], code=proposal.get("code"),
                          steps=proposal["answer"].get("steps") or [], name=proposal["answer"].get("name"),
                          editable=proposal.get("editable"), why=proposal.get("why"))
            return result
        flow = next(((r.get("flow") or {}) for r in fixed.report["records"]
                     if (r.get("flow") or {}).get("key") == job["key"]), {})
        result["steps"] = flow.get("tried") or []
        result["error"] = flow.get("error") or ("the test did not reach the step" if not flow
                                                 else "the step was not fixed")
        return result

    def fix_state(self, job_id):
        job = self.fixes.get(job_id)
        if job is None:
            return {"ok": False, "message": "no such fix run"}
        end = job["finished"] or time.time()
        return {"ok": True, "status": job["status"], "test": job["test"], "seconds": round(end - job["started"]),
                "console": list(job["lines"]), "result": job["result"]}

    def fix_change(self, job_id, kind):
        """The fix run's code accepted into the script, or the accepted change undone."""

        job = self.fixes.get(job_id)
        result = (job or {}).get("result") or {}
        if not job or not result.get("fixed") or "review" not in job:
            return {"ok": False, "message": "this fix run has no code to change"}
        return (job["review"].accept if kind == "accept" else job["review"].undo)(result["proposal"])

    def undo(self, proposal_id):
        from selfheal import editors

        decision = self.decisions().get(proposal_id) or {}
        proposal = self.proposal(proposal_id)
        if decision.get("decision") != "accepted" or not proposal:
            return {"ok": False, "message": "this proposal was not accepted"}
        try:
            for also in reversed(decision.get("also") or []):      # a change of more files (a BDD step and its definition)
                editors.undo(also, self.state_dir(proposal))
            entry = editors.undo(decision["change"], self.state_dir(proposal))
        except (OSError, ValueError) as error:
            return {"ok": False, "message": str(error)}
        self.decide(proposal_id, {"decision": "undone", "change": decision["change"]})
        return {"ok": True, "message": f"Undone: {Path(entry['file']).name} is as it was"}


def auto_accept(output_dir, config):
    """Config accept.auto, at the end of a run: {"accepted", "left", "lines"} (Review.auto_accept); nothing
    when it is off or the run wrote no records."""

    if not config["accept"]["auto"] or not (Path(output_dir) / FOLDER).is_dir():
        return {"accepted": [], "left": [], "lines": []}
    return Review(output_dir, config).auto_accept()


def handler_for(review, token):
    """The review's requests; token: the session's (localserver.py: Host, Origin, token and JSON checked)."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def refuse(self, api, post):
            why = localserver.refused(self, token, api, post)
            if why:
                localserver.drain(self)
                self.send(403, json.dumps({"ok": False, "message": f"refused: {why}"}))
            return bool(why)

        def send(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if self.refuse(path.startswith("/api/"), False):
                return
            if path == "/api/ping":
                return self.send(200, json.dumps({"ok": True}))
            if path.startswith("/api/fix/"):
                return self.send(200, json.dumps(review.fix_state(path.rsplit("/", 1)[-1]), ensure_ascii=False,
                                                 default=str))
            if path in ("/", "/" + report.REPORT_HTML):
                with review.lock:           # written again, so it shows what was decided so far
                    review.page = report.write(review.output_dir, review.config)
                return self.send(200, review.page.read_bytes(), "text/html; charset=utf-8")
            target = (review.folder / path.lstrip("/")).resolve()
            if review.folder.resolve() in target.parents and target.is_file():
                return self.send(200, target.read_bytes(), mimetypes.guess_type(str(target))[0] or "application/octet-stream")
            self.send(404, json.dumps({"ok": False, "message": "not found"}))

        def do_POST(self):
            actions = {"/api/accept": review.accept, "/api/reject": review.reject, "/api/undo": review.undo,
                       "/api/describe": review.describe, "/api/fix": review.fix}
            if self.refuse(True, True):
                return
            parts = self.path.strip("/").split("/")
            fix_change = len(parts) == 4 and parts[:2] == ["api", "fix"] and parts[3] in ("accept", "undo")
            action = actions.get(self.path)
            if action is None and not fix_change:
                return self.send(404, json.dumps({"ok": False, "message": "not found"}))
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self.send(400, json.dumps({"ok": False, "message": "not JSON"}))
            with review.lock:
                if fix_change:
                    result = review.fix_change(parts[2], parts[3])
                elif self.path in ("/api/describe", "/api/fix"):
                    result = action(str(body.get("id") or ""), body.get("text"))
                else:
                    result = action(str(body.get("id") or ""))
            self.send(200, json.dumps(result))

    return Handler


def serve(output_dir, port=8770, open_browser=True, config=None):
    review = Review(output_dir, config)
    token = localserver.new_token()                         # only in the address opened / printed (SEC-94)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(review, token))
    except OSError:                                         # the port is taken (another review is open): any free one
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(review, token))
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    print(f"selfheal review: {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
