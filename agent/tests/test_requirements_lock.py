"""GAP-86: requirements-lock-hashes.txt pins pyproject.toml's direct requirements and everything they pull in."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent" / "src"))
import third_party_notices  # noqa: E402

LOCK = ROOT / "requirements-lock-hashes.txt"


def pins_in(text):
    found = {}
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*==\s*([^\s#;\\]+)", line)
        if m:
            found[third_party_notices._norm(m.group(1))] = m.group(2)
    return found


def pins(path):
    return pins_in(path.read_text(encoding="utf-8"))


def direct_pins():
    """The exact pins of pyproject.toml's dependencies and robot extra (the floors have no == and are left out)."""
    return pins_in("\n".join(third_party_notices.direct_requirements()))


class Lock(unittest.TestCase):
    def test_every_direct_requirement_is_pinned_in_the_lock_to_the_same_version(self):
        lock = pins(LOCK)
        direct = direct_pins()
        self.assertIn("playwright", direct)
        self.assertIn("robotframework", direct)     # the robot extra is locked too
        for package, version in direct.items():
            self.assertEqual(lock.get(package), version, package)

    def test_the_lock_holds_more_than_the_direct_requirements_and_pins_each_exactly(self):
        lock = pins(LOCK)
        self.assertGreater(len(lock), len(direct_pins()), "the packages the direct ones pull in are locked too")
        heads = [l for l in LOCK.read_text(encoding="utf-8").splitlines()
                 if l.strip() and not l.startswith(("#", " "))]
        self.assertEqual(len(heads), len(lock), "one exact == pin per package, no duplicate")
        for head in heads:
            self.assertRegex(head, r"^[A-Za-z0-9_.-]+==[^\s<>=;]+ \\$", "an exact pin, no range")

    def test_the_generator_writes_pins_for_every_direct_requirement(self):
        text = third_party_notices.lock_text()
        self.assertIn("playwright==", text)
        self.assertNotIn(">=", text)
        self.assertLessEqual(set(direct_pins()), set(pins_in(text)))

    def test_the_delivery_docs_say_deliveries_are_built_from_the_lock_not_a_shared_environment(self):
        docs = " ".join((ROOT / "docs" / "DEPENDENCIES.md").read_text(encoding="utf-8").split())
        self.assertIn("built from the lock", docs)
        self.assertIn("never by copying a shared environment", docs)

    def test_the_hashed_lock_has_a_hash_for_each_package(self):
        text = LOCK.read_text(encoding="utf-8")
        blocks = re.split(r"(?m)^(?=[A-Za-z0-9_.-]+==)", text)[1:]
        for block in blocks:
            self.assertRegex(block, r"--hash=sha256:[0-9a-f]{64}", block.split()[0])
        self.assertIn("--require-hashes", (ROOT / "docs" / "DEPENDENCIES.md").read_text(encoding="utf-8"))

    def test_the_dockerfile_and_the_ci_workflow_install_the_hashed_lock_and_it_meets_the_constraint_floors(self):
        docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        run = [l.strip() for l in docker.splitlines() if l.startswith("RUN pip install")]
        self.assertEqual(run, ["RUN pip install --require-hashes -r requirements-lock-hashes.txt"])
        self.assertIn("COPY requirements-lock-hashes.txt", docker)
        ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("pip install --require-hashes -r requirements-lock-hashes.txt", ci)
        self.assertNotIn("-r requirements.txt", ci)
        lock = pins(LOCK)
        for line in third_party_notices.direct_requirements():
            m = re.match(r"([A-Za-z0-9_.-]+)>=([0-9.]+)", line)
            if m:
                have = tuple(int(x) for x in lock[third_party_notices._norm(m.group(1))].split("."))
                self.assertGreaterEqual(have, tuple(int(x) for x in m.group(2).split(".")), m.group(1))

    def test_the_docs_say_the_notify_extra_installs_nothing_and_selfheal_is_required(self):
        for name in ("README.md", "docs/DEPENDENCIES.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            self.assertIn("install nothing", text, name)
            self.assertIn("pip install -e", text, name)

    def test_the_install_docs_name_pyproject_the_robot_extra_and_the_hashed_lock(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pip install .", readme)
        self.assertIn('".[robot]"', readme)
        self.assertIn("requirements-lock-hashes.txt", readme)


class Licences(unittest.TestCase):
    """GAP-88 / GAP-89: the licence findings and the declaration for VALIQE's own code."""

    def test_no_gpl_package_that_valiqe_imports_or_locks(self):
        copyleft, _ = third_party_notices.licence_findings()
        lock = pins(LOCK)
        for name, _version, licence, imported in copyleft:
            self.assertFalse(imported, f"{name} ({licence}) is imported by VALIQE: record the alternative")
            self.assertNotIn(third_party_notices._norm(name), lock, f"{name} is in the delivery's lock")

    def test_no_gpl_package_is_in_the_lock_a_requirements_file_or_an_extra_and_every_name_has_a_recorded_licence(self):
        self.assertEqual(third_party_notices.delivery_licence_problems(), ([], []))
        licences, accepted = third_party_notices.recorded_licences()
        self.assertEqual(licences["psycopg"], "LGPL-3.0-only")
        self.assertIn("psycopg", accepted)      # the one recorded copyleft name, in an extra only
        self.assertNotIn("psycopg", pins(LOCK))

    def test_a_lock_name_without_a_recorded_licence_and_a_recorded_gpl_one_both_fail(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "requirements-x.txt").write_text("brandnew==1.0\nlibfree==2.0\n", encoding="utf-8")
            (Path(d) / "pyproject.toml").write_text(
                '[project]\nname="x"\n[project.optional-dependencies]\ne = ["gplpkg==0.1"]\n', encoding="utf-8")
            table = ({"libfree": "MIT", "gplpkg": "GPL-3.0-or-later"}, {})   # a package need not be installed here
            self.assertEqual(third_party_notices.delivery_licence_problems(d, table), (["gplpkg"], ["brandnew"]))
            self.assertEqual(third_party_notices.delivery_licence_problems(d, ({"gplpkg": "LGPL-3.0", "brandnew": "x",
                                                                               "libfree": "MIT"}, {"gplpkg": "ok"})), ([], []))

    def test_licences_checked_at_the_source_are_recorded_with_url_and_date_and_leave_the_no_licence_list(self):
        _, undeclared = third_party_notices.licence_findings()
        listed = {third_party_notices._norm(n) for n, _v in undeclared}
        notes = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for name, (licence, url, date) in third_party_notices.SOURCE_CHECKED.items():
            self.assertNotIn(name, listed)
            self.assertIn(f"| {licence} | {url} | {date} |", notes)

    def test_the_import_scan_sees_a_real_import_and_ignores_text(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("import alpha.sub\nfrom beta import x\nx = 'import gamma'\n", encoding="utf-8")
            self.assertEqual(third_party_notices.imported_names(d), {"alpha", "beta"})

    def test_the_notices_list_the_findings_and_the_own_code_is_declared(self):
        notes = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("### GPL / LGPL licences", notes)
        self.assertIn("### Packages with no licence declared", notes)
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(project, r'(?m)^license = "LicenseRef-Proprietary"$')


if __name__ == "__main__":
    unittest.main()
