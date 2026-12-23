"""
Sign-in, users and access (4.7.8) over the real server: off until the first
platform administrator exists, then every API call needs a session; a
person's role in the request's project limits what they may do; the audit
log names who did it.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

import helpers
from qeip import auth as auth_mod
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from unittest import mock

AWAY = {"X-Forwarded-For": "203.0.113.9"}     # forwarded by a proxy nobody named: another computer
RUN = "/api/e2e/scenarios/x/run"               # a request that starts a job


class PortalCase(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None          # no pause after a wrong password in tests
        self.start()

    def start(self):
        self.p = Platform(self.paths, start_threads=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.p.close()

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.stop()
        self._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, cookie=None, project=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        given = headers or {}
        headers = {"Content-Type": "application/json", "X-Requested-With": "test"} if data else {"X-Requested-With": "test"}
        headers.update(given)
        if cookie:
            headers["Cookie"] = cookie
        if project:
            headers[auth_mod.PROJECT_HEADER] = project
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read()), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()), None

    def sign_in(self, name, password):
        status, body, c = self.call("/api/login", "POST", {"name": name, "password": password})
        self.assertEqual(status, 200, body)
        return c.split(";")[0]

    def first_admin(self):
        status, _, set_cookie = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", set_cookie)
        return set_cookie.split(";")[0]

    def add_user(self, admin, name, role, password="first pass 1", project="default"):
        status, body, _ = self.call("/api/users", "POST", {"name": name, "password": password, "project": project,
                                                           "role": role}, cookie=admin)
        self.assertEqual(status, 200, body)
        cookie = self.sign_in(name, password)
        self.assertEqual(self.call("/api/alerts", cookie=cookie)[0], 403, "a temporary password is changed first")
        self.assertEqual(self.call("/api/account/password", "POST", {"current": password, "password": f"{name} own pass"},
                                   cookie=cookie)[0], 200)
        return cookie


class CheckpointRouteTests(PortalCase):
    """GAP-64: a person confirms or rejects a manual checkpoint of a running run: one test per way in."""

    def checkpoint_folder(self, step="approve", record_status="waiting", name=None):
        """A run folder whose checkpoint `step` is as record_status says (waiting, confirmed, timed out...)."""
        from pathlib import Path
        results = Path(self.paths.data) / (name or f"results-{time.time_ns()}")
        (results / f"01 {step}").mkdir(parents=True)
        (results / f"01 {step}" / "checkpoint.json").write_text(
            json.dumps({"step": step, "message": "Release?", "within": 60, "on_timeout": "fail", "asked_at": 1.0,
                        "status": record_status}), encoding="utf-8")
        return results

    def checkpoint_run(self, status="RUNNING", step="approve", record_status="waiting"):
        results = self.checkpoint_folder(step, record_status)
        job = self.p.store.create_job("e2e", title="run", command=["x"], params={"results": str(results)})
        self.p.store.update_job(job, status=status)
        return job, results / f"01 {step}"

    def scenario_project(self):
        from pathlib import Path
        project = Path(self.paths.data) / "scenario-project"
        (project / "Scenarios").mkdir(parents=True)
        (project / "frameworks.json").write_text("{}", encoding="utf-8")
        self.p.settings.save({"scenario.project": str(project)})

    def test_who_may_answer_a_checkpoint_and_when(self):
        self.scenario_project()
        admin = self.first_admin()
        self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        viewer = self.add_user(admin, "vic", "viewer")
        engineer = self.add_user(admin, "ed", "test_engineer")
        other = self.add_user(admin, "tess", "test_engineer", project="team-b")
        job, folder = self.checkpoint_run()
        path = f"/api/e2e/jobs/{job}/checkpoint"
        ask = {"step": "approve", "decision": "confirm"}
        self.assertEqual(self.call(path, "POST", ask)[0], 401, "no session")
        self.assertEqual(self.call(path, "POST", ask, cookie=viewer)[0], 403, "a viewer may not run scenarios")
        status, body, _ = self.call(path, "POST", ask, cookie=other, project="team-b")
        self.assertEqual((status, body["error"]), (403, "that job belongs to another project"))
        from qeip.web import ApiError
        token = auth_mod.PROJECT.set("team-b")          # and the route's own check, should the first one miss it
        try:
            with self.assertRaises(ApiError) as raised:
                self.p.e2e.decide(job, ask)
            self.assertEqual(raised.exception.status, 404)
        finally:
            auth_mod.PROJECT.reset(token)
        self.assertEqual(self.call(path, "POST", ask, cookie=other)[0], 403, "no right in this project")
        self.assertFalse((folder / "decision.json").exists(), "nothing was answered by those")
        self.assertEqual(self.call(path, "POST", {"step": "approve", "decision": "maybe"}, cookie=engineer)[0], 400)
        self.assertEqual(self.call(path, "POST", {"step": "../x", "decision": "confirm"}, cookie=engineer)[0], 409,
                         "only a checkpoint that is waiting takes an answer")
        self.assertEqual(self.call(path, "POST", {**ask, "note": "ok"}, cookie=engineer)[0], 200)
        answer = json.loads((folder / "decision.json").read_text(encoding="utf-8"))
        self.assertEqual((answer["decision"], answer["by"], answer["note"]), ("confirm", "ed", "ok"))
        row = [r for r in self.p.store.rows("audit", {"action": "checkpoint_decided"})]
        self.assertEqual([(r["target"], r["actor"]) for r in row], [(job, "ed")], "audited with who answered")
        status, body, _ = self.call(path, "POST", {"step": "approve", "decision": "reject"}, cookie=admin)
        self.assertEqual(status, 409, "a second answer is refused")
        self.assertEqual(json.loads((folder / "decision.json").read_text(encoding="utf-8"))["decision"], "confirm")
        self.assertEqual(len(self.p.store.rows("audit", {"action": "checkpoint_decided"})), 1)
        done, folder2 = self.checkpoint_run(status="DONE")
        self.assertEqual(self.call(f"/api/e2e/jobs/{done}/checkpoint", "POST", ask, cookie=engineer)[0], 409,
                         "a finished run takes no answer")
        self.assertFalse((folder2 / "decision.json").exists())
        listed = self.call(f"/api/e2e/jobs/{self.checkpoint_run()[0]}/checkpoints", cookie=viewer)[1]
        self.assertEqual([w["step"] for w in listed["waiting"]], ["approve"], "a viewer sees what waits")
        # NEW-325: one that took its time-out outcome takes no answer, nor shows as waiting
        late, folder3 = self.checkpoint_run(record_status="timed out")
        status, body, _ = self.call(f"/api/e2e/jobs/{late}/checkpoint", "POST", ask, cookie=engineer)
        self.assertEqual(status, 409, body)
        self.assertIn("its time is up", body["error"])
        self.assertFalse((folder3 / "decision.json").exists())
        self.assertEqual(self.call(f"/api/e2e/jobs/{late}/checkpoints", cookie=engineer)[1], {"waiting": []})
        # what waits in another project's run is not shown, as it is not answered
        self.assertEqual(self.call(f"/api/e2e/jobs/{late}/checkpoints", cookie=other, project="team-b")[0], 403)

    def test_a_batch_shows_and_takes_the_checkpoint_of_the_scenario_that_waits(self):
        """NEW-325: a batch's Checkpoint is asked and answered whichever of its scenarios waits (it was read from the
        first scenario's folder only, so the second one's waited for its time-out); a step done by hand of another
        scenario of the batch is listed on its own route, each with its scenario and run folder."""
        self.scenario_project()
        admin = self.first_admin()
        engineer = self.add_user(admin, "ed", "test_engineer")
        first = self.checkpoint_folder(record_status="confirmed", name="One-20300101-100000")    # answered earlier
        (first / "02 pay" / "manual.json").parent.mkdir()
        (first / "02 pay" / "manual.json").write_text(json.dumps({"step": "pay", "steps": [{"id": "pay"}], "values": [],
                                                                   "by": "ed", "within": 60, "asked_at": 2.0,
                                                                   "status": "waiting"}), encoding="utf-8")
        second = self.checkpoint_folder(name="Two-20300101-100500")
        job = self.p.store.create_job("e2e", title="batch", command=["x"], params={
            "results": str(first), "results_all": [str(first), str(second)], "e2e_scenarios": ["One", "Two"]})
        self.p.store.update_job(job, status="RUNNING")
        listed = self.call(f"/api/e2e/jobs/{job}/checkpoints", cookie=engineer)[1]["waiting"]
        self.assertEqual([(w["step"], w["scenario"], w["run"], w["message"], w["on_timeout"]) for w in listed],
                         [("approve", "Two", second.name, "Release?", "fail")])
        manual = self.call(f"/api/e2e/jobs/{job}/manual", cookie=engineer)[1]["waiting"]
        self.assertEqual([(w["step"], w["scenario"], w["run"]) for w in manual], [("pay", "One", first.name)])
        path = f"/api/e2e/jobs/{job}/checkpoint"
        status, _, _ = self.call(path, "POST", {"step": "approve", "decision": "confirm", "run": first.name},
                                 cookie=engineer)
        self.assertEqual(status, 409, "the first scenario's checkpoint has been answered: it takes no second answer")
        self.assertFalse((first / "01 approve" / "decision.json").exists())
        self.assertEqual(self.call(path, "POST", {"step": "approve", "decision": "reject", "note": "not yet"},
                                   cookie=engineer)[0], 200)
        answer = json.loads((second / "01 approve" / "decision.json").read_text(encoding="utf-8"))
        self.assertEqual((answer["decision"], answer["by"], answer["note"]), ("reject", "ed", "not yet"))
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}/checkpoints", cookie=engineer)[1], {"waiting": []})
        self.assertEqual(self.call(path, "POST", {"step": "approve", "decision": "confirm"}, cookie=engineer)[0], 409,
                         "a second answer is refused")
        self.assertEqual(len(self.p.store.rows("audit", {"action": "checkpoint_decided"})), 1)
        # Continue of the batch's step done by hand still reaches its own scenario's folder (the shared run folders)
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}/continue", "POST", {"step": "pay", "run": second.name},
                                   cookie=engineer)[0], 409, "the step waits in the first scenario's run, not this one")
        self.assertEqual(self.call(f"/api/e2e/jobs/{job}/continue", "POST", {"step": "pay"}, cookie=engineer)[0], 200)
        self.assertTrue((first / "02 pay" / "continue.json").exists())


class EraseUserTests(PortalCase):
    """GAP-90: a person's data is erased on request: their account, sessions and the name on their jobs."""

    def test_a_person_is_archived_not_deleted_and_everything_stops_and_stays(self):    # GAP-90
        admin = self.first_admin()
        status, _, _ = self.call("/api/users", "POST", {"name": "vic", "password": "first pass 1", "display": "Vic V",
                                                        "email": "vic@example.test", "role": "viewer",
                                                        "project": "default"}, cookie=admin)
        self.assertEqual(status, 200)
        vic = self.sign_in("vic", "first pass 1")
        engineer = self.add_user(admin, "ed", "test_engineer")
        job = self.p.store.create_job("check", title="t", command=["x"], started_by="vic")
        token, _row = self.p.access_tokens.create("vic", "default", ["exec.view"], "nightly", allowed=["exec.view"])
        self.assertIsNotNone(self.p.auth.token_context(token, "default"))
        link = "reset-link-of-vic"
        self.p.store.doc_update(auth_mod.RESETS_DOC, lambda d: d.update(
            {auth_mod._token_hash(link): {"user": "vic", "expires": time.time() + 600}}), {})
        path = "/api/users/vic/archive"
        self.assertEqual(self.call(path, "POST", {}, cookie=engineer)[0], 403, "not an engineer's")
        self.assertEqual(self.call(path, "POST", {}, cookie=vic)[0], 403, "not their own either")
        self.assertEqual(self.call("/api/users/ann/archive", "POST", {}, cookie=admin)[0], 400, "not oneself")
        self.assertEqual(self.call("/api/users/nobody/archive", "POST", {}, cookie=admin)[0], 404)
        status, body, _ = self.call(path, "POST", {}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertTrue(next(u for u in body["users"] if u["name"] == "vic")["archived"])
        # they cannot get in any way: password, open session, access token, reset link
        self.assertEqual(self.call("/api/login", "POST", {"name": "vic", "password": "first pass 1"})[0], 403)
        self.assertEqual(self.call("/api/alerts", cookie=vic)[0], 401, "their session is gone")
        self.assertIsNone(self.p.auth.token_context(token, "default"), "their access token stops")
        with self.assertRaises(ValueError):
            self.p.auth.reset_password(link, "brand new pass 9")
        self.assertEqual(self.call("/api/projects/default/members/vic", "PUT", {"role": "viewer"}, cookie=admin)[0], 400,
                         "an archived person is not added anywhere")
        # hidden from the list and the pickers by default, shown on request; all their data stays
        self.assertNotIn("vic", [u["name"] for u in self.call("/api/users", cookie=admin)[1]["users"]])
        self.assertIn("vic", [u["name"] for u in self.call("/api/users?archived=1", cookie=admin)[1]["users"]])
        self.assertNotIn("vic", self.call("/api/groups", cookie=admin)[1]["users"])
        text = helpers.raw_all(self.p.store, "SELECT body FROM state_docs WHERE name = 'users'")[0]["body"]
        self.assertIn("vic@example.test", text)
        self.assertEqual(self.p.store.get_job(job)["started_by"], "vic")
        self.assertEqual(self.p.projects.memberships("vic"), {"default": "viewer"})
        row = self.p.store.rows("audit", {"action": "user_archived"})[0]
        self.assertEqual((row["target"], row["actor"]), ("vic", "ann"))
        # the server refuses delete and erase
        for gone in ("delete", "erase"):
            self.assertEqual(self.call(f"/api/users/vic/{gone}", "POST", {"confirm": "vic"}, cookie=admin)[0], 403, gone)
        for name in ("delete_user", "erase_user"):
            self.assertFalse(hasattr(self.p.auth, name), name)
        # restore: they sign in again, with the project they had; audited
        self.assertEqual(self.call("/api/users/vic/restore", "POST", {}, cookie=engineer)[0], 403)
        self.assertEqual(self.call("/api/users/vic/restore", "POST", {}, cookie=admin)[0], 200)
        self.sign_in("vic", "first pass 1")
        self.assertEqual(self.p.projects.memberships("vic"), {"default": "viewer"})
        self.assertEqual(len(self.p.store.rows("audit", {"action": "user_restored"})), 1)
        self.assertTrue(self.p.store.verify_audit()["ok"], "the chain still verifies")

    def test_an_archived_person_gets_no_reset_link_and_no_context(self):    # GAP-90
        admin = self.first_admin()
        self.call("/api/users", "POST", {"name": "vic", "password": "first pass 1", "email": "vic@example.test"}, cookie=admin)
        auth = self.p.auth
        sent = []
        auth.mailer, auth.background, auth.link_base = (lambda to, subject, lines: sent.append(" ".join(lines))), False, (lambda: "http://valiqe.test")
        real = auth.settings.get
        with mock.patch.object(auth.settings, "get", lambda k, *a: True if k == "auth.password_reset" else real(k, *a)):
            auth.request_reset("vic")
            self.assertEqual(len(sent), 1, "a person in good standing gets a link")
            link = sent[-1].split("#/reset/")[1].split()[0]
            auth.archive_user("vic", by="ann")
            auth.request_reset("vic")
            self.assertEqual(len(sent), 1, "an archived person gets none")
            with self.assertRaises(ValueError):
                auth.reset_password(link, "brand new pass 9")
        self.assertIsNone(self.p.auth.context("vic"))



class AuthTests(PortalCase):
    def test_sign_in_roles_and_audit(self):
        status, body, _ = self.call("/api/session")
        self.assertEqual((status, body["auth"]), (200, False), "off until the first administrator")
        self.assertEqual(self.call("/api/jobs")[0], 200)
        self.assertEqual(self.call("/api/users", "POST", {"name": "ann", "password": "short"})[0], 400)

        admin = self.first_admin()
        self.assertEqual(self.call("/api/jobs")[0], 401, "sign-in is on now")
        self.assertEqual(self.call("/api/jobs", cookie=admin)[0], 200)
        user = self.call("/api/session", cookie=admin)[1]["user"]
        self.assertEqual((user["name"], user["platform_admin"], user["project"], user["must_change"]),
                         ("ann", True, "default", False))
        self.assertIn("asb.fields", user["perms"], "a platform administrator may do everything")
        self.assertNotIn("a long secret 1", helpers.raw_all(self.p.store, "SELECT body FROM state_docs WHERE name = 'users'")[0]["body"])

        viewer = self.add_user(admin, "vic", "viewer")
        editor = self.add_user(admin, "ed", "test_engineer")
        self.assertEqual(self.call("/api/login", "POST", {"name": "vic", "password": "wrong one!"})[0], 401)

        self.assertEqual(self.call("/api/alerts", cookie=viewer)[0], 200, "a viewer reads")
        self.assertEqual(self.call("/api/alerts/ack", "POST", {"ids": ["x"]}, cookie=viewer)[0], 403, "but changes nothing")
        self.assertEqual(self.call("/api/alerts/ack", "POST", {"ids": ["x"]}, cookie=editor)[0], 200)
        status, body, _ = self.call("/api/settings", "PUT", {"changes": {"alerts.days": 3}}, cookie=editor)
        self.assertEqual(status, 403, "settings are a platform administrator's")
        self.assertIn("platform administrators", body["error"])
        # GAP-108: the audit copy file is a platform administrator's setting, and its change is audited
        for who, cookie in (("a viewer", viewer), ("an engineer", editor)):
            self.assertEqual(self.call("/api/settings", "PUT", {"changes": {"audit.copy_file": "trail.jsonl"}},
                                       cookie=cookie)[0], 403, who)
        self.assertFalse(self.p.settings.get("audit.copy_file"), "nothing was set")
        status, body, _ = self.call("/api/settings", "PUT", {"changes": {"audit.copy_file": str(self.paths.db)}},
                                    cookie=admin)
        self.assertEqual(status, 400, "the database is refused at save")
        self.assertEqual(self.call("/api/settings", "PUT", {"changes": {"audit.copy_file": "trail.jsonl"}},
                                   cookie=admin)[0], 200)
        saved = [r for r in self.p.store.rows("audit", {"action": "config_saved"})
                 if "trail.jsonl" in str(r["after"])]
        self.assertEqual([r["actor"] for r in saved], ["ann"], "audited, with the administrator's name")
        self.assertTrue((self.paths.data / "trail.jsonl").exists(), "and the copy now fills (relative: data folder)")
        self.call("/api/settings", "PUT", {"changes": {"audit.copy_file": None}}, cookie=admin)
        self.assertEqual(self.call("/api/users", cookie=editor)[0], 403)
        self.assertEqual(self.call("/api/users/ann", "PUT", {"platform_admin": False}, cookie=admin)[0], 400,
                         "the last platform administrator stays one")
        self.assertEqual(self.call("/api/users/ann", "PUT", {"disabled": True}, cookie=admin)[0], 400)

        actors = {r["action"]: r["actor"] for r in self.p.store.rows("audit", limit=80)}
        self.assertEqual(actors["alerts_acknowledged"], "ed", "the audit names the person")
        created = {r["target"]: r["actor"] for r in self.p.store.rows("audit", {"action": "user_created"})}
        self.assertEqual(created, {"ann": "local", "vic": "ann", "ed": "ann"}, "the first administrator is made before anyone signs in")

        self.assertEqual(self.call("/api/logout", "POST", {}, cookie=editor)[0], 200)
        self.assertEqual(self.call("/api/alerts", cookie=editor)[0], 401, "signed out")

        for _ in range(auth_mod.LOCK_AFTER):
            self.call("/api/login", "POST", {"name": "vic", "password": "bad bad bad"})
        self.assertEqual(self.call("/api/login", "POST", {"name": "vic", "password": "vic own pass"})[0], 429,
                         "locked after too many wrong passwords")
        token, _ = self.p.auth.login("vic", "vic own pass", "10.0.0.9")
        self.assertTrue(token, "the same person from another address is not locked out by someone else's tries")
        for i in range(auth_mod.ADDRESS_LOCK_AFTER):
            with self.assertRaises(auth_mod.AuthError):
                self.p.auth.login(f"guess{i}", "x", "10.0.0.66")
        with self.assertRaises(auth_mod.AuthError) as caught:
            self.p.auth.login("vic", "vic own pass", "10.0.0.66")
        self.assertEqual(caught.exception.status, 429, "an address trying many names waits")

    def test_an_old_password_record_is_hashed_again_at_sign_in(self):
        from qeip import identity
        self.first_admin()
        users = self.p.store.doc_get('users', {})[0]
        name = next(iter(users))
        old = identity.LocalProvider._hash("the old one 1", "ab" * 16, identity.OLD_ROUNDS)
        users[name].update({"salt": "ab" * 16, "hash": old})
        users[name].pop("rounds", None)
        self.p.store.doc_put('users', users)
        self.assertTrue(self.p.auth.login(name, "the old one 1")[0])
        record = self.p.store.doc_get('users', {})[0][name]
        self.assertEqual(record["rounds"], identity.ROUNDS)
        self.assertTrue(self.p.auth.login(name, "the old one 1")[0], "still signs in after the re-hash")

    def test_scenario_builder_by_role(self):
        admin = self.first_admin()
        viewer = self.add_user(admin, "vic", "viewer")
        runner = self.add_user(admin, "rex", "executor")
        engineer = self.add_user(admin, "eve", "test_engineer")

        def allowed(status):
            return status not in (401, 403)

        # No scenario project in the temp repo: an allowed call gets 409 / 404 from the builder, never 403.
        self.assertTrue(allowed(self.call("/api/e2e/scenarios", cookie=viewer)[0]))
        self.assertTrue(allowed(self.call("/api/e2e/state", "POST", {"scenario": {}}, cookie=viewer)[0]),
                        "checking the data flow saves nothing: a viewer may")
        self.assertEqual(self.call("/api/e2e/fields", "PUT", {"same fields": []}, cookie=viewer)[0], 403)
        self.assertEqual(self.call("/api/e2e/scenarios/x/run", "POST", {}, cookie=viewer)[0], 403)

        self.assertTrue(allowed(self.call("/api/e2e/scenarios/x/run", "POST", {}, cookie=runner)[0]), "an executor runs")
        self.assertEqual(self.call("/api/e2e/scenarios/x", "PUT", {"name": "x", "steps": []}, cookie=runner)[0], 403,
                         "but saves nothing")

        self.assertTrue(allowed(self.call("/api/e2e/scenarios/x", "PUT", {"name": "x", "steps": []}, cookie=engineer)[0]))
        self.assertEqual(self.call("/api/apps/demo/identities", cookie=engineer)[0], 403,
                         "sign-in identities are a project administrator's")

    def test_custom_role_and_projects(self):
        admin = self.first_admin()
        status, body, _ = self.call("/api/roles", "POST", {"name": "Scenario author",
                                                           "permissions": ["asb.view", "asb.scenario"]}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.call("/api/roles", "POST", {"name": "Scenario author", "permissions": []}, cookie=admin)[0], 400)
        self.assertEqual(self.call("/api/roles/viewer", "PUT", {"permissions": []}, cookie=admin)[0], 400,
                         "a ready-made role stays as it is")
        author = self.add_user(admin, "sam", body["created"])
        self.assertTrue(self.call("/api/e2e/scenarios/x", "PUT", {"name": "x", "steps": []}, cookie=author)[0] not in (401, 403))
        self.assertEqual(self.call("/api/e2e/scenarios/x/run", "POST", {}, cookie=author)[0], 403)
        self.assertEqual(self.call("/api/alerts", cookie=author)[0], 403, "only what the role names")

        self.assertEqual(self.call("/api/roles/scenario_author", "PUT", {"permissions": ["asb.view", "asb.scenario", "asb.run"]},
                                   cookie=admin)[0], 200)
        self.assertTrue(self.call("/api/e2e/scenarios/x/run", "POST", {}, cookie=author)[0] not in (401, 403),
                        "a role's change applies at once")
        self.assertEqual(self.call("/api/roles/scenario_author/delete", "POST", {}, cookie=admin)[0], 400, "held by sam")

        status, team_b, _ = self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        self.assertEqual((status, team_b["id"]), (200, "team-b"))
        self.assertEqual(self.call("/api/e2e/scenarios", cookie=author, project="team-b")[0], 403,
                         "no access to a project they are not in")
        session = self.call("/api/session", cookie=author, project="team-b")[1]["user"]
        self.assertEqual((session["project"], session["denied"]), ("default", "team-b"))
        self.assertEqual([x["id"] for x in self.call("/api/projects", cookie=author)[1]["projects"]], ["default"])

        self.assertEqual(self.call("/api/projects/team-b/members/sam", "PUT", {"role": "viewer"}, cookie=author)[0], 403)
        self.assertEqual(self.call("/api/projects/team-b/members/sam", "PUT", {"role": "viewer"}, cookie=admin)[0], 200)
        self.assertEqual(self.call("/api/e2e/scenarios/x", "PUT", {"name": "x", "steps": []}, cookie=author,
                                   project="team-b")[0], 403, "a viewer in Team B, an author in Default")
        self.assertEqual(self.call("/api/session/project", "POST", {"project": "team-b"}, cookie=author)[0], 200)
        self.assertEqual(self.call("/api/session", cookie=author)[1]["user"]["project"], "team-b",
                         "the session remembers the project chosen")

        boss = self.add_user(admin, "pam", "project_admin", project="team-b")
        self.assertEqual(self.call("/api/projects/team-b/members/sam", "PUT", {"role": "executor"}, cookie=boss)[0], 200,
                         "a project administrator sets roles in their project")
        self.assertEqual(self.call("/api/projects/default/members/sam", "PUT", {"role": "viewer"}, cookie=boss)[0], 403,
                         "but not in another project")

    def test_disable_restart_idle_and_migration(self):
        admin = self.first_admin()
        ed = self.add_user(admin, "ed", "test_engineer")
        self.assertEqual(self.call("/api/users/ed", "PUT", {"disabled": True}, cookie=admin)[0], 200)
        self.assertEqual(self.call("/api/alerts", cookie=ed)[0], 401, "a disabled person's sessions end")
        self.assertEqual(self.call("/api/login", "POST", {"name": "ed", "password": "ed own pass"})[0], 403)
        self.assertEqual(self.call("/api/users/ed", "PUT", {"disabled": False, "password": "reset pass 1"}, cookie=admin)[0], 200)
        ed = self.sign_in("ed", "reset pass 1")
        self.assertEqual(self.call("/api/alerts", cookie=ed)[0], 403, "an administrator's new password is temporary")

        self.stop()
        self.start()
        self.assertEqual(self.call("/api/jobs", cookie=admin)[0], 200, "a restart keeps people signed in")

        self.p.settings.save({"auth.idle_minutes": 1})
        key = auth_mod._token_hash(admin.split("=", 1)[1])
        helpers.raw_exec(self.p.store, "UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (time.time() - 120, key))
        self.assertEqual(self.call("/api/jobs", cookie=admin)[0], 401, "signed out after being idle")

        old = self.p.auth.provider.new_secret("old admin pass")
        self.p.store.doc_put("users", {
            "old": {**old, "role": "admin", "created_at": 1}, "olga": {**old, "role": "editor", "created_at": 1},
            "otto": {**old, "role": "viewer", "created_at": 1}})
        helpers.raw_exec(self.p.store, "DELETE FROM state_docs WHERE name = 'projects'")
        self.stop()
        self.start()
        members = self.p.projects.get("default")["members"]
        self.assertEqual(members, {"old": "project_admin", "olga": "test_engineer", "otto": "viewer"},
                         "the old roles become roles in the Default project")
        self.assertTrue((self.paths.data / "users.json.migrated").exists())
        olga = self.sign_in("olga", "old admin pass")
        self.assertEqual(self.call("/api/alerts/ack", "POST", {"ids": ["x"]}, cookie=olga)[0], 200, "an old editor still edits")
        self.assertEqual(self.call("/api/settings", cookie=olga)[0], 403)
        self.assertEqual(self.call("/api/settings", cookie=self.sign_in("old", "old admin pass"))[0], 200,
                         "an old administrator is a platform administrator")



class SecurityNegatives(PortalCase):
    """TST-11: refusals a person or a page of another site must get."""

    def test_an_expired_session_is_refused_and_dropped(self):
        admin = self.first_admin()
        self.assertEqual(self.call("/api/jobs", cookie=admin)[0], 200)
        key = auth_mod._token_hash(admin.split("=", 1)[1])
        helpers.raw_exec(self.p.store, "UPDATE sessions SET expires = ? WHERE token_hash = ?", (time.time() - 5, key))
        self.assertEqual(self.call("/api/jobs", cookie=admin)[0], 401)
        self.assertEqual(self.call("/api/alerts/ack", "POST", {"ids": ["x"]}, cookie=admin)[0], 401, "a write too")
        self.assertIsNone(self.p.store.session_get(key), "the session is gone, not only refused")

    def test_a_write_from_another_site_or_without_the_page_mark_is_refused(self):
        admin = self.first_admin()
        path, body = "/api/alerts/ack", {"ids": ["x"]}
        self.assertEqual(self.call(path, "POST", body, cookie=admin)[0], 200, "the page's own call works")
        for name, headers in (("a foreign Origin", {"Origin": "http://evil.example"}),
                              ("an Origin of null", {"Origin": "null"}),
                              ("a cross-site fetch", {"Sec-Fetch-Site": "cross-site"}),
                              ("a foreign Referer", {"Referer": "http://evil.example/page"})):
            self.assertEqual(self.call(path, "POST", body, cookie=admin, headers=headers)[0], 403, name)
        # a plain form post: no JSON, no X-Requested-With (what a page of another site can send)
        req = urllib.request.Request(self.base + path, data=b"ids=x", method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Cookie": admin})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(req, timeout=30)
        refused.exception.close()
        self.assertEqual(refused.exception.code, 403)

    def test_a_viewer_cannot_write_through_three_routes(self):
        admin = self.first_admin()
        viewer = self.add_user(admin, "vic", "viewer")
        for method, path, body in (("POST", "/api/users", {"name": "zed", "password": "a long secret 2"}),
                                   ("PUT", "/api/settings", {"values": {}}),
                                   ("PUT", "/api/users/ann", {"disabled": True})):
            self.assertEqual(self.call(path, method, body, cookie=viewer)[0], 403, f"{method} {path}")
        self.assertEqual(self.call("/api/users/ann", cookie=admin)[0] != 404, True)

    def test_a_path_climbing_out_of_the_project_is_refused_on_the_file_route(self):
        admin = self.first_admin()
        for value in ("../../../data/users.json", "..\\..\\data\\users.json", "%2e%2e/%2e%2e/data/users.json",
                      str(self.paths.data / "users.json")):
            status, body, _ = self.call("/api/file?path=" + urllib.parse.quote(value, safe="/%"), cookie=admin)
            self.assertIn(status, (400, 403, 404), f"{value}: {status}")
            self.assertNotIn("password", str(body).lower(), value)


class SignOutEverywhereTests(PortalCase):
    """USR-C: an administrator ends all of a person's sign-ins; a person ends their own."""

    def setup_people(self):
        admin = self.first_admin()
        vic = self.add_user(admin, "vic", "viewer")
        vic2 = self.sign_in("vic", "vic own pass")        # a second browser
        return admin, vic, vic2

    def test_an_administrator_ends_every_session_and_the_list_shows_who_is_signed_in(self):
        admin, vic, vic2 = self.setup_people()
        rows = {u["name"]: u for u in self.call("/api/users", cookie=admin)[1]["users"]}
        self.assertTrue(rows["vic"]["signed_in"])
        self.assertTrue(rows["vic"]["last_active"])
        self.assertEqual(self.call("/api/alerts", cookie=vic)[0], 200)
        status, body, _ = self.call("/api/users/vic/sign-out", "POST", {}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertFalse(next(u for u in body["users"] if u["name"] == "vic")["signed_in"])
        self.assertEqual(self.call("/api/alerts", cookie=vic)[0], 401, "the open page gets the sign-in screen")
        self.assertEqual(self.call("/api/alerts", cookie=vic2)[0], 401)
        self.assertEqual(self.call("/api/alerts", cookie=admin)[0], 200, "the administrator's own session stays")
        self.sign_in("vic", "vic own pass")                 # the account and password are untouched
        row = self.p.store.rows("audit", {"action": "signed_out_everywhere"})[0]
        self.assertEqual((row["actor"], row["target"]), ("ann", "vic"))
        self.assertEqual(json.loads(row["after"]) if isinstance(row["after"], str) else row["after"], {"sessions": 2})

    def test_it_does_not_revoke_access_tokens_and_leaves_password_and_account_alone(self):
        admin, vic, _ = self.setup_people()
        token, _row = self.p.access_tokens.create("vic", "default", ["exec.view"], "nightly", allowed=["exec.view"])
        self.assertEqual(self.call("/api/users/vic/sign-out", "POST", {}, cookie=admin)[0], 200)
        self.assertIsNotNone(self.p.auth.token_context(token, "default"), "a token is revoked on its own")
        user = self.p.auth.get_user("vic")
        self.assertFalse(user["disabled"])

    def test_a_person_ends_their_own_sessions_and_a_password_change_still_works(self):
        admin, vic, vic2 = self.setup_people()
        status, body, _ = self.call("/api/account/sign-out-everywhere", "POST", {}, cookie=vic)
        self.assertEqual((status, body["ended"]), (200, 2))
        self.assertEqual(self.call("/api/alerts", cookie=vic)[0], 401, "this page too")
        self.assertEqual(self.call("/api/alerts", cookie=vic2)[0], 401)
        again = self.sign_in("vic", "vic own pass")
        keep = self.sign_in("vic", "vic own pass")
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "vic own pass", "password": "vic newer pass"},
                                   cookie=keep)[0], 200, "password change keeps working")
        self.assertEqual(self.call("/api/alerts", cookie=again)[0], 401, "and ends the others as before")

    def test_a_disabled_account_and_the_last_administrator(self):
        admin, vic, _ = self.setup_people()
        self.assertEqual(self.call("/api/users/vic", "PUT", {"disabled": True}, cookie=admin)[0], 200)
        self.assertEqual(self.call("/api/users/vic/sign-out", "POST", {}, cookie=admin)[0], 200, "harmless on a disabled person")
        status, body, _ = self.call("/api/account/sign-out-everywhere", "POST", {}, cookie=admin)
        self.assertEqual(status, 200, "the only administrator may end their own sessions")
        self.assertEqual(self.call("/api/alerts", cookie=admin)[0], 401, "their page gets the sign-in screen")
        self.sign_in("ann", "a long secret 1")              # the account is fine: they sign in again

    def test_misuse_is_refused(self):
        admin, vic, _ = self.setup_people()
        self.assertEqual(self.call("/api/users/ann/sign-out", "POST", {}, cookie=vic)[0], 403, "a non-administrator")
        self.assertEqual(self.call("/api/alerts", cookie=admin)[0], 200, "and nothing happened to ann")
        self.assertEqual(self.call("/api/users/nobody/sign-out", "POST", {}, cookie=admin)[0], 404, "a forged user id")
        self.assertEqual(self.call("/api/users/..%2Fann/sign-out", "POST", {}, cookie=admin)[0], 404)
        self.assertEqual(self.call("/api/users/vic/sign-out", "POST", {})[0], 401, "no sign-in")
        self.assertEqual(self.call("/api/account/sign-out-everywhere", "POST", {})[0], 401)
        self.assertEqual(self.call("/api/account/sign-out-everywhere", "POST", {"user": "ann"}, cookie=vic)[0], 200)
        self.assertEqual(self.call("/api/alerts", cookie=admin)[0], 200, "a person's own call never reaches another account")
        self.assertEqual(self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)[0], 200)
        boss = self.add_user(admin, "pam", "project_admin", project="team-b")
        sam = self.add_user(admin, "sam", "viewer", project="team-b")
        self.assertEqual(self.call("/api/users/sam/sign-out", "POST", {}, cookie=boss, project="team-b")[0], 403,
                         "a project administrator does not manage people: the users right is the platform administrator's")
        self.assertEqual(self.call("/api/alerts", cookie=sam)[0], 200)

    def test_last_active_is_written_at_most_every_touch_period(self):
        admin, vic, _ = self.setup_people()
        key = auth_mod._token_hash(vic.split("=", 1)[1])
        self.p.store.session_update(key, last_seen=time.time() - 5)
        before = self.p.store.session_get(key)["last_seen"]
        self.call("/api/alerts", cookie=vic)
        self.assertEqual(self.p.store.session_get(key)["last_seen"], before, "no write inside the touch period")
        self.p.store.session_update(key, last_seen=time.time() - auth_mod.TOUCH_S - 5)
        self.call("/api/alerts", cookie=vic)
        self.assertGreater(self.p.store.session_get(key)["last_seen"], time.time() - 5)

    def test_sign_in_off_refuses_with_a_plain_reason(self):
        status, body, _ = self.call("/api/account/sign-out-everywhere", "POST", {})
        self.assertEqual(status, 409)
        self.assertIn("sign-in is off", body["error"])


