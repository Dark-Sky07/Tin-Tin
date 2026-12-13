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

    def test_readme_documents_every_gateway(self):
        from app.payments.manager import list_available_gateways
        from tests.helpers import temp_db

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        with temp_db():
            gateways = list_available_gateways()
        self.assertGreaterEqual(len(gateways), 10)
        for gw in gateways:
            self.assertIn(gw["display"], readme, f"README must document gateway {gw['name']}")

    def test_readme_documents_every_panel_family(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for panel in ("marzban", "pasarguard", "3x-ui", "alireza_xui", "phoenix"):
            self.assertIn(panel, readme, f"README must mention panel type {panel}")

    def test_readme_relative_links_exist(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        links = re.findall(r"\]\((?!https?:|#|mailto:)([^)]+)\)", readme)
        self.assertTrue(links, "expected relative links in README")
        tracked = set(__import__("subprocess").run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split())
        for link in links:
            target = link.split("#")[0]
            self.assertTrue(
                (ROOT / target).exists() or target in tracked,
                f"README links to a missing file: {link}",
            )

    def test_readme_table_of_contents_anchors_exist(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        used = set(re.findall(r'href="#([^"]+)"', readme))
        defined = set(re.findall(r'id="([^"]+)"', readme))
        self.assertTrue(used, "README should have an in-page table of contents")
        self.assertEqual(sorted(used - defined), [], "TOC points at missing anchors")

    def test_readme_test_count_matches_changelog(self):
        """The badge, the README command comment and the CHANGELOG must agree."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        badge = re.search(r"tests-(\d+)%20passing", readme)
        self.assertIsNotNone(badge, "README must show a test-count badge")
        count = badge.group(1)
        self.assertIn(f"{count} تست", readme, "README command comment must match its badge")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        current = changelog.split("## v1.1.0")[0]
        persian = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
        self.assertIn(f"{count.translate(persian)} تست", current,
                      "CHANGELOG's current section must state the same test count")


    def test_readme_documents_the_web_panel(self):
        """The panel ships in this release, so the front page must describe it truthfully."""
        from app.web.templates import NAV

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn('id="webpanel"', readme, "README needs a web panel section")
        self.assertIn('href="#webpanel"', readme, "the panel must be reachable from the header nav")
        for path, _icon, label in NAV:
            self.assertIn(label, readme, f"README must mention the panel screen {path} ({label})")

    def test_web_panel_nav_icons_are_unique(self):
        from app.web.templates import NAV

        icons = [icon for _path, icon, _label in NAV]
        self.assertEqual(len(icons), len(set(icons)), "sidebar icons must be distinguishable")
        labels = [label for _path, _icon, label in NAV]
        self.assertEqual(len(labels), len(set(labels)), "sidebar labels must be unique")

    def test_readme_never_overstates_test_counts(self):
        """The badge must match the tests that actually exist, not a number typed by hand."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        badge = int(re.search(r"tests-(\d+)%20passing", readme).group(1))
        loader = __import__("unittest").TestLoader()
        discovered = loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
        total = discovered.countTestCases()
        self.assertEqual(badge, total,
                         f"README badge says {badge} tests but the suite has {total}")

    def test_release_docs_exist(self):
        for rel in ("LICENSE", "SECURITY.md", "CHANGELOG.md", "docs/RELEASE_TEMPLATE.md",
                    "docs/INSTALL.md", "scripts/install.sh", ".github/workflows/ci.yml",
                    ".github/workflows/security.yml", "Dockerfile", "docker-compose.yml",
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


class DockerContextTests(unittest.TestCase):
    """The build context must never carry secrets, and must still carry what we build."""

    def setUp(self):
        from pathlib import Path
        self.root = Path(__file__).resolve().parent.parent
        self.spec = (self.root / ".dockerignore").read_text(encoding="utf-8")

    def _ignored(self, path: str) -> bool:
        import fnmatch
        parts = path.split("/")
        hit = False
        for line in self.spec.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            neg = line.startswith("!")
            pat = (line[1:] if neg else line).rstrip("/")
            candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
            if any(fnmatch.fnmatchcase(c, pat) for c in candidates):
                hit = not neg
        return hit

    def test_secrets_never_enter_the_build_context(self):
        for path in (".env", ".env.production", ".secrets/fernet.key", "data/tintin.db",
                     "backups/tintin_backup_x.tntbak", ".venv/bin/python", ".git/config",
                     "tintin.db-wal", "google_drive/token.json"):
            self.assertTrue(self._ignored(path), f"{path} must be excluded from the Docker build context")

    def test_build_inputs_are_not_excluded(self):
        for path in ("app/main.py", "alembic.ini", "alembic/env.py", "requirements.txt",
                     "alembic/versions/0005_payment_status_index.py",
                     "scripts/healthcheck.py"):
            self.assertFalse(self._ignored(path), f"{path} is needed to build the image")

    def test_every_copied_path_survives_the_ignore_rules(self):
        """Cross-check Dockerfile COPY sources against .dockerignore.

        Docker cannot re-include a file whose parent directory was excluded, so a
        `COPY scripts/...` next to a `scripts` ignore entry breaks the build only at
        image-build time. Catch it at test time instead.
        """
        import re
        dockerfile = (self.root / "Dockerfile").read_text(encoding="utf-8")
        for line in dockerfile.splitlines():
            m = re.match(r"\s*COPY\s+(?:--\S+\s+)*([^\s]+)", line)
            if not m or m.group(1).startswith(("--", "$")):
                continue
            src = m.group(1)
            if "*" in src or src in (".", "./"):
                continue
            src = src[2:] if src.startswith("./") else src
            self.assertFalse(self._ignored(src),
                             f"Dockerfile copies {src} but .dockerignore excludes it")

    def test_healthcheck_runs_and_reports_a_dead_port(self):
        """Import-time cleanliness is not enough: the probe must actually run.

        A NameError inside the success path (`resp` left undefined) passed every
        static check and only surfaced in CI, so execute the module for real.
        """
        import subprocess
        import sys
        env = {"CALLBACK_PORT": "59231", "PATH": "/usr/bin:/bin"}
        run = subprocess.run([sys.executable, str(self.root / "scripts" / "healthcheck.py")],
                             capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(run.returncode, 1, f"nothing is listening on 59231, expected unhealthy: {run.stdout}{run.stderr}")
        self.assertIn("nothing listening", run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)

    def test_healthcheck_success_path_against_a_live_server(self):
        import http.server
        import subprocess
        import sys
        import threading

        class Ok(http.server.BaseHTTPRequestHandler):
            def do_GET(self):                                   # noqa: N802 - stdlib naming
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):                           # silence the test run
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Ok)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            run = subprocess.run([sys.executable, str(self.root / "scripts" / "healthcheck.py")],
                                 capture_output=True, text=True, timeout=60,
                                 env={"CALLBACK_PORT": str(port), "PATH": "/usr/bin:/bin"})
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(run.returncode, 0, f"a live /healthz must be healthy: {run.stdout}{run.stderr}")
        self.assertIn("healthz: ok", run.stdout)
        self.assertNotIn("Traceback", run.stderr)

    def test_healthcheck_probes_the_running_process(self):
        """An env-var check reports "healthy" for a dead bot; ask the service instead."""
        dockerfile = (self.root / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("scripts/healthcheck.py", dockerfile,
                      "the container health check must call the real probe")
        self.assertNotIn("os.getenv('BOT_TOKEN') else 1", dockerfile,
                         "a BOT_TOKEN presence check cannot detect a crashed bot")
        probe = (self.root / "scripts" / "healthcheck.py").read_text(encoding="utf-8")
        self.assertIn("/healthz", probe, "the probe should hit the endpoint that does a DB round-trip")
        self.assertNotIn("print(os.getenv", probe, "never echo secrets in health output")
