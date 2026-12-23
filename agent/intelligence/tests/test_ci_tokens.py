"""
CI pipelines (GAP-16), over the real server: access tokens a person makes for a project (never more than their own
rights, shown once, kept hashed, with expiry, last-used and revoke, audited), accepted as a bearer token on project
API routes only; waiting for a run's verdict; a run's results as JUnit XML; the deploy webhook started with a token.

Run (agent/intelligence/tests):
    python -m unittest test_ci_tokens -v
"""

import json
import time
import unittest
import xml.etree.ElementTree as ET

import helpers  # noqa: F401  (puts the platform on the path)
from qeip import ci
from test_identity import Server


class TokenTests(Server):
    def setUp(self):
        super().setUp()
        self.add_user("eve", self.runner())
        self.eve = self.chosen_password("eve")
        self.p.submit = lambda kind, req, actor="local", approved=False: ["j-started"]

    def make(self, cookie, **body):
        body = {"name": "nightly", "project": "default", "permissions": ["exec.run", "exec.view"], **body}
        return self.call("/api/access-tokens", "POST", body, cookie=cookie)

    def bearer(self, path, token, method="GET", body=None, **headers):
        """A call as a pipeline makes it: the token, and no page mark (X-Requested-With) or cookie."""
        import urllib.error
        import urllib.request
        data = json.dumps(body).encode() if body is not None else None
        h = {"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if data else {}), **headers}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read()
                return resp.status, text if "xml" in resp.headers.get("Content-Type", "") else json.loads(text or b"{}")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def test_a_token_is_shown_once_kept_hashed_and_starts_a_run_without_a_password(self):
        status, body, _ = self.make(self.eve)
        self.assertEqual(status, 200, body)
        token = body["token"]
        self.assertTrue(token.startswith("vqe_"))
        kept = helpers.raw_all(self.p.store, "SELECT body FROM state_docs WHERE name = 'access_tokens'")[0]["body"]
        self.assertNotIn(token, kept, "only the hash is kept")
        listed = self.call("/api/access-tokens", cookie=self.eve)[1]
        self.assertNotIn(token, json.dumps(listed))
        self.assertNotIn("hash", listed["tokens"][0])
        self.assertEqual(listed["tokens"][0]["last_used"], None)
        self.assertEqual(self.audit("access_token_made")[0]["actor"], "eve")
        # no cookie, no page mark: the pipeline's call
        status, out = self.bearer("/api/run", token, "POST", {"app": "shop"})
        self.assertEqual((status, out), (200, {"jobs": ["j-started"]}))
        self.assertTrue(self.call("/api/access-tokens", cookie=self.eve)[1]["tokens"][0]["last_used"])

    def test_misuse_is_refused(self):
        # more than one's own rights: a runner may not give "Edit test data"
        status, body, _ = self.make(self.eve, permissions=["exec.run", "build.data"])
        self.assertEqual(status, 400)
        self.assertIn("build.data", body["detail"]["permissions"])
        # a project one is not a member of
        status, other, _ = self.call("/api/projects", "POST", {"name": "Other"}, cookie=self.admin)
        self.assertEqual(self.make(self.eve, project=other["id"])[0], 403)
        # a view-only token cannot start a run
        view = self.make(self.eve, permissions=["exec.view"])[1]["token"]
        self.assertEqual(self.bearer("/api/run", view, "POST", {"app": "shop"})[0], 403)
        token = self.make(self.eve)[1]["token"]
        # never one's account, tokens or the platform screens
        self.assertEqual(self.bearer("/api/access-tokens", token, "POST", {"name": "x", "permissions": ["exec.run"]})[0], 403)
        self.assertEqual(self.bearer("/api/account/password", token, "POST", {"current": "x", "password": "y"})[0], 403)
        self.assertEqual(self.bearer("/api/users", token)[0], 403)
        # another project, named in the header or in the address
        self.assertEqual(self.bearer("/api/run", token, "POST", {"app": "shop"}, **{"X-QEIP-Project": other["id"]})[0], 403)
        self.assertEqual(self.bearer(f"/api/projects/{other['id']}/schedules", token)[0], 403)
        # a made-up token: not signed in, also on a write without JSON (GAP-40: 401, the token's own answer)
        self.assertEqual(self.bearer("/api/run", "vqe_made-up", "POST", {"app": "shop"})[0], 401)
        self.assertEqual(self.bearer("/api/jobs", "vqe_made-up")[0], 401)
        self.assertEqual(self.bearer("/api/deploy-hook/default", "vqe_made-up", "POST")[0], 401)
        self.assertEqual(self.bearer("/api/run", "vqe_made-up", "POST")[0], 401)
        self.assertEqual(self.bearer("/api/deploy-hook/default", token, "POST")[0], 200, "a valid one does")

    def test_expired_revoked_and_lost_rights_stop_a_token(self):
        token = self.make(self.eve)[1]["token"]
        tid = self.call("/api/access-tokens", cookie=self.eve)[1]["tokens"][0]["id"]
        self.assertEqual(self.bearer("/api/jobs", token)[0], 200)
        # the owner loses the role: the token loses it too
        status, body, _ = self.call("/api/projects/default/members/eve", "PUT", {"role": "viewer"}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.bearer("/api/run", token, "POST", {"app": "shop"})[0], 403)
        self.call("/api/projects/default/members/eve", "PUT", {"role": self.runner()}, cookie=self.admin)
        # someone else cannot revoke it; its owner can
        self.add_user("bob", self.runner())
        bob = self.chosen_password("bob")
        self.assertEqual(self.call(f"/api/access-tokens/{tid}/revoke", "POST", {}, cookie=bob)[0], 404)
        self.assertEqual(self.call(f"/api/access-tokens/{tid}/revoke", "POST", {}, cookie=self.eve)[0], 200)
        self.assertEqual(self.bearer("/api/jobs", token)[0], 401)
        self.assertEqual(self.audit("access_token_revoked")[0]["actor"], "eve")
        # expired
        token = self.make(self.eve, days=1)[1]["token"]
        data = self.p.store.doc_get("access_tokens")[0]
        for row in data.values():
            row["expires_at"] = time.time() - 1
        self.p.store.doc_put("access_tokens", data)
        self.assertEqual(self.bearer("/api/jobs", token)[0], 401)
        self.assertEqual(self.make(self.eve, days=400)[0], 400, "a year at most")

    def test_wait_for_the_verdict_and_read_junit(self):
        token = self.make(self.eve)[1]["token"]
        from qeip.auth import PROJECT
        mark = PROJECT.set("default")
        try:
            job = self.p.store.create_job("run", app="shop", title="Run shop")
        finally:
            PROJECT.reset(mark)
        status, out = self.bearer(f"/api/jobs/{job}/wait?seconds=0", token)
        self.assertEqual((status, out["done"], out["verdict"]), (200, False, "queued"))
        self.p.store.update_job(job, status="FAILED", summary={"tests": [
            {"test": "login works", "run": "PASS", "seconds": 2.5},
            {"test": "pay <bill>", "run": "FAIL", "seconds": 4},
            {"test": "later", "run": "NOT_RUN"}]})
        status, out = self.bearer(f"/api/jobs/{job}/wait?seconds=30", token)
        self.assertEqual((out["done"], out["verdict"], out["tests"]["failed"], out["tests"]["passed"]),
                         (True, "failed", 1, 1))
        status, xml = self.bearer(f"/api/jobs/{job}/junit", token)
        self.assertEqual(status, 200)
        root = ET.fromstring(xml)
        suite = root.find("testsuite")
        self.assertEqual((suite.get("tests"), suite.get("failures"), suite.get("skipped")), ("3", "1", "1"))
        cases = {c.get("name"): c for c in suite.findall("testcase")}
        self.assertIsNotNone(cases["pay <bill>"].find("failure"))
        self.assertIsNone(cases["login works"].find("failure"))

    def test_a_token_made_before_a_permission_existed_is_marked_and_its_owner_adds_it(self):
        """GAP-42: a token made before VALIQE had "job logs" (exec.logs) is marked on the tokens screen for an owner
        who holds that permission now; the owner adds it to the same token (audited, never beyond their own rights,
        nothing but what was added since); until then the wait and JUnit answers say the logs were left out."""
        self.add_user("tess", "test_engineer")
        tess = self.chosen_password("tess")
        token = self.make(tess)[1]["token"]
        eves = self.make(self.eve)[1]["token"]
        new = self.make(tess, name="made now")[1]["token"]
        made_now = self.call("/api/access-tokens", cookie=tess)[1]["tokens"][0]
        self.assertEqual(made_now["can_add"], [], "made when the permission could be chosen: nothing to mark")
        data = self.p.store.doc_get("access_tokens")[0]
        for row in data.values():
            if row["name"] == "nightly":
                row.pop("catalog")                       # as tokens made before the field (and before SEC-58)
        self.p.store.doc_put("access_tokens", data)
        listed = {t["name"]: t for t in self.call("/api/access-tokens", cookie=tess)[1]["tokens"]}
        old = listed["nightly"]
        # not asb.manage (15 Dec): it was part of asb.scenario, which this token does not hold
        self.assertEqual([c["id"] for c in old["can_add"]], ["exec.logs"])
        self.assertIn("technical logs", old["can_add"][0]["label"])
        self.assertEqual(self.call("/api/access-tokens", cookie=self.eve)[1]["tokens"][0]["can_add"], [],
                         "an owner who does not hold it is offered nothing")
        from qeip.auth import PROJECT
        mark = PROJECT.set("default")
        try:
            job = self.p.store.create_job("run", app="shop", title="Run shop")
        finally:
            PROJECT.reset(mark)
        self.p.store.update_job(job, status="FAILED", summary={"tests": [
            {"test": "pay", "run": "FAIL", "seconds": 1, "failure": {"log_tail": ["stage said: no such field"]}}]})
        out = self.bearer(f"/api/jobs/{job}/wait?seconds=0", token)[1]
        self.assertFalse(out["logs"]["included"])
        self.assertIn("exec.logs", out["logs"]["why"])
        self.assertIn("Access tokens", out["logs"]["why"])
        suite = ET.fromstring(self.bearer(f"/api/jobs/{job}/junit", token)[1]).find("testsuite")
        self.assertIn("left out", suite.find("properties/property[@name='valiqe.logs']").get("value"))
        self.assertIsNone(suite.find("testcase/system-out"))
        # not beyond one's own rights, nothing the token could have had, nobody else's token
        tid = old["id"]
        status, body, _ = self.call(f"/api/access-tokens/{tid}/permissions", "POST", {"permissions": ["exec.triage"]},
                                    cookie=tess)
        self.assertEqual(status, 400, body)
        self.assertEqual(self.call(f"/api/access-tokens/{tid}/permissions", "POST", {"permissions": ["exec.logs"]},
                                   cookie=self.eve)[0], 404)
        eve_tid = self.call("/api/access-tokens", cookie=self.eve)[1]["tokens"][0]["id"]
        data = self.p.store.doc_get("access_tokens")[0]
        data[eve_tid].pop("catalog", None)
        self.p.store.doc_put("access_tokens", data)
        self.assertEqual(self.call(f"/api/access-tokens/{eve_tid}/permissions", "POST",
                                   {"permissions": ["exec.logs"]}, cookie=self.eve)[0], 400, "eve does not hold it")
        status, body, _ = self.call(f"/api/access-tokens/{tid}/permissions", "POST", {"permissions": ["exec.logs"]},
                                    cookie=tess)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["row"]["permissions"], ["exec.logs", "exec.run", "exec.view"])
        entry = self.audit("access_token_permissions_added")[0]
        self.assertEqual((entry["actor"], entry["after"]["added"]), ("tess", ["exec.logs"]))
        self.assertEqual({t["name"]: t for t in self.call("/api/access-tokens", cookie=tess)[1]["tokens"]}
                         ["nightly"]["can_add"], [], "no longer marked")
        out = self.bearer(f"/api/jobs/{job}/wait?seconds=0", token)[1]
        self.assertEqual(out["logs"], {"included": True}, "the same token, now with the logs")
        suite = ET.fromstring(self.bearer(f"/api/jobs/{job}/junit", token)[1]).find("testsuite")
        self.assertIsNone(suite.find("properties"))
        self.assertIn("no such field", suite.find("testcase/system-out").text)
        self.assertFalse(self.bearer(f"/api/jobs/{job}/wait?seconds=0", eves)[1]["logs"]["included"])
        self.assertFalse(self.bearer(f"/api/jobs/{job}/wait?seconds=0", new)[1]["logs"]["included"])

    def test_the_deploy_webhook_takes_an_access_token_that_may_start_runs(self):
        self.p.scheduler.submit = lambda kind, params: ["j7"]
        items = [{"name": "smoke", "kind": "run", "on_deploy": True, "enabled": True}]
        self.assertEqual(self.call("/api/projects/default/schedules", "PUT", {"schedules": items},
                                   cookie=self.admin)[0], 200)
        view = self.make(self.eve, permissions=["exec.view"])[1]["token"]
        self.assertEqual(self.bearer("/api/deploy-hook/default", view, "POST", {})[0], 403, "valid, without the right")
        token = self.make(self.eve)[1]["token"]
        status, out = self.bearer("/api/deploy-hook/default", token, "POST", {})
        self.assertEqual((status, out), (200, {"started": ["smoke"], "jobs": {"smoke": ["j7"]}}))
        self.assertEqual(self.audit("deploy_hook_called")[0]["actor"], "eve (access token nightly)")


    def test_a_pipeline_learns_why_the_deploy_webhook_refused_it(self):
        """GAP-40: a call without a session cookie answers for its token - 401 missing or wrong, 403 valid without
        the right - not the cross-site check's 403; a browser's call (its cookie) keeps the cross-site check."""
        import urllib.error
        import urllib.request
        self.p.scheduler.submit = lambda kind, params: ["j7"]
        items = [{"name": "smoke", "kind": "run", "on_deploy": True, "enabled": True}]
        self.assertEqual(self.call("/api/projects/default/schedules", "PUT", {"schedules": items},
                                   cookie=self.admin)[0], 200)
        hook = self.call("/api/projects/default/schedules/deploy-token", "POST", {}, cookie=self.admin)[1]["new_token"]

        def post(headers):
            req = urllib.request.Request(self.base + "/api/deploy-hook/default", method="POST", headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, json.loads(exc.read() or b"{}")

        # no body, no JSON, no page mark: as a CI step sends it
        self.assertEqual(post({})[0], 401, "no token")
        self.assertEqual(post({"Authorization": "Bearer wrong-hook-token"})[0], 401, "a wrong token")
        view = self.make(self.eve, permissions=["exec.view"])[1]["token"]
        status, body = post({"Authorization": f"Bearer {view}"})
        self.assertEqual(status, 403, body)
        self.assertIn("may not start", body["error"])
        status, other, _ = self.call("/api/projects", "POST", {"name": "Other"}, cookie=self.admin)
        self.assertEqual(post({"Authorization": f"Bearer {hook}"})[0], 200, "the project's own hook token")
        req = urllib.request.Request(self.base + f"/api/deploy-hook/{other['id']}", method="POST",
                                     headers={"Authorization": f"Bearer {hook}"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=30)
        self.assertEqual(caught.exception.code, 403, "another project's valid token: not allowed here")
        caught.exception.close()
        self.assertEqual([r["after"]["started"] for r in self.audit("deploy_hook_called")], [["smoke"]],
                         "only the valid call started anything")
        # a browser's call carries its cookie: another site's page is refused before any token is looked at
        status, body = post({"Cookie": self.admin, "Origin": "http://evil.example.test",
                             "Authorization": f"Bearer {hook}"})
        self.assertEqual(status, 403, body)
        self.assertIn("another site", body["error"])
        status, body = post({"Cookie": self.admin})
        self.assertEqual(status, 403, "a browser's write without JSON or the page mark")

    def test_token_call_from_another_site_by_fetch_metadata_or_referer(self):
        """NEW-33: Sec-Fetch-Site cross-site, and no Origin with a Referer on another site, are refused; a CI call sends none."""
        import urllib.error
        import urllib.request
        self.p.scheduler.submit = lambda kind, params: ["j8"]
        items = [{"name": "smoke", "kind": "run", "on_deploy": True, "enabled": True}]
        self.call("/api/projects/default/schedules", "PUT", {"schedules": items}, cookie=self.admin)
        hook = self.call("/api/projects/default/schedules/deploy-token", "POST", {}, cookie=self.admin)[1]["new_token"]

        def post(headers):
            req = urllib.request.Request(self.base + "/api/deploy-hook/default", method="POST", headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status
            except urllib.error.HTTPError as exc:
                exc.close()
                return exc.code
        auth = {"Authorization": f"Bearer {hook}"}
        self.assertEqual(post({**auth, "Sec-Fetch-Site": "cross-site"}), 403, "Sec-Fetch-Site cross-site")
        self.assertEqual(post({**auth, "Referer": "http://evil.example.test/page"}), 403, "a Referer on another site")
        self.assertEqual(post(auth), 200, "a CI call: no Origin, no Referer")


class VerdictTests(unittest.TestCase):
    def test_verdicts(self):
        job = {"id": "j", "kind": "run", "status": "DONE", "summary": {"tests": [{"test": "a", "run": "PASS"}]}}
        self.assertEqual(ci.verdict(job)["verdict"], "passed")
        self.assertEqual(ci.verdict({**job, "status": "CANCELLED"})["verdict"], "cancelled")
        self.assertEqual(ci.verdict({**job, "summary": {"tests": [{"test": "a", "run": "ERROR"}]}})["verdict"],
                         "failed", "a failed test fails a job that ended DONE")


if __name__ == "__main__":
    unittest.main()
