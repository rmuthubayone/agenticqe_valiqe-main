"""HTTPS for the portal (SEC-18): run_platform serves TLS with a certificate and refuses a network address
without HTTPS and sign-in. The test certificate is made with openssl; skipped where openssl is missing."""

import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

import helpers

import run_platform


@unittest.skipUnless(shutil.which("openssl"), "openssl not found")
class TlsTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.cert, self.key = tmp / "c.pem", tmp / "k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-keyout", str(self.key), "-out", str(self.cert)],
                       check=True, capture_output=True)

    def tearDown(self):
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def build(self, **kw):
        from qeip import config
        real = config.Paths.discover
        config.Paths.discover = staticmethod(lambda data_dir=None: self.paths)
        try:
            return run_platform.build(0, start_threads=False, **kw)
        finally:
            config.Paths.discover = real

    def test_https_with_a_certificate(self):
        platform, server = self.build(cert=self.cert, key=self.key)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            context = ssl.create_default_context(cafile=str(self.cert))
            context.check_hostname = False
            with urllib.request.urlopen(f"https://127.0.0.1:{server.server_address[1]}/api/health",
                                        context=context, timeout=20) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            platform.close()

    def test_a_client_that_never_shakes_hands_does_not_hold_the_server(self):
        """SEC-75: the TLS handshake happens in the connection's own thread, never on accept."""
        import socket
        platform, server = self.build(cert=self.cert, key=self.key)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        silent = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)   # sends nothing
        try:
            context = ssl.create_default_context(cafile=str(self.cert))
            context.check_hostname = False
            with urllib.request.urlopen(f"https://127.0.0.1:{server.server_address[1]}/api/health",
                                        context=context, timeout=8) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            silent.close()
            server.shutdown()
            server.server_close()
            platform.close()

    def test_a_network_address_needs_https_and_sign_in(self):
        with self.assertRaises(SystemExit):
            self.build(host="0.0.0.0")
        with self.assertRaises(SystemExit):
            self.build(host="0.0.0.0", cert=self.cert, key=self.key)     # sign-in is still off


if __name__ == "__main__":
    unittest.main()
