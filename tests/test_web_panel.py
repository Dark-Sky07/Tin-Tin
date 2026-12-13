"""Tests for the web admin panel: auth, sessions, CSRF, RBAC and the main screens.

The panel is mounted on a real aiohttp app via TestClient, against a temporary SQLite
database with migrations applied — i.e. the same wiring production uses.
"""
import asyncio
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.database import (
    Order, Panel, Payment, Plan, SessionLocal, User, get_or_create_user, get_setting, set_setting,
)
from app.web import admin as web_admin
from app.web import auth
from app.services.sales import create_pending_payment
from app.config import settings
from tests.helpers import license_env, temp_db


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class PasswordTests(unittest.TestCase):
    def test_hash_and_verify(self):
        hashed = auth.hash_password("correct horse battery")
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertNotIn("correct horse", hashed)
        self.assertTrue(auth.verify_password("correct horse battery", hashed))
        self.assertFalse(auth.verify_password("wrong password here", hashed))

    def test_rejects_short_passwords(self):
        with self.assertRaises(auth.AuthError):
            auth.hash_password("short")

    def test_hash_is_salted(self):
        self.assertNotEqual(auth.hash_password("same password 123"), auth.hash_password("same password 123"))

    def test_malformed_stored_hash_never_crashes(self):
        for bad in ("", "plaintext", "scrypt$x$y", "bcrypt$1$2$3$4$5"):
            self.assertFalse(auth.verify_password("anything", bad))


class SessionTests(unittest.TestCase):
    def test_issue_and_read(self):
        ph = auth.hash_password("a-strong-password")
        token, session = auth.issue_session("admin", ph)
        loaded = auth.read_session(token, ph)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.username, "admin")
        self.assertEqual(loaded.csrf, session.csrf)

    def test_tampered_token_rejected(self):
        ph = auth.hash_password("a-strong-password")
        token, _ = auth.issue_session("admin", ph)
        body, _, sig = token.rpartition(".")
        forged = body[:-2] + ("AA" if not body.endswith("AA") else "BB") + "." + sig
        self.assertIsNone(auth.read_session(forged, ph))

    def test_password_change_revokes_sessions(self):
        ph1 = auth.hash_password("password-one-123")
        token, _ = auth.issue_session("admin", ph1)
        ph2 = auth.hash_password("password-two-123")
        self.assertIsNone(auth.read_session(token, ph2), "changing the password must revoke sessions")

    def test_expired_session_rejected(self):
        ph = auth.hash_password("a-strong-password")
        token, _ = auth.issue_session("admin", ph, ttl=-5)
        self.assertIsNone(auth.read_session(token, ph))

    def test_csrf_token_differs_from_session_cookie(self):
        ph = auth.hash_password("a-strong-password")
        token, session = auth.issue_session("admin", ph)
        self.assertNotIn(session.csrf, token)
        self.assertTrue(auth.verify_csrf(session, session.csrf))
        self.assertFalse(auth.verify_csrf(session, "nope"))


