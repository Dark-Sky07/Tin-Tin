import hashlib
import hmac
import json
import unittest

import httpx

from app.payments.base import PaymentRequest
from app.payments.crypto import ManualCryptoGateway, NowPaymentsGateway, PlisioGateway, is_valid_trc20_address


class NowPaymentsTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_and_finished_verify_checks_order_and_amount(self):
        def handler(request):
            if request.method == "POST":
                body = json.loads(request.content.decode())
                self.assertEqual(body["order_id"], "TT-77")
                self.assertEqual(body["price_amount"], 5.0)
                self.assertEqual(body["pay_currency"], "usdttrc20")
                return httpx.Response(201, json={
                    "payment_id": 555111, "pay_address": "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
                    "pay_amount": 5.0, "pay_currency": "usdttrc20", "payment_status": "waiting",
                })
            return httpx.Response(200, json={
                "payment_id": 555111, "payment_status": "finished", "order_id": "TT-77",
                "pay_amount": 5.0, "actually_paid": 5.0, "pay_currency": "usdttrc20",
            })

        gw = NowPaymentsGateway("np-key", "https://cb", rate_toman=100_000, transport=httpx.MockTransport(handler))
        res = await gw.create_payment(PaymentRequest(amount=500_000, user_id=1, payment_id=77))
        self.assertTrue(res.success)
        self.assertEqual(res.extra["pay_amount"], 5.0)
        ver = await gw.verify_payment("555111", 500_000, payment_id=77, extra=res.extra)
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "555111")

    async def test_confirmed_status_is_not_treated_as_final(self):
        def handler(request):
            return httpx.Response(200, json={
                "payment_status": "confirmed", "order_id": "TT-77",
                "pay_amount": 5.0, "actually_paid": 5.0, "pay_currency": "usdttrc20",
            })

        gw = NowPaymentsGateway("k", rate_toman=100_000, transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("1", 500_000, payment_id=77)
        self.assertFalse(ver.success)
        self.assertTrue(ver.retryable)

    async def test_partial_payment_and_underpaid_finished_rejected(self):
        for status, paid in (("partially_paid", 2.0), ("finished", 4.0)):
            def handler(request):
                return httpx.Response(200, json={
                    "payment_status": status, "order_id": "TT-77",
                    "pay_amount": 5.0, "actually_paid": paid, "pay_currency": "usdttrc20",
                })

            gw = NowPaymentsGateway("k", rate_toman=100_000, transport=httpx.MockTransport(handler))
            ver = await gw.verify_payment("1", 500_000, payment_id=77)
            self.assertFalse(ver.success, f"{status} underpaid must not succeed")

    async def test_order_id_mismatch_rejected(self):
        def handler(request):
            return httpx.Response(200, json={
                "payment_status": "finished", "order_id": "TT-999",
                "pay_amount": 5.0, "actually_paid": 5.0, "pay_currency": "usdttrc20",
            })

        gw = NowPaymentsGateway("k", rate_toman=100_000, transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("1", 500_000, payment_id=77)
        self.assertFalse(ver.success)

    def test_ipn_hmac_sha512_verification(self):
        payload = {"payment_id": 555111, "payment_status": "finished", "order_id": "TT-77"}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        sig = hmac.new(b"ipn-secret", canonical, hashlib.sha512).hexdigest()
        raw = json.dumps(payload).encode()
        self.assertEqual(NowPaymentsGateway.verify_ipn_signature(raw, sig, "ipn-secret"), payload)
        self.assertIsNone(NowPaymentsGateway.verify_ipn_signature(raw, "bad" * 20, "ipn-secret"))
        self.assertIsNone(NowPaymentsGateway.verify_ipn_signature(raw, sig, ""))


class PlisioTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_invoice_and_completed_verify(self):
        def handler(request):
            if request.url.path.endswith("/invoices/new"):
                self.assertEqual(request.url.params["source_amount"], "5.00")
                self.assertEqual(request.url.params["order_number"], "77")
                self.assertIn("json=true", request.url.params["callback_url"])
                return httpx.Response(200, json={
                    "status": "success",
                    "data": {"txn_id": "txn-abc", "invoice_url": "https://plisio.net/invoice/abc", "amount": "5.0"},
                })
            return httpx.Response(200, json={
                "status": "success",
                "data": {
                    "id": "txn-abc", "status": "completed", "amount": "5.0",
                    "params": {"order_number": "77", "source_amount": "5.00", "amount": "5.0"},
                    "tx_id": ["trx-hash-1"],
                },
            })

        gw = PlisioGateway("pl-key", "https://cb/callback/plisio", rate_toman=100_000, transport=httpx.MockTransport(handler))
        res = await gw.create_payment(PaymentRequest(amount=500_000, user_id=1, payment_id=77))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://plisio.net/invoice/abc")
        ver = await gw.verify_payment("txn-abc", 500_000, payment_id=77, extra=res.extra)
        self.assertTrue(ver.success)

    async def test_confirmed_and_mismatch_are_not_paid(self):
        for status in ("pending", "mismatch"):
            def handler(request):
                return httpx.Response(200, json={
                    "status": "success",
                    "data": {
                        "status": status, "amount": "5.0",
                        "params": {"order_number": "77", "source_amount": "5.00", "amount": "5.0"},
                    },
                })

            gw = PlisioGateway("pl-key", rate_toman=100_000, transport=httpx.MockTransport(handler))
            ver = await gw.verify_payment("txn-abc", 500_000, payment_id=77)
            self.assertFalse(ver.success)


class ManualCryptoTests(unittest.IsolatedAsyncioTestCase):
    async def test_address_validation(self):
        self.assertTrue(is_valid_trc20_address("T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"))
        self.assertFalse(is_valid_trc20_address("0x1234"))
        self.assertFalse(is_valid_trc20_address("TSHORT"))
        gw = ManualCryptoGateway("bad-address", 90_000)
        res = await gw.create_payment(PaymentRequest(amount=100_000, user_id=1))
        self.assertFalse(res.success)


if __name__ == "__main__":
    unittest.main()
