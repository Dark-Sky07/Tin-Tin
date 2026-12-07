"""Tests for scripts/install.sh — the one-command installer.

These run the real script in a throwaway directory with TINTIN_INSTALL_TEST=1
(which skips systemd/docker/package-manager side effects) so installers stay
honest: quoting in .env, secret generation, idempotent upgrades and uninstall.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "install.sh"

# Shared across the whole test class: the first install populates it, the rest reuse it.
CACHE_DIR = Path(tempfile.mkdtemp(prefix="tintin-pipcache-"))


def tearDownModule():
    shutil.rmtree(CACHE_DIR, ignore_errors=True)


def bash_available() -> bool:
    return shutil.which("bash") is not None


@unittest.skipUnless(bash_available(), "bash required")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tintin-install-")
        self.dir = Path(self.tmp) / "app"
        self.env = {
            **os.environ,
            "TINTIN_INSTALL_TEST": "1",       # skip systemd/docker
            "BOT_TOKEN": "123456:TEST-token",
            "ADMIN_ID": "4242",
        }
        # A class-level dependency cache keeps the suite fast (installing requirements 9x is slow)
        self.env["TINTIN_PIP_CACHE"] = str(CACHE_DIR)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_installer(self, *extra, timeout=600):
        cmd = [
            "bash", str(SCRIPT),
            "--yes", "--skip-packages", "--no-doctor",
            "--dir", str(self.dir),
            "--user", os.environ.get("USER", "root"),
            "--python", str(Path(os.sys.executable)),
            *extra,
        ]
        return subprocess.run(cmd, env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=timeout)

    def test_script_is_executable_and_valid_bash(self):
        self.assertTrue(SCRIPT.exists())
        self.assertTrue(os.access(SCRIPT, os.X_OK), "install.sh must be executable")
        syntax = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_help_lists_core_options(self):
        out = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        for flag in ("--docker", "--uninstall", "--dir", "--public-url", "--yes", "--python"):
            self.assertIn(flag, out.stdout)

    def test_full_install_creates_env_db_and_secrets(self):
        res = self.run_installer()
        self.assertEqual(res.returncode, 0, res.stdout[-3000:] + res.stderr[-3000:])

        env_file = self.dir / ".env"
        self.assertTrue(env_file.exists(), "installer must write .env")
        self.assertEqual(oct(env_file.stat().st_mode)[-3:], "600", ".env must be 0600")

        content = env_file.read_text(encoding="utf-8")
        # A strong secret must always be present, whether generated or reused from a
        # strong environment value (CI exports short ones on purpose).
        secret = re.search(r'(?m)^SECRET_ENCRYPTION_KEY="?([^"\n]+)"?$', content).group(1)
        backup = re.search(r'(?m)^BACKUP_PASSWORD="?([^"\n]+)"?$', content).group(1)
        self.assertGreaterEqual(len(secret), 32, "encryption key must be strong")
        self.assertGreaterEqual(len(backup), 24, "backup password must be strong")
        self.assertNotIn(secret, ("ci-encryption-key", "test-encryption-key"))
        self.assertIn(f"sqlite:///{self.dir}/tintin.db", content)
        # migrations ran
        self.assertTrue((self.dir / "tintin.db").exists(), "database should be migrated")
        # the backup password is also preserved for the operator
        self.assertTrue((self.dir / ".backup-password").exists())

    def test_env_file_is_sourceable_even_with_spaces(self):
        """Regression: BOT_NAME=TinTin VPN used to break `set -a; . .env`."""
        env = {**self.env, "BOT_NAME": "TinTin VPN Bot"}
        cmd = ["bash", str(SCRIPT), "--yes", "--skip-packages", "--no-doctor",
               "--dir", str(self.dir), "--user", os.environ.get("USER", "root"),
               "--python", str(Path(os.sys.executable))]
        res = subprocess.run(cmd, env=env, cwd=self.tmp, capture_output=True, text=True, timeout=600)
        self.assertEqual(res.returncode, 0, res.stdout[-2000:])
        self.assertNotIn("command not found", res.stdout)

        # sourcing the generated file must not emit errors and must keep the value intact
        src = subprocess.run(
            ["bash", "-c", f'set -a; . "{self.dir}/.env"; set +a; printf "%s" "$BOT_NAME"'],
            capture_output=True, text=True,
        )
        self.assertEqual(src.stderr.strip(), "", src.stderr)
        self.assertEqual(src.stdout, "TinTin VPN Bot")

    def test_upgrade_keeps_existing_secrets_and_db(self):
        first = self.run_installer()
        self.assertEqual(first.returncode, 0, first.stdout[-2000:])
        env_file = self.dir / ".env"
        before = env_file.read_text(encoding="utf-8")
        secret_before = re.search(r"(?m)^SECRET_ENCRYPTION_KEY=(.+)$", before).group(1)
        backup_before = re.search(r"(?m)^BACKUP_PASSWORD=(.+)$", before).group(1)
        db_mtime = (self.dir / "tintin.db").stat().st_mtime

        second = self.run_installer()
        self.assertEqual(second.returncode, 0, second.stdout[-2000:])
        after = env_file.read_text(encoding="utf-8")
        self.assertEqual(secret_before, re.search(r"(?m)^SECRET_ENCRYPTION_KEY=(.+)$", after).group(1))
        self.assertEqual(backup_before, re.search(r"(?m)^BACKUP_PASSWORD=(.+)$", after).group(1))
        self.assertEqual((self.dir / "tintin.db").stat().st_mtime, db_mtime,
                         "upgrade must not wipe or replace the database")

    def test_public_url_is_recorded_when_given(self):
        res = self.run_installer("--public-url", "https://bot.example.com")
        self.assertEqual(res.returncode, 0, res.stdout[-2000:])
        content = (self.dir / ".env").read_text(encoding="utf-8")
        self.assertRegex(content, r"(?m)^PUBLIC_BASE_URL=https://bot\.example\.com$")

    def test_uninstall_without_purge_keeps_data(self):
        self.assertEqual(self.run_installer().returncode, 0)
        unins = subprocess.run(
            ["bash", str(SCRIPT), "--uninstall", "--dir", str(self.dir), "--user",
             os.environ.get("USER", "root")],
            env=self.env, cwd=self.tmp, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(unins.returncode, 0, unins.stdout[-2000:] + unins.stderr[-2000:])
        self.assertTrue((self.dir / "tintin.db").exists(), "uninstall must keep data without --purge")

    def test_uninstall_purge_removes_install_dir(self):
        self.assertEqual(self.run_installer().returncode, 0)
        unins = subprocess.run(
            ["bash", str(SCRIPT), "--uninstall", "--purge", "--yes",
             "--dir", str(self.dir), "--user", os.environ.get("USER", "root")],
            env=self.env, cwd=self.tmp, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(unins.returncode, 0, unins.stdout[-2000:] + unins.stderr[-2000:])
        self.assertFalse(self.dir.exists(), "--purge must delete the install dir")

    def test_never_writes_secrets_into_the_repo(self):
        """The installer must work on a copy in --dir, never on the checkout itself."""
        self.assertFalse((ROOT / ".env").exists(), "repo must stay free of .env")
        self.assertEqual(self.run_installer().returncode, 0)
        self.assertFalse((ROOT / ".env").exists(), "installer wrote .env into the repo")
        self.assertFalse((ROOT / "tintin.db").exists(), "installer wrote a DB into the repo")
        self.assertTrue((self.dir / ".env").exists(), "installer must write .env in --dir")


if __name__ == "__main__":
    unittest.main()