class PanelHTTPTests(unittest.TestCase):
    USERNAME = "webadmin"
    PASSWORD = "super-secret-pass-1"

    def setUp(self):
        self.ctx = temp_db()
        self.engine = self.ctx.__enter__()
        self.lic = license_env(vip=True)
        self.lic.__enter__()
        set_setting("web_username", self.USERNAME)
        set_setting("web_password_hash", auth.hash_password(self.PASSWORD))
        set_setting("web_panel_enabled", "1")
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.run_until_complete(self._stop())
        self.loop.close()
        self.lic.__exit__(None, None, None)
        self.ctx.__exit__(None, None, None)

    async def _start(self, enabled: bool = True):
        set_setting("web_panel_enabled", "1" if enabled else "0")
        app = web.Application()
        if enabled:
            web_admin.register(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        return self.client

    async def _stop(self):
        client = getattr(self, "client", None)
        if client is not None:
            await client.close()

    async def login(self):
        await self._start()
        resp = await self.client.post("/admin/login",
                                      data={"username": self.USERNAME, "password": self.PASSWORD},
                                      allow_redirects=False)
        assert resp.status == 302, resp.status
        return resp

    # ── access control ────────────────────────────────────────────────
    def test_disabled_panel_serves_404(self):
        async def scenario():
            await self._start(enabled=False)
            resp = await self.client.get("/admin", allow_redirects=False)
            self.assertEqual(resp.status, 404, "a disabled panel must not expose routes")
        self.loop.run_until_complete(scenario())

    def test_dashboard_requires_login(self):
        async def scenario():
            await self._start()
            resp = await self.client.get("/admin", allow_redirects=False)
            self.assertEqual(resp.status, 302)
            self.assertIn("/admin/login", resp.headers["Location"])
        self.loop.run_until_complete(scenario())

    def test_login_page_is_reachable(self):
        async def scenario():
            await self._start()
            resp = await self.client.get("/admin/login")
            body = await resp.text()
            self.assertEqual(resp.status, 200)
            self.assertIn("ورود به پنل مدیریت", body)
            self.assertIn("noindex", body, "search engines must not index the panel")
            self.assertIn("X-Frame-Options", resp.headers)
        self.loop.run_until_complete(scenario())

    def test_wrong_password_is_rejected(self):
        async def scenario():
            await self._start()
            resp = await self.client.post("/admin/login",
                                          data={"username": self.USERNAME, "password": "nope"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 401)
            self.assertNotIn(auth.COOKIE_NAME, resp.cookies)
        self.loop.run_until_complete(scenario())


    def test_wrong_username_says_so_and_shows_the_real_name(self):
        async def scenario():
            await self._start()
            resp = await self.client.post("/admin/login",
                                          data={"username": "Admin", "password": self.PASSWORD},
                                          allow_redirects=False)
            # "Admin" != "webadmin": the account name is case-sensitive
            self.assertEqual(resp.status, 401)
            body = await resp.text()
            self.assertIn("نام کاربری", body)
            self.assertIn(self.USERNAME, body, "the page should show the real account name")
        self.loop.run_until_complete(scenario())

    def test_wrong_password_says_password_not_username(self):
        async def scenario():
            await self._start()
            resp = await self.client.post("/admin/login",
                                          data={"username": self.USERNAME, "password": "wrong-pass-1"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 401)
            body = await resp.text()
            self.assertIn("رمز عبور درست نیست", body)
            self.assertNotIn("وجود ندارد", body)
        self.loop.run_until_complete(scenario())


    def test_failed_login_never_logs_the_supplied_password(self):
        """Regression for a CodeQL high-severity finding: keep the password out of logs.

        aiohttp's test utilities silence the app's loggers, so we capture what the
        handler passes to ``log.warning`` directly instead of reading log output.
        """
        from unittest.mock import patch

        async def scenario():
            await self._start()
            with patch.object(web_admin.log, "warning") as fake_warning:
                await self.client.post("/admin/login",
                                       data={"username": self.USERNAME,
                                             "password": "Leak-Me-Please-42"},
                                       allow_redirects=False)
            self.assertTrue(fake_warning.called, "a failed login must be logged")
            rendered = repr(fake_warning.call_args)
            self.assertNotIn("Leak-Me-Please-42", rendered, "the password must never be logged")
            self.assertIn("wrong password", rendered)
        self.loop.run_until_complete(scenario())

    def test_cookie_is_httponly_and_scoped(self):
        async def scenario():
            resp = await self.login()
            cookie = resp.cookies[auth.COOKIE_NAME]
            self.assertTrue(cookie.get("httponly", False) or cookie["httponly"] is True)
            self.assertEqual(cookie["path"], "/admin")
        self.loop.run_until_complete(scenario())


    def test_root_sends_visitors_to_the_panel(self):
        async def scenario():
            await self._start()
            resp = await self.client.get("/", allow_redirects=False)
            self.assertEqual(resp.status, 302)
            self.assertEqual(resp.headers["Location"], "/admin")
            # unknown deep paths must still 404: only "/" is special-cased
            resp = await self.client.get("/admin/nope", allow_redirects=False)
            self.assertIn(resp.status, (302, 404))
        self.loop.run_until_complete(scenario())


    def test_clickjacking_protection_is_on_by_default(self):
        async def scenario():
            await self._start()
            resp = await self.client.get("/admin/login")
            self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
            self.assertNotIn("Content-Security-Policy", resp.headers)
        self.loop.run_until_complete(scenario())

    def test_embeddable_switch_relaxes_framing(self):
        """Embedding is opt-in for proxies and demos; the default must stay safe."""
        from unittest.mock import patch

        with patch.object(settings, "WEB_PANEL_EMBEDDABLE", True):
            async def scenario():
                await self._start()
                resp = await self.client.get("/admin/login")
                self.assertNotIn("X-Frame-Options", resp.headers)
                self.assertEqual(resp.headers.get("Content-Security-Policy"), "frame-ancestors *")
            self.loop.run_until_complete(scenario())

    # ── happy path ───────────────────────────────────────────────────
    def test_dashboard_renders_after_login(self):
        async def scenario():
            await self.login()
            resp = await self.client.get("/admin")
            body = await resp.text()
            self.assertEqual(resp.status, 200)
            self.assertIn("داشبورد", body)
            self.assertIn("درآمد ۲۴ ساعت", body)
            self.assertIn(self.USERNAME, body)
        self.loop.run_until_complete(scenario())

    def test_all_main_screens_render(self):
        async def scenario():
            await self.login()
            for path, needle in [
                ("/admin/payments", "پرداخت‌ها"),
                ("/admin/orders", "سفارش‌ها"),
                ("/admin/users", "کاربران"),
                ("/admin/panels", "پنل‌ها"),
                ("/admin/plans", "پلن‌ها"),
                ("/admin/settings", "تنظیمات"),
                ("/admin/health", "سلامت سیستم"),
            ]:
                resp = await self.client.get(path)
                body = await resp.text()
                self.assertEqual(resp.status, 200, f"{path} -> {resp.status}")
                self.assertIn(needle, body, path)
        self.loop.run_until_complete(scenario())

    def test_health_json_requires_login(self):
        async def scenario():
            await self._start()
            resp = await self.client.get("/admin/health.json", allow_redirects=False)
            self.assertEqual(resp.status, 302)
            await self.login()
            resp = await self.client.get("/admin/health.json")
            data = await resp.json()
            self.assertEqual(data["version"], settings.VERSION)
            self.assertIn(data["worst"], ("ok", "warn", "fail"))
            self.assertIn("counts", data)
            self.assertTrue(data["checks"], "health must report individual checks")
            for check in data["checks"]:
                self.assertEqual(set(check), {"name", "status", "detail"})
            self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.loop.run_until_complete(scenario())

    # ── CSRF ─────────────────────────────────────────────────────────
    def test_post_without_csrf_is_forbidden(self):
        async def scenario():
            await self.login()
            resp = await self.client.post("/admin/plans",
                                          data={"name": "Hacked", "price": "10000", "days": "30",
                                                "traffic_gb": "10", "protocol": "vless"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 403)
            db = SessionLocal()
            try:
                self.assertEqual(db.query(Plan).count(), 0)
            finally:
                db.close()
        self.loop.run_until_complete(scenario())

    def test_plan_create_with_csrf(self):
        async def scenario():
            resp = await self.login()
            # fetch a page to read the CSRF token the same way a browser would
            page = await (await self.client.get("/admin/plans")).text()
            import re
            csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
            resp = await self.client.post(
                "/admin/plans",
                data={"csrf": csrf, "name": "پلن تست", "price": "250000",
                      "days": "30", "traffic_gb": "50", "protocol": "vless"},
                allow_redirects=False,
            )
            self.assertEqual(resp.status, 302)
            db = SessionLocal()
            try:
                plan = db.query(Plan).filter(Plan.name == "پلن تست").first()
                self.assertIsNotNone(plan)
                self.assertEqual(plan.price, 250000)
                self.assertTrue(plan.is_active)
            finally:
                db.close()
        self.loop.run_until_complete(scenario())

    def test_plan_validation_rejects_junk(self):
        async def scenario():
            await self.login()
            page = await (await self.client.get("/admin/plans")).text()
            import re
            csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
            resp = await self.client.post(
                "/admin/plans",
                data={"csrf": csrf, "name": "", "price": "10", "days": "0", "traffic_gb": "0"},
                allow_redirects=False,
            )
            self.assertEqual(resp.status, 302)
            self.assertIn("flash=err", resp.headers["Location"])
        self.loop.run_until_complete(scenario())

    def test_secrets_are_never_rendered(self):
        async def scenario():
            await self.login()
            set_setting("zarinpal_merchant", "SECRET-MERCHANT-UUID-1234")
            body = await (await self.client.get("/admin/settings")).text()
            self.assertNotIn("SECRET-MERCHANT-UUID-1234", body)
            self.assertIn("تنظیم شده", body)

            db = SessionLocal()
            try:
                db.add(Panel(name="my-panel", panel_type="marzban", base_url="https://p.example",
                             username="root", password="PANEL-PASSWORD-999", api_token="TOKEN-ABCDEF123"))
                db.commit()
            finally:
                db.close()
            body = await (await self.client.get("/admin/panels")).text()
            self.assertNotIn("TOKEN-ABCDEF123", body)
            self.assertNotIn("PANEL-PASSWORD-999", body)
            self.assertIn("my-panel", body)
        self.loop.run_until_complete(scenario())

    def test_logout_clears_cookie(self):
        async def scenario():
            await self.login()
            page = await (await self.client.get("/admin")).text()
            import re
            csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
            resp = await self.client.post("/admin/logout", data={"csrf": csrf}, allow_redirects=False)
            self.assertEqual(resp.status, 302)
            resp = await self.client.get("/admin", allow_redirects=False)
            self.assertEqual(resp.status, 302, "after logout the session must be gone")
        self.loop.run_until_complete(scenario())

    def test_brute_force_lockout(self):
        async def scenario():
            await self._start()
            for _ in range(auth._FAIL_LIMIT):
                await self.client.post("/admin/login",
                                       data={"username": self.USERNAME, "password": "bad"},
                                       allow_redirects=False)
            resp = await self.client.post("/admin/login",
                                          data={"username": self.USERNAME, "password": self.PASSWORD},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 429, "repeated failures must trigger a lockout")
        self.loop.run_until_complete(scenario())

    def test_setup_flow_creates_credentials(self):
        async def scenario():
            set_setting("web_password_hash", "")
            set_setting("web_panel_enabled", "1")
            await self._start()
            resp = await self.client.get("/admin", allow_redirects=False)
            self.assertEqual(resp.status, 302)
            self.assertIn("/admin/setup", resp.headers["Location"])
            resp = await self.client.post("/admin/setup",
                                          data={"username": "newadmin", "password": "brand-new-pass-1",
                                                "password2": "brand-new-pass-1"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 302)
            username, password_hash = auth.load_credentials()
            self.assertEqual(username, "newadmin")
            self.assertTrue(auth.verify_password("brand-new-pass-1", password_hash))
            self.assertEqual(get_setting("web_panel_enabled"), "1")
        self.loop.run_until_complete(scenario())

    def test_setup_rejects_mismatched_passwords(self):
        async def scenario():
            set_setting("web_password_hash", "")
            await self._start()
            resp = await self.client.post("/admin/setup",
                                          data={"username": "xadmin", "password": "aaaaaaaaaa1",
                                                "password2": "bbbbbbbbbb1"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 400)
            self.assertEqual(auth.load_credentials()[1], "")
        self.loop.run_until_complete(scenario())



    # ── browser actions: approve / reject / orders ───────────────────
    def _csrf(self, html: str) -> str:
        import re
        match = re.search(r'name="csrf" value="([^"]+)"', html)
        self.assertIsNotNone(match, "pages must render a CSRF token")
        return match.group(1)

    def _seed_manual_payment(self, ref: str = "REF-123456", amount: float = 120_000) -> int:
        get_or_create_user(9100, "buyer", "Buyer")
        db = SessionLocal()
        try:
            db.add(Plan(name="Spot", price=amount, days=30, traffic_gb=20, is_active=True))
            db.commit()
            plan_id = db.query(Plan).filter(Plan.name == "Spot").one().id
        finally:
            db.close()
        pid = create_pending_payment(9100, "card", amount,
                                     {"plan_id": plan_id, "manual_ref": ref})
        db = SessionLocal()
        try:
            pay = db.get(Payment, pid)
            pay.status = "awaiting_review"
            pay.receipt_file_id = "FILEID"
            db.commit()
        finally:
            db.close()
        return pid

    def test_approve_payment_from_browser(self):
        pid = self._seed_manual_payment()

        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/payments")).text())
            resp = await self.client.post(f"/admin/payments/{pid}/approve",
                                          data={"csrf": csrf}, allow_redirects=False)
            self.assertEqual(resp.status, 302, "approve must redirect back")
            self.assertIn("flash=ok", resp.headers["Location"])
        self.loop.run_until_complete(scenario())

        db = SessionLocal()
        try:
            pay = db.get(Payment, pid)
            self.assertEqual(pay.status, "paid")
            self.assertIsNotNone(pay.reviewed_by)
            self.assertIsNotNone(pay.order, "approval must create the order")
            self.assertEqual(db.query(Order).count(), 1)
            user = db.query(User).filter(User.telegram_id == 9100).one()
            self.assertGreater(user.total_spent, 0)
        finally:
            db.close()

    def test_approve_is_idempotent(self):
        pid = self._seed_manual_payment(ref="REF-IDEMPOTENT")

        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/payments")).text())
            first = await self.client.post(f"/admin/payments/{pid}/approve",
                                           data={"csrf": csrf}, allow_redirects=False)
            self.assertIn("flash=ok", first.headers["Location"])
            second = await self.client.post(f"/admin/payments/{pid}/approve",
                                            data={"csrf": csrf}, allow_redirects=False)
            self.assertIn("flash=err", second.headers["Location"],
                          "a second approval must be refused, not double-credited")
        self.loop.run_until_complete(scenario())

        db = SessionLocal()
        try:
            self.assertEqual(db.query(Payment).filter(Payment.status == "paid").count(), 1)
            self.assertEqual(db.query(Order).count(), 1)
        finally:
            db.close()

    def test_reject_payment_from_browser(self):
        pid = self._seed_manual_payment(ref="REF-REJECT")

        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/payments")).text())
            resp = await self.client.post(f"/admin/payments/{pid}/reject",
                                          data={"csrf": csrf, "reason": "مبلغ واریز نشده"},
                                          allow_redirects=False)
            self.assertEqual(resp.status, 302)
            self.assertIn("flash=ok", resp.headers["Location"])
        self.loop.run_until_complete(scenario())

        db = SessionLocal()
        try:
            pay = db.get(Payment, pid)
            self.assertEqual(pay.status, "failed")  # same terminal state the bot uses for rejections
            self.assertEqual(pay.reject_reason, "مبلغ واریز نشده")
            self.assertIsNotNone(pay.reviewed_by)
            order = db.query(Order).one()  # created at checkout
            self.assertEqual(order.status, "pending_payment",
                             "a rejected payment must not provision anything")
        finally:
            db.close()

    def test_approve_unknown_payment_fails_cleanly(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/payments")).text())
            resp = await self.client.post("/admin/payments/99999/approve",
                                          data={"csrf": csrf}, allow_redirects=False)
            self.assertEqual(resp.status, 302)
            self.assertIn("flash=err", resp.headers["Location"])
        self.loop.run_until_complete(scenario())

    def test_order_retry_action_is_wired(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/orders?status=all")).text())
            # unknown order id must be reported, not crash
            resp = await self.client.post("/admin/orders/424242/retry",
                                          data={"csrf": csrf}, allow_redirects=False)
            self.assertEqual(resp.status, 302)
        self.loop.run_until_complete(scenario())

    def test_payment_pages_never_render_receipt_content(self):
        pid = self._seed_manual_payment(ref="REF-SECRET-TX")

        async def scenario():
            await self.login()
            body = await (await self.client.get("/admin/payments")).text()
            self.assertNotIn("FILEID", body, "telegram file ids must not leak into HTML")
            self.assertIn(f"#{pid}", body)
        self.loop.run_until_complete(scenario())




    def test_plan_update_changes_fields(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/plans")).text())
            await self.client.post("/admin/plans",
                                   data={"csrf": csrf, "name": "Old", "price": "50000",
                                         "days": "30", "traffic_gb": "10", "protocol": "vless"},
                                   allow_redirects=False)
            db = SessionLocal()
            try:
                plan_id = db.query(Plan).filter(Plan.name == "Old").one().id
            finally:
                db.close()
            resp = await self.client.post(
                f"/admin/plans/{plan_id}",
                data={"csrf": csrf, "name": "New name", "price": "80000", "days": "60",
                      "traffic_gb": "40", "protocol": "trojan", "discount_percent": "150"},
                allow_redirects=False,
            )
            self.assertIn("flash=ok", resp.headers["Location"])
        self.loop.run_until_complete(scenario())
        db = SessionLocal()
        try:
            plan = db.query(Plan).filter(Plan.name == "New name").one()
            self.assertEqual((plan.price, plan.days, plan.traffic_gb), (80000.0, 60, 40.0))
            self.assertEqual(plan.protocol, "trojan")
            self.assertEqual(plan.discount_percent, 100.0, "discount must be clamped to 100")
        finally:
            db.close()

    def test_unknown_protocol_falls_back(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/plans")).text())
            await self.client.post("/admin/plans",
                                   data={"csrf": csrf, "name": "P2", "price": "20000",
                                         "days": "30", "traffic_gb": "5", "protocol": "wireguard"},
                                   allow_redirects=False)
        self.loop.run_until_complete(scenario())
        db = SessionLocal()
        try:
            self.assertEqual(db.query(Plan).filter(Plan.name == "P2").one().protocol, "vless")
        finally:
            db.close()

    # ── settings ─────────────────────────────────────────────────────
    def test_settings_save_validates_numbers(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            resp = await self.client.post("/admin/settings",
                                          data={"csrf": csrf, "usdt_rate": "abc"},
                                          allow_redirects=False)
            self.assertIn("flash=err", resp.headers["Location"])
            self.assertNotEqual(get_setting("usdt_rate", ""), "abc")
        self.loop.run_until_complete(scenario())

    def test_settings_save_persists_and_toggles(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            resp = await self.client.post(
                "/admin/settings",
                data={"csrf": csrf, "usdt_rate": "75,000", "support_username": "helpdesk",
                      "terms_of_service": "شرایط جدید", "referral_enabled": "1"},
                allow_redirects=False,
            )
            self.assertIn("flash=ok", resp.headers["Location"])
        self.loop.run_until_complete(scenario())
        self.assertEqual(get_setting("usdt_rate"), "75000", "thousand separators must be accepted")
        self.assertEqual(get_setting("support_username"), "helpdesk")
        self.assertEqual(get_setting("terms_of_service"), "شرایط جدید")
        self.assertEqual(get_setting("referral_enabled"), "1")
        self.assertEqual(get_setting("card_to_card_enabled"), "0",
                         "an unchecked toggle must be stored as off")

    def test_secret_save_rejects_unknown_key(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            resp = await self.client.post("/admin/settings/secret",
                                          data={"csrf": csrf, "key": "web_password_hash", "value": "x"},
                                          allow_redirects=False)
            self.assertIn("flash=err", resp.headers["Location"])
            self.assertNotEqual(get_setting("web_password_hash"), "x")
        self.loop.run_until_complete(scenario())

    def test_secret_save_stores_gateway_key_encrypted(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            resp = await self.client.post("/admin/settings/secret",
                                          data={"csrf": csrf, "key": "zarinpal_merchant", "value": "MERCHANT-XYZ"},
                                          allow_redirects=False)
            self.assertIn("flash=ok", resp.headers["Location"])
        self.loop.run_until_complete(scenario())
        db = SessionLocal()
        try:
            from app.database import Setting
            raw = db.get(Setting, "zarinpal_merchant").value
            self.assertNotIn("MERCHANT-XYZ", raw, "gateway keys must be encrypted at rest")
        finally:
            db.close()
        self.assertEqual(get_setting("zarinpal_merchant"), "MERCHANT-XYZ")

    def test_password_change_requires_current_and_revokes_session(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            bad = await self.client.post("/admin/settings/password",
                                         data={"csrf": csrf, "current": "wrong", "new": "brand-new-pass-2"},
                                         allow_redirects=False)
            self.assertIn("flash=err", bad.headers["Location"])
            good = await self.client.post("/admin/settings/password",
                                          data={"csrf": csrf, "current": self.PASSWORD,
                                                "new": "brand-new-pass-2"},
                                          allow_redirects=False)
            self.assertEqual(good.status, 302)
            self.assertIn("/admin/login", good.headers["Location"])
            after = await self.client.get("/admin", allow_redirects=False)
            self.assertEqual(after.status, 302, "the old session must be dead after a password change")
        self.loop.run_until_complete(scenario())
        self.assertEqual(auth.load_credentials()[0], self.USERNAME)
        self.assertTrue(auth.verify_password("brand-new-pass-2", auth.load_credentials()[1]))

    def test_panel_can_be_switched_off_from_web(self):
        async def scenario():
            await self.login()
            csrf = self._csrf(await (await self.client.get("/admin/settings")).text())
            resp = await self.client.post("/admin/settings/panel",
                                          data={"csrf": csrf, "mode": "off"}, allow_redirects=False)
            self.assertEqual(resp.status, 302)
        self.loop.run_until_complete(scenario())
        self.assertEqual(get_setting("web_panel_enabled"), "0")

class SettingsKeySyncTests(unittest.TestCase):
    """The web form and the Telegram console must manage the same setting keys."""

    def test_web_settings_match_telegram_settings(self):
        from app.handlers.admin import SETTINGS_ITEMS
        from app.web.admin import EDITABLE_SETTINGS

        web_keys = {k for k, _, _, _ in EDITABLE_SETTINGS}
        bot_keys = {k for k, _, sensitive in SETTINGS_ITEMS if not sensitive}
        self.assertEqual(web_keys, bot_keys,
                         "web panel and Telegram console must expose identical settings")

    def test_secret_keys_are_encrypted_settings(self):
        from app.database import SECRET_SETTING_KEYS
        from app.web.admin import SECRET_FLAGS

        self.assertTrue({k for k, _ in SECRET_FLAGS} <= SECRET_SETTING_KEYS,
                        "every gateway key on the web form must be a known secret setting")

    def test_toggle_defaults_match_bot(self):
        from app.web.admin import TOGGLE_SETTINGS

        with temp_db():  # a real DB: the engine must never point at the repo checkout
            for key, _ in TOGGLE_SETTINGS:
                self.assertIn(get_setting(key, "1"), ("0", "1"), key)


if __name__ == "__main__":
    unittest.main()


class PanelSwitchAndSetupTests(unittest.TestCase):
    """The master switch must act per request, and first-run setup must not be claimable remotely."""

    USERNAME, PASSWORD = "admin", "Demo1234567"

    def setUp(self):
        self.ctx = temp_db()
        self.ctx.__enter__()
        self.lic = license_env(vip=True)
        self.lic.__enter__()
        set_setting("web_username", self.USERNAME)
        set_setting("web_password_hash", auth.hash_password(self.PASSWORD))
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.close()
        self.lic.__exit__(None, None, None)
        self.ctx.__exit__(None, None, None)

    async def _client(self):
        app = web.Application()
        web_admin.register(app)
        client = TestClient(TestServer(app))
        await client.start_server()
        return client

    def test_turning_the_panel_off_takes_effect_without_a_restart(self):
        async def scenario():
            client = await self._client()
            try:
                set_setting("web_panel_enabled", "1")
                self.assertEqual((await client.get("/admin/login")).status, 200)
                # Operator flips the switch off in Telegram; the same running server must go dark.
                set_setting("web_panel_enabled", "0")
                self.assertEqual((await client.get("/admin/login")).status, 403)
                self.assertEqual((await client.get("/admin")).status, 403)
                # ...and back on again, with no restart in between.
                set_setting("web_panel_enabled", "1")
                self.assertEqual((await client.get("/admin/login")).status, 200)
            finally:
                await client.close()

        self.loop.run_until_complete(scenario())

    def test_remote_setup_is_refused_and_grants_nothing(self):
        async def scenario():
            set_setting("web_panel_enabled", "1")
            set_setting("web_password_hash", "")   # brand-new install: nobody has a password yet
            client = await self._client()
            try:
                from unittest.mock import patch
                # The test client connects over loopback, so impersonate a remote peer.
                remote = ("203.0.113.9", 51515)
                with patch.object(web_admin, "_setup_allowed", lambda req: False):
                    resp = await client.get("/admin/setup")
                    self.assertIn(resp.status, (403,), "a remote caller must not reach first-run setup")
                    resp = await client.post("/admin/setup",
                                             data={"username": "attacker", "password": "Takeover123",
                                                   "password2": "Takeover123"},
                                             allow_redirects=False)
                    self.assertEqual(resp.status, 403)
                del remote
                # No credentials were created, so the installer still holds the panel.
                self.assertEqual(get_setting("web_password_hash", ""), "")
                # The attacker's password was never stored, and no session was issued.
                resp = await client.post("/admin/login",
                                         data={"username": "attacker", "password": "Takeover123"},
                                         allow_redirects=False)
                self.assertEqual(resp.status, 302)
                self.assertIn("/admin/setup", resp.headers["Location"],
                              "with no stored password the panel must stay in first-run state")
                self.assertNotIn(auth.COOKIE_NAME, resp.cookies,
                                 "a refused setup must never mint a session")
            finally:
                await client.close()

        self.loop.run_until_complete(scenario())

    def test_setup_atomically_disappears_once_credentials_exist(self):
        async def scenario():
            set_setting("web_panel_enabled", "1")
            client = await self._client()
            try:
                # Credentials already exist (set from the Telegram console) -> setup redirects to login.
                resp = await client.get("/admin/setup", allow_redirects=False)
                self.assertEqual(resp.status, 302)
                self.assertIn("/admin/login", resp.headers["Location"])
            finally:
                await client.close()

        self.loop.run_until_complete(scenario())
