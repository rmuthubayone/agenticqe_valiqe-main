"""NEW-318: the portal image starts with its own command. The Dockerfile's portal command and docker-compose.yml's
settings are read from the files and run through run_platform.py and the start-up check itself (editions.start), so
the files and the check cannot drift apart again. No container is built or run: the web server is a stand-in that
binds nothing, the data folder a temporary one.

Checks:
    the documented first run: the compose file's create-admin line, then the image's command with the compose
    file's environment, starts (on the container's address, port 8765)
    before the administrator exists the start is refused, naming sign-in
    the image alone, with no proxy named, is refused, saying to name the proxy
    misuse: another container on the compose network is no trusted proxy (its requests are refused and its
    X-Forwarded-For is not believed); the port is published on this machine only; no secret in the compose file
    or the Dockerfile's environment

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_container_start -v
"""
import ipaddress
import io
import json
import os
import re
import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import helpers

import run_platform
from qeip import at_server, config, proxy_mode, web

ROOT = Path(__file__).resolve().parents[3]
SECRET_NAME = re.compile(r"(?i)pass|secret|token|api_?key|credential")


def dockerfile_stage(stage):
    """(environment, command) of a Dockerfile stage: ENV of the stage and the stages it is built FROM, and its CMD."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages, current = {}, None
    for line in text.splitlines():
        found = re.match(r"^FROM\s+(\S+)\s+AS\s+(\w+)", line)
        if found:
            current = stages[found.group(2)] = {"from": found.group(1), "env": {}, "cmd": None}
        elif current is not None and line.startswith("ENV "):
            current["env"].update(dict(part.split("=", 1) for part in shlex.split(line[4:])))
        elif current is not None and line.startswith("CMD "):
            current["cmd"] = json.loads(line[4:])
    env, name = {}, stage
    while name in stages:
        env = {**stages[name]["env"], **env}
        name = stages[name]["from"]
    return env, stages[stage]["cmd"]


def compose():
    import yaml
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def compose_admin_line():
    """The create-admin command the compose file's header gives for the first run (run_platform.py's arguments)."""
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith("#") and "create-admin" in line)
    words = line.lstrip("#").split()
    words = words[words.index("agent/intelligence/run_platform.py") + 1:]
    return re.sub(r"<[^>]+>", "owner", " ".join(words)).split()


class FakeServer:
    """make_server's stand-in: binds nothing, serves nothing."""
    tls = False

    def __init__(self, router, static_dir, host="127.0.0.1", port=8765, mounts=None):
        self.server_address = (host, port)

    def serve_forever(self):
        pass

    def server_close(self):
        pass


class ContainerStart(unittest.TestCase):
    def setUp(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML is not installed")
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        # the machine's own proxy settings left out: only what the files say counts
        left_out = (proxy_mode.BEHIND_ENV, proxy_mode.PROXIES_ENV, "QEIP_TLS_CERT", "QEIP_TLS_KEY", "QE_JOBS_RUN_HERE")
        clean = {k: v for k, v in os.environ.items() if k not in left_out}
        for patcher in (mock.patch.dict(os.environ, clean, clear=True),
                        mock.patch.object(config.Paths, "discover", staticmethod(lambda data_dir=None: self.paths)),
                        mock.patch.object(web, "make_server", FakeServer),
                        mock.patch.object(run_platform, "install_stop_handlers", lambda server: [])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.image_env, command = dockerfile_stage("portal")
        self.assertEqual(command[:2], ["python", "agent/intelligence/run_platform.py"])
        self.arguments = command[2:]
        self.portal = compose()["services"]["portal"]

    def start(self, environment):
        """run_platform.py with the image's arguments in that environment: 0 when it starts, else the refusal."""
        os.environ.update(environment)
        started = []
        real = FakeServer.__init__

        def record(server, *args, **kwargs):
            real(server, *args, **kwargs)
            started.append(server.server_address)
        with mock.patch.object(FakeServer, "__init__", record), mock.patch("sys.stdout", io.StringIO()):
            try:
                return run_platform.main(list(self.arguments)), started
            except SystemExit as stop:
                return str(stop), started

    def create_admin(self):
        with mock.patch("sys.stdin", io.StringIO("a long first password\n")), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(run_platform.main(compose_admin_line() + ["--password-file", "-"]), 0)

    def test_the_documented_first_run_starts_with_the_images_command(self):
        environment = {**self.image_env, **self.portal["environment"]}
        refused, _ = self.start(environment)
        self.assertIn("sign-in", refused, "no administrator yet: the start says so")
        self.create_admin()
        result, started = self.start(environment)
        self.assertEqual(result, 0, result)
        self.assertEqual(started, [("0.0.0.0", 8765)])

    def test_the_image_alone_names_what_is_missing(self):
        self.create_admin()
        refused, started = self.start(self.image_env)
        self.assertIn("name the proxy", refused)
        self.assertEqual(started, [])

    def test_only_the_networks_gateway_is_trusted_and_the_port_stays_on_this_machine(self):
        trusted = self.portal["environment"][proxy_mode.PROXIES_ENV]
        proxy_mode.check_proxies(trusted)                 # an address, and not every address
        network = compose()["networks"][self.portal["networks"][0]]["ipam"]["config"][0]
        self.assertEqual(trusted, network["gateway"], "the gateway alone: Docker's port forwarding")
        subnet = ipaddress.ip_network(network["subnet"])
        other = str(next(ip for ip in subnet.hosts() if str(ip) != trusted))   # another container, the worker
        with mock.patch.dict(os.environ, {proxy_mode.BEHIND_ENV: "1", proxy_mode.PROXIES_ENV: trusted}):
            self.assertTrue(proxy_mode.refuses(SimpleNamespace(client=other, headers={}), trusted))
            self.assertFalse(proxy_mode.refuses(SimpleNamespace(client=trusted, headers={}), trusted))
            spoof = SimpleNamespace(client=other, headers={"X-Forwarded-For": "127.0.0.1"})
            self.assertIsNone(at_server.client_address(spoof, trusted), "a container's X-Forwarded-For")
        for port in self.portal["ports"]:
            self.assertTrue(str(port).startswith("127.0.0.1:"), f"{port}: published beyond this machine")

    def test_no_secret_in_the_compose_file_or_the_images_environment(self):
        for name, service in compose()["services"].items():
            for key, value in (service.get("environment") or {}).items():
                self.assertFalse(SECRET_NAME.search(key) and value, f"{name}: {key} holds a value")
        self.assertFalse([k for k in self.image_env if SECRET_NAME.search(k)])


if __name__ == "__main__":
    unittest.main()
