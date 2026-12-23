"""GAP-103: the service templates exist, restart the portal on failure and name no machine."""

import re
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
MACHINE = re.compile(r"[A-Za-z]:[\\/]|/home/|/Users/|/opt/", re.I)


class TestDeployTemplates(unittest.TestCase):

    def test_templates_exist_and_restart_on_failure(self):
        unit = (DEPLOY / "valiqe.service").read_text(encoding="utf-8")
        task = (DEPLOY / "valiqe-task.ps1").read_text(encoding="utf-8")
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("WorkingDirectory=<VALIQE_DIR>", unit)
        self.assertIn("-RestartCount", task)
        self.assertIn("run_platform.py", unit + task)

    def test_templates_hold_no_machine_specific_path(self):
        for name in ("valiqe.service", "valiqe-task.ps1"):
            text = (DEPLOY / name).read_text(encoding="utf-8")
            self.assertIsNone(MACHINE.search(text), name)
            self.assertIn("<VALIQE_DIR>", text)

    def test_admin_guide_explains_them(self):
        guide = (DEPLOY.parent / "docs" / "ADMIN_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("deploy/valiqe.service", guide)
        self.assertIn("deploy/valiqe-task.ps1", guide)
        self.assertIn("deploy/setup.ps1", guide)


class TestSetupScript(unittest.TestCase):
    """deploy/setup.ps1: a new Windows installation in folders the person chooses, on PostgreSQL."""

    def setUp(self):
        self.text = (DEPLOY / "setup.ps1").read_text(encoding="utf-8")

    def test_plain_ascii_for_windows_powershell(self):
        # Windows PowerShell 5.1 reads a file without a byte order mark as the machine's code page
        self.assertEqual([c for c in self.text if ord(c) > 127], [])

    def test_names_no_machine_folder(self):
        self.assertIsNone(re.search(r"(?<![A-Za-z])[A-Za-z]:\\", self.text))
        self.assertNotIn("Vignesh", self.text)
        self.assertIn("Split-Path $PSScriptRoot -Parent", self.text)      # the folders follow the clone

    def test_uses_the_installation_pieces_and_postgresql(self):
        for piece in ("state_home.py", "--init", "create-admin", "requirements-lock-hashes.txt", "--require-hashes",
                      "playwright", "install", "chromium", "QE_DATABASE_URL", "QEIP_HOME",
                      "SELFHEAL_REPO", "QE_POSTGRES_BIN", "valiqe-task.ps1", "-StartScript"):
            self.assertIn(piece, self.text)
        self.assertIn('[string]$DatabaseUrl = "postgresql://', self.text)

    def test_the_extras_come_from_pyproject_and_no_removed_requirements_file_is_named(self):
        self.assertIn('$extras = @("postgres")', self.text)
        self.assertIn('$extras += "robot"', self.text)
        self.assertIn('(".[" + ($extras -join ",") + "]")', self.text)
        for gone in ("requirements.txt", "requirements-robot.txt", "requirements-optional.txt",
                     "requirements-constraints.txt", "requirements-lock.txt"):
            self.assertNotRegex(self.text, r"(?<![\w-])" + re.escape(gone), gone)

    def test_it_installs_every_program_with_winget_unless_told_not_to(self):
        for package in ("Python.Python.3.14", "Git.Git", "OpenJS.NodeJS.LTS", "Ollama.Ollama", "Anthropic.ClaudeCode"):
            self.assertIn(f'"{package}"', self.text)
        self.assertIn('[string]$PostgresPackage = "PostgreSQL.PostgreSQL.', self.text)
        self.assertIn("[switch]$NoInstall", self.text)
        self.assertIn("if ($NoInstall) { return $false }", self.text)
        self.assertIn("Update-SessionPath", self.text)     # a program just installed is found in the same window

    def test_the_models_are_read_from_the_config_not_written_here(self):
        self.assertIn("m.local_model()", self.text)
        self.assertIn("m.embed_model()", self.text)
        self.assertIn("ollama pull $model", self.text)
        for name in ("qwen", "nomic"):
            self.assertNotIn(name, self.text)

    def test_no_password_on_a_command_line(self):
        self.assertIn("Read-Host -AsSecureString", self.text)
        self.assertIn('$env:PGPASSWORD = $password', self.text)
        self.assertIn("Remove-Item Env:QE_DATABASE_URL", self.text)
        self.assertNotRegex(self.text, r"--database-url")
        self.assertIn('Stop-Setup "do not put the password in -DatabaseUrl', self.text)
        # the PostgreSQL installer: the superuser's password in an option file, removed right after, never an argument
        self.assertIn("--optionfile", self.text)
        self.assertNotIn("--superpassword", self.text)
        self.assertIn("Remove-Item -LiteralPath $options", self.text)

    def test_a_used_database_is_refused(self):
        self.assertIn("already holds", self.text)

    def test_the_task_template_takes_the_start_script(self):
        task = (DEPLOY / "valiqe-task.ps1").read_text(encoding="utf-8")
        self.assertIn("[string]$StartScript", task)


class TestNoMachineFolderInTheInstallDocs(unittest.TestCase):
    def test_install_docs_name_no_machine_folder(self):
        root = DEPLOY.parent
        for name in ("README.md", "pyproject.toml", "docs/DEPENDENCIES.md"):
            self.assertNotIn("Vignesh", (root / name).read_text(encoding="utf-8"), name)
        self.assertIn("deploy\\setup.ps1", (root / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
