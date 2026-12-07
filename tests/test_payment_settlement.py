import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine

from app import database as db_mod
from app import licensing
from app.config import settings
from app.database import (
    DiscountCode, Payment, Plan, SessionLocal, Transaction, User, set_setting,
)
from app.migrations import run_migrations
from app.payments.base import PaymentRequest, VerifyResponse
from app.payments.rial import ZarinPalGateway
from app.services.sales import confirm_payment, create_pending_payment, verify_online_payment
from tests.helpers import temp_db


class SettlementTests(unittest.IsolatedAsyncioTestCase):
    def _user(self, tg_id=1001, balance=0.0, referred_by=None):
        db = SessionLocal()
        try:
            u = User(telegram_id=tg_id, balance=balance, referral_code=f"REF{tg_id}", referred_by=referred_by)
            db.add(u)
            db.commit()
        finally:
            db.close()

    def test_balance_payment_deducts_once_idempotently(self):
        with temp_db():
            self._user(1001, balance=100_000)
            pid = create_pending_payment(1001, "balance", 60_000, {"plan_id": 5})
            r1 = confirm_payment(pid)
            r2 = confirm_payment(pid)
            self.assertTrue(r1.changed)
            self.assertFalse(r2.changed)
            db = SessionLocal()
            try:
                u = db.query(User).filter(User.telegram_id == 1001).one()
                self.assertEqual(u.balance, 40_000)
                self.assertEqual(u.total_spent, 60_000)
                self.assertEqual(db.query(Transaction).count(), 1)
            finally:
                db.close()

    def test_insufficient_balance_marks_failed(self):
        with temp_db():
            self._user(1001, balance=10_000)
            pid = create_pending_payment(1001, "balance", 60_000, {"plan_id": 5})
            r = confirm_payment(pid)
            self.assertFalse(r.changed)
            self.assertEqual(r.status, "failed")
            db = SessionLocal()
            try:
                self.assertEqual(db.get(Payment, pid).status, "failed")
                self.assertEqual(db.query(User).filter(User.telegram_id == 1001).one().balance, 10_000)
            finally:
                db.close()

    def test_manual_topup_credits_wallet(self):
        with temp_db():
            self._user(1001)
            pid = create_pending_payment(1001, "card_simple", 50_000, {})
            r = confirm_payment(pid, ref_number="receipt-ref-1", reviewed_by=999)
            self.assertTrue(r.changed)
            db = SessionLocal()
            try:
                self.assertEqual(db.query(User).filter(User.telegram_id == 1001).one().balance, 50_000)
                row = db.get(Payment, pid)
                self.assertEqual(row.reviewed_by, 999)
                self.assertIsNotNone(row.reviewed_at)
            finally:
                db.close()

    def test_duplicate_provider_ref_across_payments_rejected(self):
        with temp_db():
            self._user(1001)
            self._user(2002)
            p1 = create_pending_payment(1001, "zarinpal", 50_000, {})
            p2 = create_pending_payment(2002, "zarinpal", 50_000, {})
            r1 = confirm_payment(p1, ref_number="REF-SAME")
            r2 = confirm_payment(p2, ref_number="REF-SAME")
            self.assertTrue(r1.changed)
            self.assertFalse(r2.changed)
            self.assertEqual(r2.status, "failed")
            db = SessionLocal()
            try:
                self.assertEqual(db.query(User).filter(User.telegram_id == 1001).one().balance, 50_000)
                self.assertEqual(db.query(User).filter(User.telegram_id == 2002).one().balance, 0)
            finally:
                db.close()

    async def test_concurrent_settlement_only_credits_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = create_engine(f"sqlite:///{Path(tmp) / 'race.db'}", connect_args={"check_same_thread": False})
            orig = SessionLocal.kw.get("bind")
            SessionLocal.configure(bind=engine)
            try:
                run_migrations(engine)
                self._user(1001)
                pid = create_pending_payment(1001, "zarinpal", 75_000, {})
                results = await asyncio.gather(
                    asyncio.to_thread(confirm_payment, pid, "RACE-REF-1"),
                    asyncio.to_thread(confirm_payment, pid, "RACE-REF-1"),
                    asyncio.to_thread(confirm_payment, pid, "RACE-REF-1"),
                )
                self.assertEqual(sum(1 for r in results if r.changed), 1)
                db = SessionLocal()
                try:
                    self.assertEqual(db.query(User).filter(User.telegram_id == 1001).one().balance, 75_000)
                    self.assertEqual(db.query(Transaction).count(), 1)
                finally:
                    db.close()
            finally:
                SessionLocal.configure(bind=orig)
                engine.dispose()

    async def test_verify_online_payment_cooldown_and_settlement(self):
        with temp_db():
            self._user(1001)
            pid = create_pending_payment(1001, "zarinpal", 50_000, {})
            db = SessionLocal()
            try:
                p = db.get(Payment, pid)
                p.authority = "A000999"
                db.commit()
            finally:
                db.close()

            fake = ZarinPalGateway("m", "https://cb")
            with patch("app.payments.manager.get_gateway", return_value=fake), patch.object(
                fake, "verify_payment", return_value=VerifyResponse(success=True, amount=50_000, ref_number="ZP-123")
            ):
                out1 = await verify_online_payment(pid, expected_user_id=1001)
                self.assertTrue(out1.settle.changed)
                # Wrong user cannot query another user's payment
                out2 = await verify_online_payment(pid, expected_user_id=9999)
                self.assertFalse(out2.payment_found)

    def test_discount_usage_and_referral_reward_vip(self):
        priv = Ed25519PrivateKey.generate()
        pub = priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode()
        now = int(time.time())
        token = licensing.sign_license(
            {"v": 1, "lid": "L1", "edition": "VIP", "expires_at": now + 3600, "features": ["*"]}, priv
        )
        with temp_db(), patch.object(settings, "LICENSE_PUBLIC_KEY", pub):
            self.assertTrue(licensing.activate_license(token)[0])
            self._user(5000)  # referrer
            self._user(1001, referred_by=5000)
            set_setting("referral_enabled", "1")
            set_setting("referral_percent", "10")
            db = SessionLocal()
            try:
                dc = DiscountCode(code="OFF10", percent=10, max_uses=1, used_count=0, is_active=True)
                db.add(dc)
                db.commit()
                dc_id = dc.id
            finally:
                db.close()
            pid = create_pending_payment(1001, "zarinpal", 100_000, {"plan_id": 3, "discount_code_id": dc_id})
            r = confirm_payment(pid, ref_number="ZP-DC-1")
            self.assertTrue(r.changed)
            self.assertEqual(r.referrer_id, 5000)
            self.assertEqual(r.referral_bonus, 10_000)
            db = SessionLocal()
            try:
                self.assertEqual(db.get(DiscountCode, dc_id).used_count, 1)
                self.assertEqual(db.query(User).filter(User.telegram_id == 5000).one().balance, 10_000)
                self.assertEqual(db.query(User).filter(User.telegram_id == 1001).one().total_spent, 100_000)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()


class WebhookRouterTests(unittest.TestCase):
    def test_cancelled_payment_detaches_without_session_error(self):
        from app.webhook import _find_payment
        with temp_db():
            from app.database import _seed_defaults
            _seed_defaults()
            pid = create_pending_payment(5001, "zarinpal", 100_000, {"plan_id": 1})
            db = SessionLocal()
            try:
                row = db.get(Payment, pid)
                row.authority = "A00000000000000000000000000000001234"  # set by handler after gateway request
                db.commit()
                auth = row.authority
            finally:
                db.close()
            p, reason = _find_payment("zarinpal", {"Authority": auth, "Status": "NOK"})
            self.assertEqual(reason, "cancelled")
            self.assertIsNotNone(p)
            self.assertEqual(p.id, pid)
            self.assertEqual(p.gateway, "zarinpal")  # readable after session close

    def test_mismatched_authority_is_not_accepted(self):
        from app.webhook import _find_payment
        with temp_db():
            p, _ = _find_payment("zarinpal", {"Authority": "does-not-exist", "Status": "OK"})
            self.assertIsNone(p)
