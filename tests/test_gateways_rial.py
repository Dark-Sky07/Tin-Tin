import json
import unittest
from urllib.parse import parse_qs

import httpx

from app.payments.base import PaymentRequest
from app.payments.rial import (
    IDPayGateway, NextPayGateway, PayirGateway, PaypingGateway, ZarinPalGateway, ZibalGateway,
)


def _req(amount=50_000, pid=77):
    return PaymentRequest(amount=amount, user_id=123, description="خرید تست", payment_id=pid)


class ZarinPalTests(unittest.IsolatedAsyncioTestCase):
    async def test_v4_request_uses_irt_toman_and_verify_codes(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode())
            seen[str(request.url.path)] = body
            if request.url.path.endswith("/request.json"):
                self.assertEqual(str(request.url), "https://payment.zarinpal.com/pg/v4/payment/request.json")
                return httpx.Response(200, json={"data": {"code": 100, "authority": "A000123"}, "errors": []})
            return httpx.Response(200, json={"data": {"code": 100, "ref_id": 998877, "card_pan": "6219**1234"}, "errors": []})

        gw = ZarinPalGateway("merchant-uuid", "https://shop.example/cb", sandbox=False, transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://payment.zarinpal.com/pg/StartPay/A000123")
        self.assertEqual(seen["/pg/v4/payment/request.json"]["amount"], 50_000)
        self.assertEqual(seen["/pg/v4/payment/request.json"]["currency"], "IRT")

        ver = await gw.verify_payment("A000123", 50_000)
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "998877")
        self.assertEqual(seen["/pg/v4/payment/verify.json"]["amount"], 50_000)
        self.assertEqual(seen["/pg/v4/payment/verify.json"]["currency"], "IRT")

    async def test_verify_101_already_verified_and_errors(self):
        def handler(request):
            return httpx.Response(200, json={"data": {"code": 101, "ref_id": 555}, "errors": []})

        gw = ZarinPalGateway("m", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("A1", 10_000)
        self.assertTrue(ver.success)
        self.assertTrue(ver.already_verified)

        def err_handler(request):
            return httpx.Response(400, json={"data": {}, "errors": {"code": -51, "message": "unsuccessful"}})

        gw2 = ZarinPalGateway("m", "https://cb", transport=httpx.MockTransport(err_handler))
        ver2 = await gw2.verify_payment("A1", 10_000)
        self.assertFalse(ver2.success)
        self.assertFalse(ver2.retryable)
        self.assertNotIn("unsuccessful", ver2.message)  # no raw provider dump

    async def test_network_timeout_is_retryable_and_safe(self):
        def handler(request):
            raise httpx.ReadTimeout("timeout at merchant-secret", request=request)

        gw = ZarinPalGateway("merchant-secret", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("A1", 10_000)
        self.assertFalse(ver.success)
        self.assertTrue(ver.retryable)
        self.assertNotIn("merchant-secret", ver.message)

    async def test_missing_callback_rejected_before_http(self):
        gw = ZarinPalGateway("m", "", transport=httpx.MockTransport(lambda r: self.fail("HTTP should not be called")))
        res = await gw.create_payment(_req())
        self.assertFalse(res.success)
        self.assertIn("callback", res.message)


class PayirTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_rial_and_verify_amount_and_factor(self):
        def handler(request):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if request.url.path == "/pg/send":
                self.assertEqual(form["amount"], "500000")  # Rial
                self.assertEqual(form["factorNumber"], "77")
                return httpx.Response(200, json={"status": 1, "token": "tok123"})
            self.assertEqual(set(form.keys()), {"api", "token"})
            return httpx.Response(200, json={"status": 1, "transId": 456789, "amount": "500000", "factorNumber": "77"})

        gw = PayirGateway("key", "https://cb", transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://pay.ir/pg/tok123")
        ver = await gw.verify_payment("tok123", 50_000, order_id="77")
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "456789")

    async def test_underpaid_amount_rejected(self):
        def handler(request):
            return httpx.Response(200, json={"status": 1, "transId": 456, "amount": "100000"})

        gw = PayirGateway("key", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("tok123", 50_000, order_id="77")
        self.assertFalse(ver.success)

    async def test_minimum_1000_toman_enforced(self):
        gw = PayirGateway("key", "https://cb", transport=httpx.MockTransport(lambda r: self.fail()))
        res = await gw.create_payment(_req(500))
        self.assertFalse(res.success)


class NextPayTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_code_minus_one_and_toman_amount(self):
        def handler(request):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if request.url.path.endswith("/token"):
                self.assertEqual(form["amount"], "50000")  # Toman, NOT Rial
                self.assertIn("callback_uri", form)
                self.assertEqual(form["order_id"], "77")
                return httpx.Response(200, json={"code": -1, "trans_id": "uuid-trans-1"})
            self.assertEqual(form["trans_id"], "uuid-trans-1")
            self.assertEqual(form["amount"], "50000")
            return httpx.Response(200, json={"code": 0, "amount": 50000, "Shaparak_Refid": "SHP-99"})

        gw = NextPayGateway("key", "https://cb", transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.authority, "uuid-trans-1")
        self.assertEqual(res.payment_url, "https://nextpay.org/nx/gateway/payment/uuid-trans-1")
        ver = await gw.verify_payment("uuid-trans-1", 50_000, order_id="77")
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "SHP-99")

    async def test_verify_requires_order_id(self):
        gw = NextPayGateway("key", "https://cb", transport=httpx.MockTransport(lambda r: self.fail()))
        ver = await gw.verify_payment("t", 50_000)
        self.assertFalse(ver.success)


class IDPayTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_order_id_rial_headers_and_verify_100_101(self):
        def handler(request):
            self.assertEqual(request.headers["X-API-KEY"], "idpay-key")
            self.assertEqual(request.headers["X-SANDBOX"], "1")
            body = json.loads(request.content.decode())
            if request.url.path == "/v1.1/payment":
                self.assertEqual(body["order_id"], "77")
                self.assertEqual(body["amount"], 500_000)
                self.assertIn("desc", body)
                return httpx.Response(201, json={"id": "tx-id-1", "link": "https://idpay.ir/p/tx-id-1"})
            self.assertEqual(body, {"id": "tx-id-1", "order_id": "77"})
            return httpx.Response(200, json={
                "status": 100, "track_id": "10012", "id": "tx-id-1", "order_id": "77", "amount": "500000",
                "payment": {"card_no": "6219**1234"},
            })

        gw = IDPayGateway("idpay-key", "https://cb", sandbox=True, transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://idpay.ir/p/tx-id-1")
        ver = await gw.verify_payment("tx-id-1", 50_000, order_id="77")
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "10012")

    async def test_order_mismatch_rejected(self):
        def handler(request):
            return httpx.Response(200, json={"status": 100, "track_id": "1", "order_id": "999", "amount": "500000"})

        gw = IDPayGateway("k", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("tx", 50_000, order_id="77")
        self.assertFalse(ver.success)


class ZibalTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_track_id_and_verify_rial_match(self):
        def handler(request):
            body = json.loads(request.content.decode())
            if request.url.path == "/v1/request":
                self.assertEqual(body["amount"], 500_000)
                self.assertEqual(body["orderId"], "77")
                return httpx.Response(200, json={"result": 100, "trackId": 15966442233311, "message": "success"})
            self.assertEqual(body, {"merchant": "zibal", "trackId": 15966442233311})
            return httpx.Response(200, json={"result": 100, "status": 1, "amount": 500_000, "orderId": "77", "refNumber": "REF-1"})

        gw = ZibalGateway("zibal", "https://cb", transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://gateway.zibal.ir/start/15966442233311")
        ver = await gw.verify_payment("15966442233311", 50_000, order_id="77")
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "REF-1")

    async def test_201_falls_back_to_inquiry_for_amount_check(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/v1/verify":
                return httpx.Response(200, json={"result": 201, "message": "already verified"})
            return httpx.Response(200, json={"result": 100, "status": 1, "amount": 500_000, "orderId": "77", "refNumber": "REF-2"})

        gw = ZibalGateway("zibal", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("12345", 50_000, order_id="77")
        self.assertTrue(ver.success)
        self.assertTrue(ver.already_verified)
        self.assertEqual(calls, ["/v1/verify", "/v1/inquiry"])

    async def test_amount_mismatch_rejected(self):
        def handler(request):
            return httpx.Response(200, json={"result": 100, "status": 1, "amount": 100_000, "refNumber": "R"})

        gw = ZibalGateway("zibal", "https://cb", transport=httpx.MockTransport(handler))
        ver = await gw.verify_payment("12345", 50_000, order_id="77")
        self.assertFalse(ver.success)


class PayPingTests(unittest.IsolatedAsyncioTestCase):
    async def test_string_code_and_toman_verify_with_refid(self):
        def handler(request):
            self.assertEqual(request.headers["Authorization"], "Bearer pp-token")
            body = json.loads(request.content.decode())
            if request.url.path == "/v2/pay":
                self.assertEqual(body["amount"], 50_000)  # Toman
                self.assertEqual(body["clientRefId"], "77")
                return httpx.Response(200, json={"code": "abc123xyz"})
            self.assertEqual(body, {"refId": "998877", "amount": 50_000})
            return httpx.Response(200, json={"amount": 50_000, "cardNumber": "6219**1234"})

        gw = PaypingGateway("pp-token", "https://cb", transport=httpx.MockTransport(handler))
        res = await gw.create_payment(_req(50_000))
        self.assertTrue(res.success)
        self.assertEqual(res.payment_url, "https://api.payping.ir/v2/pay/gotoipg/abc123xyz")
        ver = await gw.verify_payment("abc123xyz", 50_000, extra={"refid": "998877"})
        self.assertTrue(ver.success)
        self.assertEqual(ver.ref_number, "998877")

    async def test_verify_without_refid_does_not_call_api(self):
        gw = PaypingGateway("pp-token", "https://cb", transport=httpx.MockTransport(lambda r: self.fail()))
        ver = await gw.verify_payment("abc", 50_000, extra={})
        self.assertFalse(ver.success)
        self.assertTrue(ver.retryable)


if __name__ == "__main__":
    unittest.main()
