import re
import unittest
from pathlib import Path

from app.config import settings

ROOT = Path(__file__).resolve().parent.parent


class ReleaseHygieneTests(unittest.TestCase):
    def test_version_matches_changelog_and_readme(self):
        version = settings.VERSION
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## v{version} —", changelog, "CHANGELOG must have a section for the current VERSION")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"v{version}", readme)

    def test_no_sensitive_files_tracked(self):
        import subprocess
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
        bad = [line for line in out.splitlines()
               if re.search(r"(^|/)(\.env|.*\.pem|.*\.key|.*\.db)$", line)]
        self.assertEqual(bad, [])

    def test_release_docs_exist(self):
        for rel in ("LICENSE", "SECURITY.md", "CHANGELOG.md", "docs/RELEASE_TEMPLATE.md",
                    ".github/workflows/ci.yml", "Dockerfile", "docker-compose.yml",
                    "deploy/tintin-bot.service"):
            self.assertTrue((ROOT / rel).exists(), f"missing {rel}")

    def test_ci_workflow_runs_the_test_suite(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("unittest discover", ci)
        self.assertIn("pyflakes", ci)
        self.assertIn("3.12", ci)
        self.assertIn("doctor", ci)

    def test_dockerfile_runs_unprivileged_and_declares_volumes(self):
        df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER tintin", df)
        self.assertIn("VOLUME", df)
        self.assertIn("python", df)
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn(f"tintin-vpn-bot:{settings.VERSION}", compose, "compose image tag must match VERSION")


if __name__ == "__main__":
    unittest.main()
