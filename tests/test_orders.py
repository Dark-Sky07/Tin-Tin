import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.database import Order, Panel, Payment, Plan, SessionLocal, Transaction, User, UserConfig, get_or_create_user
from app.panels.base import PanelResult, PanelUser
from app.services.orders import (
    claim_delivery, compensate_order, deliver_order_if_needed, provision_order, reconcile_orders, retry_order,
)
from app.services.sales import confirm_payment, create_pending_payment
from tests.helpers import license_env, temp_db


class OrderStateMachineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._db = temp_db()
        self._db.__enter__()
        self._lic = license_env(vip=True)
        self._lic.__enter__()
        get_or_create_user(1001, "buyer", "Buyer")
        db = SessionLocal()
        try:
            db.add(Panel(name="p1", panel_type="marzban", base_url="https://p1.example", priority=1, is_active=True))
            db.add(Panel(name="p2", panel_type="marzban", base_url="https://p2.example", priority=2, is_active=True))
            db.add(Plan(name="Gold", price=100_000, days=30, traffic_gb=50, protocol="vless", is_active=True))
            db.commit()
            self.plan_id = db.query(Plan).first().id
            self.panel1_id, self.panel2_id = [p.id for p in db.query(Panel).order_by(Panel.id).all()]
        finally:
            db.close()

    def tearDown(self):
        self._lic.__exit__(None, None, None)
        self._db.__exit__(None, None, None)

    def _paid_order(self) -> int:
        pid = create_pending_payment(1001, "zarinpal", 100_000, {"plan_id": self.plan_id})
        settle = confirm_payment(pid, ref_number="ref-1")
        self.assertTrue(settle.changed)
        self.assertIsNotNone(settle.order_id)
        return settle.order_id

    def _pu(self, username: str) -> PanelUser:
        return PanelUser(
            username=username, status="active", data_limit=50 * 1024**3, used_traffic=0,
            expire_at=1_900_000_000, subscription_url=f"https://sub.example/sub/{username}?a=1&b=2",
            links=[f"vless://uuid@{username}.example:443?type=ws&security=tls#x"],
        )

    async def test_settlement_creates_order_and_provisions_exactly_once(self):
        oid = self._paid_order()
        calls = []

        async def fake_create(plan_id, username, traffic_gb, days, protocol, on_attempt=None):
            calls.append(username)
            db = SessionLocal()
            try:
                p = db.get(Panel, self.panel1_id)
                db.expunge(p)
            finally:
                db.close()
            return p, PanelResult(success=True, user=self._pu(username))

        with patch("app.services.orders.PanelManager.create_user_on_best_panel", side_effect=fake_create):
            r1 = await provision_order(oid)
            r2 = await provision_order(oid)
        self.assertTrue(r1.ok, r1.message)
        self.assertTrue(r2.ok)
        self.assertTrue(r2.already_active)
        self.assertEqual(len(calls), 1, "panel create_user must never run twice for one order")
        self.assertIsNotNone(r1.config)
        db = SessionLocal()
        try:
            self.assertEqual(db.query(UserConfig).count(), 1)
            o = db.get(Order, oid)
            self.assertEqual(o.status, "active")
            u = db.query(User).filter(User.telegram_id == 1001).one()
            self.assertEqual(u.total_configs, 1)
        finally:
            db.close()

    async def test_unsynced_snapshot_recovers_without_touching_panel_create(self):
        oid = self._paid_order()
        username = "tintin_1001_saved"
        db = SessionLocal()
        try:
            o = db.get(Order, oid)
            o.panel_username = username
            o.panel_id = self.panel1_id
            o.status = "provisioned_unsynced"
            o.panel_snapshot = {
                "panel_id": self.panel1_id, "username": username, "status": "active",
                "data_limit": 50 * 1024**3, "used_traffic": 0, "expire_at": 1_900_000_000,
                "subscription_url": "https://sub.example/s/abc", "links": [],
            }
            db.commit()
        finally:
            db.close()

        create_mock = AsyncMock()
        with patch("app.services.orders.PanelManager.create_user_on_best_panel", create_mock):
            stats = await reconcile_orders(bot=None)
        create_mock.assert_not_called()
        self.assertEqual(stats["synced"], 1)
        db = SessionLocal()
        try:
            o = db.get(Order, oid)
            self.assertEqual(o.status, "active")
            cfg = db.get(UserConfig, o.config_id)
            self.assertEqual(cfg.panel_username, username)
        finally:
            db.close()

    async def test_concurrent_provision_and_delivery_are_idempotent(self):
        oid = self._paid_order()
        create_mock = AsyncMock()

        async def slow_create(plan_id, username, traffic_gb, days, protocol, on_attempt=None):
            await asyncio.sleep(0.02)
            db = SessionLocal()
            try:
                p = db.get(Panel, self.panel1_id)
                db.expunge(p)
            finally:
                db.close()
            return p, PanelResult(success=True, user=self._pu(username))

        create_mock.side_effect = slow_create
        with patch("app.services.orders.PanelManager.create_user_on_best_panel", create_mock):
            r1, r2 = await asyncio.gather(provision_order(oid), provision_order(oid))
        self.assertTrue(r1.ok and r2.ok)
        self.assertEqual(create_mock.call_count, 1)

        bot = AsyncMock()
        bot.send_photo = AsyncMock()
        bot.send_message = AsyncMock()
        with patch("app.utils.qr.make_qr", return_value=None):
            d1, d2 = await asyncio.gather(
                deliver_order_if_needed(bot, oid), deliver_order_if_needed(bot, oid)
            )
        self.assertEqual(bot.send_message.await_count, 1, "delivery message must be sent exactly once")
        self.assertEqual(sum(1 for d in (d1, d2) if d), 1)
        c1 = claim_delivery(oid)
        c2 = claim_delivery(oid)
        self.assertFalse(c1[0] and c2[0], "already-delivered order cannot be claimed again")

    async def test_panel_failure_compensates_wallet_once_and_admin_retry_recovers(self):
        pid = create_pending_payment(1001, "zarinpal", 100_000, {"plan_id": self.plan_id})
        settle = confirm_payment(pid, ref_number="ref-fail")
        oid = settle.order_id

        with patch(
            "app.services.orders.PanelManager.create_user_on_best_panel",
            AsyncMock(return_value=(None, PanelResult(success=False, message="همه پنل‌ها ناموفق بودند"))),
        ):
            res = await provision_order(oid)
        self.assertFalse(res.ok)
        self.assertTrue(res.compensated)
        self.assertFalse(compensate_order(oid), "second compensation must be a no-op")

        db = SessionLocal()
        try:
            u = db.query(User).filter(User.telegram_id == 1001).one()
            self.assertEqual(u.balance, 100_000)
            self.assertEqual(db.query(Transaction).filter(Transaction.type == "refund").count(), 1)
            self.assertFalse(retry_order(oid), "refunded orders cannot be retried")
        finally:
            db.close()

    async def test_failed_order_manual_mode_can_be_retried_by_admin(self):
        from app.database import set_setting
        set_setting("compensation_mode", "manual")
        oid = self._paid_order()
        with patch(
            "app.services.orders.PanelManager.create_user_on_best_panel",
            AsyncMock(return_value=(None, PanelResult(success=False, message="timeout"))),
        ):
            res = await provision_order(oid)
        self.assertFalse(res.ok)
        self.assertFalse(res.compensated)
        self.assertTrue(retry_order(oid))

        async def ok_create(plan_id, username, traffic_gb, days, protocol, on_attempt=None):
            db = SessionLocal()
            try:
                p = db.get(Panel, self.panel1_id)
                db.expunge(p)
            finally:
                db.close()
            return p, PanelResult(success=True, user=self._pu(username))

        with patch("app.services.orders.PanelManager.create_user_on_best_panel", side_effect=ok_create):
            res2 = await provision_order(oid)
        self.assertTrue(res2.ok, res2.message)

    async def test_ambiguous_panel_check_does_not_failover_to_another_panel(self):
        oid = self._paid_order()
        db = SessionLocal()
        try:
            o = db.get(Order, oid)
            o.panel_id = self.panel1_id
            db.commit()
            username = o.panel_username
        finally:
            db.close()

        check_mock = AsyncMock(return_value=PanelResult(success=False, message="خطای اتصال: ReadTimeout"))
        create_mock = AsyncMock()
        with patch("app.services.orders.PanelManager.operate_on_panel", check_mock), \
             patch("app.services.orders.PanelManager.create_user_on_best_panel", create_mock):
            res = await provision_order(oid)
        self.assertFalse(res.ok)
        create_mock.assert_not_called()


