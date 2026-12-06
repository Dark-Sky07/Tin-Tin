"""
TinTin VPN Bot - Iranian Rial Gateways
ZarinPal, Payir, NextPay, IDPay, Zibal, Payping

All amounts in Toman. APIs convert to Rial internally where needed.
"""
import logging
import time
import uuid

import httpx

from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse

logger = logging.getLogger(__name__)


class ZarinPalGateway(PaymentGateway):
    name = "zarinpal"
    display_name = "زرین‌پال"

    def __init__(self, merchant_id: str, callback_url: str = ""):
        self.merchant_id = merchant_id
        self.callback_url = callback_url
        self.base = "https://api.zarinpal.com/rest/v3"

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.merchant_id:
            return PaymentResponse(success=False, message="زرین‌پال تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    f"{self.base}/Transaction/request.json",
                    json={
                        "merchant_id": self.merchant_id,
                        "amount": int(req.amount) * 10,  # Toman -> Rial
                        "callback_url": req.callback_url or self.callback_url,
                        "description": req.description,
                        "metadata": {"mobile": "", "email": ""},
                    },
                )
                data = resp.json()
                if data.get("data", {}).get("code") == 100:
                    authority = data["data"]["authority"]
                    url = f"https://www.zarinpal.com/pg/StartPay/{authority}"
                    return PaymentResponse(success=True, payment_url=url, authority=authority)
                return PaymentResponse(success=False, message=f"خطای زرین‌پال: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    f"{self.base}/Transaction/verify.json",
                    json={
                        "merchant_id": self.merchant_id,
                        "amount": int(amount) * 10,
                        "authority": authority,
                    },
                )
                data = resp.json()
                if data.get("data", {}).get("code") in (100, 101):
                    return VerifyResponse(
                        success=True,
                        message="پرداخت تایید شد ✅",
                        amount=amount,
                        ref_number=str(data["data"].get("ref_id", "")),
                    )
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class PayirGateway(PaymentGateway):
    name = "payir"
    display_name = "پی‌یر (Pay.ir)"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="پی‌یر تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://pay.ir/pg/send",
                    data={
                        "api": self.api_key,
                        "amount": int(req.amount) * 10,
                        "redirect": req.callback_url or self.callback_url,
                        "factor": str(int(time.time())),
                    },
                )
                data = resp.json()
                if data.get("status") == 1:
                    token = data["token"]
                    url = f"https://pay.ir/pg/{token}"
                    return PaymentResponse(success=True, payment_url=url, authority=token, track_id=token)
                return PaymentResponse(success=False, message=f"خطای پی‌یر: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://pay.ir/pg/verify",
                    data={"api": self.api_key, "token": authority, "amount": int(amount) * 10},
                )
                data = resp.json()
                if data.get("status") == 1:
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount,
                                          ref_number=str(data.get("transId", "")))
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class NextPayGateway(PaymentGateway):
    name = "nextpay"
    display_name = "نکست‌پی (NextPay)"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="نکست‌پی تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://nextpay.org/nx/gateway/token",
                    data={
                        "api_key": self.api_key,
                        "amount": int(req.amount) * 10,
                        "callback": req.callback_url or self.callback_url,
                        "trans_id": str(uuid.uuid4())[:16],
                        "custom": str(req.user_id),
                    },
                )
                data = resp.json()
                if data.get("code") == 0:
                    token = data["trans_token"]
                    url = f"https://nextpay.org/nx/gateway/payment/{token}"
                    return PaymentResponse(success=True, payment_url=url, authority=token, track_id=token)
                return PaymentResponse(success=False, message=f"خطای نکست‌پی: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://nextpay.org/nx/gateway/verify",
                    data={"api_key": self.api_key, "amount": int(amount) * 10, "trans_token": authority},
                )
                data = resp.json()
                if data.get("code") == 0:
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class IDPayGateway(PaymentGateway):
    name = "idpay"
    display_name = "آیدی‌پی (IDPay)"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="آیدی‌پی تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.idpay.ir/v1.1/payment/request",
                    json={
                        "merchant_id": self.api_key,
                        "amount": int(req.amount) * 10,
                        "callback": req.callback_url or self.callback_url,
                        "description": req.description,
                    },
                    headers={"X-API-KEY": self.api_key, "X-SANDBOX": "0"},
                )
                data = resp.json()
                if data.get("link"):
                    return PaymentResponse(success=True, payment_url=data["link"], authority=data.get("id", ""))
                return PaymentResponse(success=False, message=f"خطای آیدی‌پی: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.idpay.ir/v1.1/payment/verify",
                    json={"id": authority, "order_id": kwargs.get("order_id", "")},
                    headers={"X-API-KEY": self.api_key, "X-SANDBOX": "0"},
                )
                data = resp.json()
                if data.get("status") == 100:
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class ZibalGateway(PaymentGateway):
    name = "zibal"
    display_name = "زیبال (Zibal)"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="زیبال تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://gateway.zibal.ir/v1/request",
                    json={
                        "merchant": self.api_key,
                        "amount": int(req.amount) * 10,
                        "callbackUrl": req.callback_url or self.callback_url,
                        "description": req.description,
                    },
                )
                data = resp.json()
                if data.get("result") == 100:
                    track = data["track"]
                    url = f"https://gateway.zibal.ir/start/{track}"
                    return PaymentResponse(success=True, payment_url=url, authority=str(track), track_id=str(track))
                return PaymentResponse(success=False, message=f"خطای زیبال: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://gateway.zibal.ir/v1/verify",
                    json={"merchant": self.api_key, "track": int(authority) if authority.isdigit() else authority, "amount": int(amount) * 10},
                )
                data = resp.json()
                if data.get("result") == 100:
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))


class PaypingGateway(PaymentGateway):
    name = "payping"
    display_name = "پی‌پینگ (Payping)"

    def __init__(self, api_key: str, callback_url: str = ""):
        self.api_key = api_key
        self.callback_url = callback_url

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="پی‌پینگ تنظیم نشده است")
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.payping.ir/v2/pay",
                    json={
                        "amount": int(req.amount) * 10,
                        "returnUrl": req.callback_url or self.callback_url,
                        "description": req.description,
                        "clientRefId": str(req.user_id),
                    },
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                data = resp.json()
                if data.get("code") == 200:
                    code = data["code"]
                    url = f"https://payping.ir/pay/{code}"
                    return PaymentResponse(success=True, payment_url=url, authority=code)
                return PaymentResponse(success=False, message=f"خطای پی‌پینگ: {data}")
        except Exception as e:
            return PaymentResponse(success=False, message=str(e))

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        try:
            async with httpx.AsyncClient(timeout=30, verify=True) as c:
                resp = await c.post(
                    "https://api.payping.ir/v2/pay/verify",
                    json={"code": authority, "amount": int(amount) * 10, "refNumber": kwargs.get("ref_number", "")},
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                data = resp.json()
                if data.get("code") == 200:
                    return VerifyResponse(success=True, message="پرداخت تایید شد ✅", amount=amount)
                return VerifyResponse(success=False, message=f"تایید ناموفق: {data}")
        except Exception as e:
            return VerifyResponse(success=False, message=str(e))
