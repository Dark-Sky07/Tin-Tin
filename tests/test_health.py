import unittest
from unittest.mock import patch

from app.config import settings
from app.database import Panel, Plan, get_or_create_user
from app.services.health import FAIL, OK, WARN, build_report
from tests.helpers import license_env, temp_db


class HealthReportTests(unittest.TestCase):
    def test_report_flags_missing_panel_and_gateways(self):
        with temp_db(), license_env(vip=False):
            from app.database import _seed_defaults
            _seed_defaults()
            report = build_report()
            names = {c.name: c for c in report.checks}
            self.assertEqual(names["پنل‌ها"].status, FAIL)
            self.assertIn("درگاه‌ها", names)
            self.assertIn("کلید بکاپ", names)
            self.assertIn(FAIL, {c.status for c in report.checks})
            rendered = report.render()
            self.assertIn("سلامت سیستم", rendered)
            self.assertIn("❌", rendered)

    def test_healthy_core_with_panel_and_gateway(self):
        with temp_db(), license_env(vip=True):
            from app.database import _seed_defaults, set_setting
            _seed_defaults()
            set_setting("zarinpal_merchant", "00000000-0000-0000-0000-000000000000")
            set_setting("zarinpal_callback", "https://bot.example.com/callback/zarinpal")
            for gw_name in ("payir", "nextpay", "idpay", "zibal", "payping", "nowpayments", "plisio", "crypto_manual"):
                set_setting(f"gw_enabled_{gw_name}", "0")
            set_setting("card_to_card_enabled", "0")
            db = None
            from app.database import SessionLocal
            db = SessionLocal()
            try:
                db.add(Panel(name="p", panel_type="marzban", base_url="https://p.example",
                             api_token="t", is_active=True, status="online"))
                db.add(Plan(name="pl", price=1000, days=30, traffic_gb=10))
                db.commit()
            finally:
                db.close()
            get_or_create_user(42, "u", "U")
            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "unit-test-key"), \
                 patch.dict("os.environ", {"BACKUP_PASSWORD": "env-pass"}, clear=False), \
                 patch.object(settings, "PUBLIC_BASE_URL", "https://bot.example.com"), \
                 patch.object(settings, "BOT_TOKEN", "123456:VALID_TOKEN_SHAPE"), \
                 patch.object(settings, "ADMIN_ID", 42):
                report = build_report()
            by = {c.name: c for c in report.checks}
            self.assertEqual(by["پنل‌ها"].status, OK, by["پنل‌ها"].detail)
            self.assertEqual(by["لایسنس"].status, OK)
            self.assertEqual(by["کلید رمزنگاری"].status, OK)
            self.assertEqual(by["کلید بکاپ"].status, OK)
            self.assertEqual(by["درگاه‌ها"].status, OK, by["درگاه‌ها"].detail)
            self.assertNotEqual(report.worst, FAIL)

    def test_json_export_shape(self):
        with temp_db(), license_env(vip=False):
            from app.database import _seed_defaults
            _seed_defaults()
            data = build_report().as_dict()
            self.assertIn(data["status"], ("ok", "warn", "fail"))
            self.assertIn("counts", data)
            self.assertTrue(all({"name", "status", "detail"} <= set(c) for c in data["checks"]))

    def test_doctor_cli_exit_codes(self):
        import io
        import contextlib
        from app.tools.doctor import main as doctor_main
        with temp_db(), license_env(vip=True):
            from app.database import _seed_defaults
            _seed_defaults()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), patch.dict("os.environ", {}, clear=False):
                code = doctor_main(["--no-migrate"])
            self.assertEqual(code, 1, "missing panel/gateways must fail preflight")
            self.assertIn("preflight", buf.getvalue())

            from app.database import SessionLocal, set_setting
            set_setting("zarinpal_merchant", "m")
            set_setting("zarinpal_callback", "https://bot.example.com/cb")
            for gw_name in ("payir", "nextpay", "idpay", "zibal", "payping", "nowpayments", "plisio", "crypto_manual"):
                set_setting(f"gw_enabled_{gw_name}", "0")
            set_setting("card_to_card_enabled", "0")
            db = SessionLocal()
            try:
                db.add(Panel(name="p", panel_type="xui", base_url="https://p.example",
                             api_token="t", is_active=True, status="online"))
                db.commit()
            finally:
                db.close()
            import json as _json
            buf2 = io.StringIO()
            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "k"), \
                 patch.dict("os.environ", {"BACKUP_PASSWORD": "p"}, clear=False), \
                 patch.object(settings, "PUBLIC_BASE_URL", "https://bot.example.com"), \
                 patch.object(settings, "BOT_TOKEN", "123456:VALID_TOKEN_SHAPE"), \
                 patch.object(settings, "ADMIN_ID", 42), \
                 contextlib.redirect_stdout(buf2):
                code2 = doctor_main(["--no-migrate", "--json"])
            if code2 != 0:
                failed = [c for c in _json.loads(buf2.getvalue())["checks"] if c["status"] == "fail"]
                self.fail(f"unexpected blocking failures: {failed}")
            self.assertEqual(code2, 0, "fully configured deployment should pass")


if __name__ == "__main__":
    unittest.main()