class SignInNeverFailsOpen(PortalCase):
    """SEC-67: once on, sign-in stays on whatever happens to the users; while off, only this machine is answered."""

    def test_sign_in_off_answers_this_machine_only(self):
        self.assertEqual(self.call("/api/jobs")[0], 200, "sign-in off on this machine works as before")
        self.assertNotIn(self.call(RUN, "POST", {})[0], (401, 403, 503), "and starts jobs as before")
        status, body, _ = self.call("/api/jobs", headers=AWAY)
        self.assertEqual(status, 403, body)
        self.assertIn("sign-in is off", body["error"])
        self.assertEqual(self.call(RUN, "POST", {}, headers=AWAY)[0], 403, "no job starts from another computer")
        with mock.patch.dict(os.environ, {"QEIP_ALLOWED_HOSTS": "qe.example.test"}):
            port = self.server.server_address[1]
            self.assertEqual(self.call("/api/jobs", headers={"Host": f"qe.example.test:{port}"})[0], 403,
                             "a network name for this server is not this machine")
        self.assertEqual(self.call("/api/users", "POST", {"name": "eve", "password": "a long secret 1"},
                                   headers=AWAY)[0], 403, "the first administrator is not created from elsewhere")
        self.assertFalse(self.p.auth.has_users())
        from qeip.auth import AuthError
        with self.assertRaises(AuthError):
            self.p.auth.check("GET", "/api/jobs", {}, None, {}, client="203.0.113.9")
        self.assertIsNone(self.p.auth.check("GET", "/api/jobs", {}, None, {}, client="127.0.0.1"))
        admin = self.first_admin()
        self.assertEqual(self.call("/api/jobs", cookie=admin, headers=AWAY)[0], 200, "sign-in on: from anywhere")

    def test_the_last_administrator_is_neither_archived_nor_demoted(self):
        admin = self.first_admin()
        self.add_user(admin, "bob", "viewer")
        status, body, _ = self.call("/api/users/ann/archive", "POST", {}, cookie=admin)
        self.assertEqual(status, 400, body)
        status, body, _ = self.call("/api/users/ann", "PUT", {"platform_admin": False}, cookie=admin)
        self.assertEqual(status, 400, body)
        self.call("/api/users/bob/archive", "POST", {}, cookie=admin)
        self.assertTrue(self.p.auth.get_user("bob")["archived"])
        with self.assertRaises(ValueError):
            self.p.auth.archive_user("ann")         # the only user, as directory sync would remove it
        with self.assertRaises(ValueError):
            self.p.auth.update_user("ann", platform_admin=False)
        self.add_user(admin, "cy", "viewer")
        with self.assertRaises(ValueError):
            self.p.auth.archive_user("ann")         # another user, but no other administrator
        self.assertTrue(self.p.auth.get_user("ann")["platform_admin"])

    @staticmethod
    def set_users_body(store, body):
        helpers.raw_exec(store, "UPDATE state_docs SET body = ? WHERE name = 'users'", (body,))

    def lost(self, how):
        admin = self.first_admin()
        self.assertEqual(self.call(RUN, "POST", {}, cookie=admin)[0] in (401, 403, 503), False)
        how(self.p.store)
        for args in (("/api/jobs",), (RUN, "POST", {}), ("/api/settings",)):
            status, body, _ = self.call(*args)
            self.assertEqual(status, 503, (args, body))
            status, body, _ = self.call(*args, cookie=admin)
            self.assertEqual(status, 503, (args, body))
        return admin

    def test_an_emptied_users_list_refuses_everything_but_a_new_first_administrator_here(self):
        self.lost(lambda s: s.doc_put("users", {}))
        self.assertEqual(self.call("/api/users", "POST", {"name": "eve", "password": "a long secret 1"},
                                   headers=AWAY)[0], 503, "not from another computer")
        self.assertEqual(self.call("/api/session")[1]["auth"], False, "the screen offers the first administrator")
        status, _, c = self.call("/api/users", "POST", {"name": "dan", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        self.assertTrue(self.p.auth.get_user("dan")["platform_admin"])
        self.assertEqual(self.call("/api/jobs")[0], 401, "sign-in is on again")
        self.assertEqual(self.call("/api/jobs", cookie=c.split(";")[0])[0], 200)

    def test_a_missing_users_list_refuses(self):
        self.lost(lambda s: helpers.raw_exec(s, "DELETE FROM state_docs WHERE name = 'users'"))
        self.stop()
        self.start()                                 # a restart does not forget sign-in was on
        self.assertEqual(self.call("/api/jobs")[0], 503)
        self.assertEqual(self.call(RUN, "POST", {}, headers=AWAY)[0], 503)

    def test_a_corrupt_or_wrong_users_list_refuses(self):
        self.lost(lambda s: self.set_users_body(s, '{"ann": '))
        status, body, _ = self.call("/api/users", "POST", {"name": "eve", "password": "a long secret 1"})
        self.assertEqual(status, 503, body)
        self.assertIn("cannot be read", body["error"])
        self.set_users_body(self.p.store, "[1]")
        self.assertEqual(self.call("/api/jobs")[0], 503)
        self.set_users_body(self.p.store, "")
        self.stop()
        self.start()                                 # the portal starts and refuses, saying why
        status, body, _ = self.call("/api/session")
        self.assertEqual(status, 503, body)


if __name__ == "__main__":
    unittest.main()
