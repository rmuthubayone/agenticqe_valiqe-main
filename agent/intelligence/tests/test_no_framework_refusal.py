"""
RUL-25: no framework is a default. A project with no framework chosen (none registered, no Framework application) has
its builds and runs refused wherever they start: the Build and Run forms and the Scenario Builder's build (POST
/api/build, /api/run), the scheduler, and a pipeline's access token. A project with one chosen is not refused.

Run (agent/intelligence/tests):
    python -m unittest test_no_framework_refusal -v
"""

import json
import time
import unittest
import urllib.error
import urllib.request

import helpers  # noqa: F401  (puts the platform on the path)
from qeip.store import ALL_PROJECTS
from test_identity import Server

SAYS = "No framework is chosen"


class NoFrameworkChosen(Server):

    def setUp(self):
        super().setUp()
        # a project with no framework application of its own, and no framework registered
        self.p.agent_cfg.save("orchestrator", {"framework": None})
        self.assertEqual(self.p.frameworks.list(), [])

    def refused(self, status, body):
        self.assertEqual(status, 400, body)
        self.assertIn(SAYS, json.dumps(body))
        self.assertIn("Frameworks", json.dumps(body))

    def test_the_build_and_run_forms_and_the_scenario_builders_build_are_refused(self):
        for path in ("/api/build", "/api/run"):
            status, body, _ = self.call(path, "POST", {"tests": "all"}, cookie=self.admin)
            self.refused(status, body)

    def test_a_scheduled_build_is_refused_not_started(self):
        self.p.settings.save_schedules([{"name": "nightly", "kind": "build", "time": "02:00", "enabled": True}])
        (item,) = self.p.settings.schedules(ALL_PROJECTS)
        started = self.p.scheduler.fire(item, time.localtime())
        self.assertIsNone(started, "not started: the schedule fails, and says why")
        self.assertEqual(self.p.store.list_jobs(kind="build"), [])

    def test_a_pipelines_access_token_is_refused(self):
        self.add_user("eve", self.runner())
        eve = self.chosen_password("eve")
        status, body, _ = self.call("/api/access-tokens", "POST", {"name": "ci", "project": "default",
                                    "permissions": ["build.run", "exec.run", "exec.view"]}, cookie=eve)
        self.assertEqual(status, 200, body)
        request = urllib.request.Request(
            self.base + "/api/build", method="POST", data=json.dumps({"tests": "all"}).encode(),
            headers={"Authorization": f"Bearer {body['token']}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status, out = response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            with error:
                status, out = error.code, json.loads(error.read() or b"{}")
        self.refused(status, out)


if __name__ == "__main__":
    unittest.main()