class RenewalTests(unittest.IsolatedAsyncioTestCase):
    """A renewal must extend the service exactly as far as the customer paid for."""

    GIB = 1024 ** 3

    def setUp(self):
        self._db = temp_db()
        self._db.__enter__()
        self._lic = license_env(vip=True)
        self._lic.__enter__()
        get_or_create_user(2001, "renewer", "Renewer")
        db = SessionLocal()
        try:
            panel = Panel(name="p1", panel_type="marzban", base_url="https://p1.example", is_active=True)
            db.add(panel)
            db.add(Plan(name="Renew", price=100_000, days=30, traffic_gb=20, protocol="vless", is_active=True))
            db.commit()
            self.plan_id = db.query(Plan).first().id
            self.panel_id = panel.id
            cfg = UserConfig(
                user_id=2001, panel_id=self.panel_id, panel_username="renewer",
                plan_name="Renew", expire_at=None, traffic_gb=20, days=30, status="active",
            )
            db.add(cfg)
            db.commit()
            self.config_id = cfg.id
            pay = Payment(user_id=2001, gateway="balance", amount=100_000, status="paid",
                          extra={"plan_id": self.plan_id, "renew_config_id": self.config_id})
            db.add(pay)
            db.commit()
            order = Order(payment_id=pay.id, user_id=2001, plan_id=self.plan_id,
                          renew_config_id=self.config_id, idempotency_key="renew-1",
                          status="provisioning", panel_username="renewer")
            db.add(order)
            db.commit()
            self.order_id = order.id
        finally:
            db.close()

    def tearDown(self):
        self._lic.__exit__(None, None, None)
        self._db.__exit__(None, None, None)

    def _current_user(self, used_gb: float):
        return PanelUser(
            username="renewer", status="active",
            data_limit=20 * self.GIB, used_traffic=int(used_gb * self.GIB),
            expire_at=1_900_000_000, subscription_url="https://sub.example/x", links=[],
        )

    async def test_renewal_without_reset_does_not_shrink_the_quota(self):
        """If the panel refuses reset_traffic, a customer at 18/20 GB must still end up
        with 18 GB used + 20 GB added, not with only the 2 GB that were left."""
        from app.services.renewals import provision_renewal

        captured = {}

        async def fake_operate(panel_id, action, **kw):
            if action == "get_user":
                return PanelResult(success=True, message="ok", user=self._current_user(18))
            if action == "reset_traffic":
                return PanelResult(success=False, message="panel said no")
            if action == "update_user":
                captured.update(kw)
                return PanelResult(success=True, message="ok", user=self._current_user(0))
            return PanelResult(success=True, message="ok")

        with patch("app.services.renewals.PanelManager.operate_on_panel", side_effect=fake_operate):
            res = await provision_renewal(self.order_id, self.config_id)

        self.assertTrue(res.ok, res.message)
        # remaining(2GB) + added(20GB) + still-counted usage(18GB) == 40GB
        self.assertAlmostEqual(captured["traffic_gb"], 40.0, places=2)
        db = SessionLocal()
        try:
            order = db.get(Order, self.order_id)
            self.assertEqual(order.status, "active")
            self.assertIn("without traffic reset", order.last_error or "")
        finally:
            db.close()

    async def test_healthy_renewal_keeps_remaining_quota_plus_purchase(self):
        from app.services.renewals import provision_renewal

        captured = {}

        async def fake_operate(panel_id, action, **kw):
            if action == "get_user":
                return PanelResult(success=True, message="ok", user=self._current_user(18))
            if action == "reset_traffic":
                return PanelResult(success=True, message="ok")
            if action == "update_user":
                captured.update(kw)
                return PanelResult(success=True, message="ok", user=self._current_user(0))
            return PanelResult(success=True, message="ok")

        with patch("app.services.renewals.PanelManager.operate_on_panel", side_effect=fake_operate):
            res = await provision_renewal(self.order_id, self.config_id)

        self.assertTrue(res.ok, res.message)
        self.assertAlmostEqual(captured["traffic_gb"], 22.0, places=2)  # 2 GB left + 20 GB

    async def test_renewal_refuses_a_config_owned_by_someone_else(self):
        from app.services.renewals import provision_renewal

        db = SessionLocal()
        try:
            other = UserConfig(user_id=9999, panel_id=self.panel_id, panel_username="victim",
                               plan_name="x", traffic_gb=1, days=30, status="active")
            db.add(other)
            db.commit()
            victim_cfg = other.id
        finally:
            db.close()

        called = AsyncMock()
        with patch("app.services.renewals.PanelManager.operate_on_panel", called):
            res = await provision_renewal(self.order_id, victim_cfg)
        self.assertFalse(res.ok)
        self.assertIn("مالکیت", res.message)
        called.assert_not_called()


if __name__ == "__main__":
    unittest.main()
