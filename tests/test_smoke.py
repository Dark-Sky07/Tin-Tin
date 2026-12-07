import unittest

from app.payments.base import PaymentRequest
from app.payments.crypto import ManualCryptoGateway
from app.payments.manager import get_gateway
from app.utils.texts import format_days, format_toman, format_traffic


class SmokeTests(unittest.TestCase):
    def test_formatters(self):
        self.assertEqual(format_toman(12500), "12,500 تومان")
        self.assertEqual(format_traffic(0), "نامحدود")
        self.assertEqual(format_days(30), "1 ماه (30 روز)")

    def test_manual_crypto_conversion_and_payment_request(self):
        addr = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
        gateway = ManualCryptoGateway(addr, 100_000)
        result = __import__("asyncio").run(gateway.create_payment(PaymentRequest(amount=250_000, user_id=42)))
        self.assertTrue(result.success)
        self.assertEqual(result.extra["usdt_amount"], 2.5)
        self.assertEqual(result.payment_url, addr)

    def test_balance_gateway_registered(self):
        self.assertIsNotNone(get_gateway("balance"))


if __name__ == "__main__":
    unittest.main()
