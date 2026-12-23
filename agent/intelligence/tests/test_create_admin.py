"""SEC-113: the first platform administrator made on the command line (run_platform.py create-admin), with the
server stopped, so a shared machine is never open while somebody reaches the page to make one.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_create_admin -v
"""
import contextlib
import io
import json
import sys
import unittest
from unittest import mock

import helpers
import run_platform
from qeip.api import Platform

PASSWORD = "a long secret 1"


class CreateAdmin(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)

    def run_command(self, *argv, ask=None, stdin=None):
        """(exit message or None, printed text)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin or "")):
            try:
                run_platform.create_admin(list(argv) + ["--data", str(self.paths.data)], ask=ask)
            except SystemExit as stop:
                return str(stop.code), out.getvalue()
        return None, out.getvalue()

    def password_file(self, text):
        f = self.paths.repo / "pw.txt"
        f.write_text(text, encoding="utf-8")
        return str(f)

    def users_body(self):
        """The users document's text in the database (ARC-50), "" when there is none."""
        from qeip.store import Store
        store = Store(self.paths.data / "qeip.sqlite")
        try:
            rows = helpers.raw_all(store, "SELECT body FROM state_docs WHERE name = 'users'")
            return rows[0]["body"] if rows else ""
        finally:
            store.close()

    def set_users_body(self, body):
        from qeip.store import Store
        store = Store(self.paths.data / "qeip.sqlite")
        try:
            helpers.raw_exec(store, "UPDATE state_docs SET body = ? WHERE name = 'users'", (body,))
        finally:
            store.close()

    def platform(self):
        p = Platform(self.paths, start_threads=False)
        self.addCleanup(p.close)
        return p

    def test_from_a_file_sign_in_is_on_and_the_password_is_kept_only_as_a_hash(self):
        stop, out = self.run_command("ann", "--password-file", self.password_file(PASSWORD + "\nignored\n"))
        self.assertIsNone(stop, stop)
        self.assertIn("ann created", out)
        self.assertNotIn(PASSWORD, out)
        self.assertNotIn(PASSWORD, self.users_body())
        p = self.platform()
        self.assertTrue(p.auth.get_user("ann")["platform_admin"])
        self.assertFalse(p.auth.get_user("ann")["must_change"])
        p.auth.login("ann", PASSWORD)                       # the first line is the password
        from qeip.auth import AuthError
        with self.assertRaises(AuthError):                  # nothing is open on this machine any more
            p.auth.check("GET", "/api/jobs", {}, None, {}, client="127.0.0.1")
        with self.assertRaises(AuthError):                  # nor a second "first administrator" from the page
            p.auth.check("POST", "/api/users", {}, None, {}, client="127.0.0.1")
        rows = p.store.rows("audit", {"action": "user_created"})
        self.assertEqual([r["actor"] for r in rows], ["command line"])

    def test_asked_without_echo_twice_or_from_standard_input(self):
        with mock.patch("getpass.getpass", side_effect=[PASSWORD, PASSWORD]) as ask:
            self.assertIsNone(self.run_command("ann")[0])
        self.assertEqual(ask.call_count, 2)
        self.assertTrue(self.platform().auth.get_user("ann"))
        with helpers.temp_repo() as self.paths:
            self.assertIsNone(self.run_command("bob", "--password-file", "-", stdin=PASSWORD + "\n")[0])

    def test_wrong_input_is_refused_and_nothing_is_made(self):
        for argv, kwargs, said in (
                (("ann",), {"ask": lambda prompt, typed=iter([PASSWORD, "other"]): next(typed)}, "differ"),
                (("ann", "--password-file", "-"), {"stdin": ""}, "no password"),
                (("ann", "--password-file", "-"), {"stdin": "short\n"}, "at least"),
                (("a b!",), {"ask": lambda prompt: PASSWORD}, "name"),
                (("ann", "--password-file", "C:/no/such/file.txt"), {}, "create-admin stopped")):
            with self.subTest(argv=argv):
                stop, out = self.run_command(*argv, **kwargs)
                self.assertIn(said, stop)
                self.assertFalse(json.loads(self.users_body() or "{}"))

    def test_refused_once_anybody_can_sign_in_or_the_users_file_is_unreadable(self):
        self.assertIsNone(self.run_command("ann", "--password-file", self.password_file(PASSWORD))[0])
        stop, _ = self.run_command("eve", "--password-file", self.password_file(PASSWORD))
        self.assertIn("sign-in is on already", stop)
        self.set_users_body('{"ann": ')
        stop, _ = self.run_command("eve", "--password-file", self.password_file(PASSWORD))
        self.assertIn("sign-in is on already", stop)
        self.assertIn('{"ann": ', self.users_body())

    def test_refused_while_a_portal_uses_the_data_folder(self):
        p = self.platform()
        stop, _ = self.run_command("ann", "--password-file", self.password_file(PASSWORD))
        self.assertIn("another VALIQE portal", stop)
        self.assertFalse(p.auth.has_users())

    def test_main_runs_it_and_the_start_says_how_while_nobody_can_sign_in(self):
        p = self.platform()
        self.assertIn("create-admin", run_platform.no_admin_note(p, "127.0.0.1"))
        p.close()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_platform.main(["create-admin", "ann", "--data", str(self.paths.data),
                                                "--password-file", self.password_file(PASSWORD)]), 0)
        p = self.platform()
        self.assertEqual(run_platform.no_admin_note(p, "127.0.0.1"), "")


if __name__ == "__main__":
    unittest.main()
