import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from app.database import Payment, SessionLocal, User, set_setting
from app.payments.base import VerifyResponse
from app.payments.manager import get_gateway
from app.services.sales import create_pending_payment
from app.webhook import PaymentWebhookServer
from tests.helpers import temp_db


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def _client(self, settled_calls):
        async def on_settled(pid, settle):
            settled_calls.append((pid, settle))

        srv = PaymentWebhookServer(on_settled=on_settled)
        client = TestClient(TestServer(srv.build_app()))
        await client.start_server()
        return client

    async def test_healthz(self):
        with temp_db():
            client = await self._client([])
            try:
                resp = await client.get("/healthz")
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertEqual(data["status"], "ok")
            finally:
                await client.close()

    async def test_payping_callback_captures_refid_checks_authority_and_settles(self):
        with temp_db():
            db = SessionLocal()
            try:
                db.add(User(telegram_id=1001, balance=0))
                db.commit()
            finally:
                db.close()
            pid = create_pending_payment(1001, "payping", 50_000, {})
            db = SessionLocal()
            try:
                p = db.get(Payment, pid)
                p.authority = "PAYCODE-1"
                db.commit()
            finally:
                db.close()

            settled = []
            client = await self._client(settled)
            real_gw = get_gateway("payping")
            try:
                with patch("app.payments.manager.get_gateway", return_value=real_gw), patch.object(
                    real_gw, "verify_payment", return_value=VerifyResponse(success=True, amount=50_000, ref_number="999111")
                ):
                    # Mismatched payment code must be rejected without settlement
                    bad = await client.post("/callback/payping", data={"clientrefid": str(pid), "code": "WRONG", "refid": "999111"})
                    self.assertEqual(bad.status, 400)
                    self.assertEqual(settled, [])

                    ok = await client.post("/callback/payping", data={"clientrefid": str(pid), "code": "PAYCODE-1", "refid": "999111"})
                    self.assertEqual(ok.status, 200)
                    text = await ok.text()
                    self.assertIn("موفقیت", text)
                    self.assertEqual(len(settled), 1)
                    self.assertEqual(settled[0][0], pid)
                    db = SessionLocal()
                    try:
                        u = db.query(User).filter(User.telegram_id == 1001).one()
                        self.assertEqual(u.balance, 50_000)
                    finally:
                        db.close()
            finally:
                await client.close()

    async def test_nowpayments_ipn_requires_valid_hmac(self):
        with temp_db():
            set_setting("nowpayments_ipn_secret", "top-secret-ipn")
            payload = {"payment_id": 777, "payment_status": "finished", "order_id": "TT-1"}
            canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            sig = hmac.new(b"top-secret-ipn", canonical, hashlib.sha512).hexdigest()
            client = await self._client([])
            try:
                bad = await client.post("/callback/nowpayments", json=payload, headers={"x-nowpayments-sig": "0" * 128})
                self.assertEqual(bad.status, 401)
                good = await client.post("/callback/nowpayments", data=json.dumps(payload), headers={
                    "Content-Type": "application/json", "x-nowpayments-sig": sig,
                })
                # Valid signature, unknown payment -> 404 (not a crash, not a credit)
                self.assertEqual(good.status, 404)
            finally:
                await client.close()

    async def test_nowpayments_ipn_fail_closed_when_secret_missing(self):
        with temp_db():
            set_setting("nowpayments_ipn_secret", "")
            client = await self._client([])
            try:
                resp = await client.post("/callback/nowpayments", json={"payment_id": 1})
                self.assertEqual(resp.status, 400)
            finally:
                await client.close()


if __name__ == "__main__":
    unittest.main()
