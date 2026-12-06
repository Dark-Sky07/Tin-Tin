"""
TinTin VPN Bot - Crypto Gateways
NowPayments, Plisio, Manual USDT (TRC20)
"""
import logging
import uuid

import httpx

from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse

logger = logging.getLogger(__name__)


class NowPaymentsGateway(PaymentGateway):
    name = "nowpayments"
    display_name = "کریپتو (NowPayments)"
    currency = "USDT"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        """req.amount is in Toman; caller should pass USDT amount via extra or convert before."""
        if not self.api_key:
            return PaymentResponse(success=False, message="NowPayments تنظیم نشده است")
        usdt_amount = req.extra.get("usdt_amount") if req.extra else None
        if not usdt_amount:
            return PaymentResponse(success=False, message="مبلغ USDT مشخص نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.nowpayments.io/v1/payment",
                    json={
                        "price_amount": float(usdt_amount),
                        "price_currency": "usd",
                        "pay_currency": "usdttrc20",
                        "order_id": f"tintin_{req.user_id}_{uuid.uuid4().hex[:8]}",
                        "ipn_callback_url": self.callback_url,
                    },
                    headers={"x-api-key": self.api_key},
                )
                data = resp.json()
                if data.get("payment_id"):
                    return PaymentResponse(
                        success=True,
                        payment_url=data.get("pay_address", ""),
                        authority=str(data["payment_id"]),
                        track_id=str(data["payment_id"]),
                        extra=data,
                    )
                return PaymentResponse(success=False, message=f"خطای NowPayments: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.get(
                    f"https://api.nowpayments.io/v1/payment/{authority}",
                    headers={"x-api-key": self.api_key},
                )
                data = resp.json()
                status = data.get("payment_status", "")
                if status in ("finished", "confirmed"):
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"وضعیت: {status}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class PlisioGateway(PaymentGateway):
    name = "plisio"
    display_name = "کریپتو (Plisio)"
    currency = "USDT"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="Plisio تنظیم نشده است")
        usdt_amount = req.extra.get("usdt_amount") if req.extra else None
        if not usdt_amount:
            return PaymentResponse(success=False, message="مبلغ USDT مشخص نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.plisio.net/api/v1/new_transaction",
                    json={
                        "api_key": self.api_key,
                        "currency": "USDT_TRX",
                        "amount": float(usdt_amount),
                        "callback_url": self.callback_url,
                        "order_name": f"tintin_{req.user_id}",
                    },
                )
                data = resp.json()
                if data.get("status") == "success":
                    d = data.get("data", {})
                    return PaymentResponse(
                        success=True,
                        payment_url=d.get("wallet_addr", ""),
                        authority=d.get("txn_id", ""),
                        track_id=d.get("txn_id", ""),
                        extra=d,
                    )
                return PaymentResponse(success=False, message=f"خطای Plisio: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.get(
                    f"https://api.plisio.net/api/v1/operations/{authority}?api_key={self.api_key}"
                )
                data = resp.json()
                status = data.get("data", {}).get("status", "")
                if status in ("completed", "confirmed"):
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"وضعیت: {status}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class ManualCryptoGateway(PaymentGateway):
    """Manual USDT TRC20: user sends to address, sends receipt, admin verifies."""
    name = "crypto_manual"
    display_name = "USDT دستی (TRC20)"
    currency = "USDT"

    def __init__(self, address: str, rate_toman: float = 90000):
        self.address = address
        self.rate = rate_toman

    def toman_to_usdt(self, toman: float) -> float:
        return round(toman / self.rate, 4) if self.rate else 0

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.address:
            return PaymentResponse(success=False, message="آدرس USDT تنظیم نشده است")
        usdt = self.toman_to_usdt(req.amount)
        return PaymentResponse(
            success=True,
            payment_url=self.address,
            authority=f"manual_{req.user_id}_{uuid.uuid4().hex[:8]}",
            extra={"usdt_amount": usdt, "address": self.address},
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        # Manual verification is done by admin via receipt
        return VerifyResponse(success=False, message="پرداخت دستی نیاز به تایید ادمین دارد")
