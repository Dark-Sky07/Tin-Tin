"""
TinTin VPN Bot - Iranian Rial Gateways
ZarinPal (v4), Pay.ir, NextPay, IDPay (v1.1), Zibal (v1), PayPing (v2)

Currency rules (verified against official provider docs):
  - Internal amount is ALWAYS integer Toman.
  - ZarinPal v4: sends explicit currency="IRT" with Toman amount in BOTH request & verify.
  - Pay.ir: Rial (Toman * 10) in send; verify takes only (api, token) and we check returned amount.
  - NextPay: Toman (default IRT); token success code is -1; verify success code is 0.
  - IDPay: Rial (Toman * 10); requires order_id; verify status 100 (ok) or 101 (already verified).
  - Zibal: Rial (Toman * 10); verify result 100, or 201 -> confirmed via /v1/inquiry.
  - PayPing v2: Toman; create returns string "code"; verify requires refId from return callback.
"""
import logging
from typing import Any

import httpx

from app.config import settings
from app.payments.base import (
    PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse, safe_int, toman_to_rial,
)
from app.utils.security import redact

logger = logging.getLogger(__name__)

_NETWORK_MSG = "خطای شبکه در ارتباط با درگاه؛ لطفاً چند لحظه بعد دوباره بررسی کنید."
_BAD_RESPONSE_MSG = "پاسخ نامعتبر از درگاه دریافت شد."


def _parse_json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


class ZarinPalGateway(PaymentGateway):
    name = "zarinpal"
    display_name = "زرین‌پال"
    requires_callback = True

    ERRORS = {
        -9: "اطلاعات ارسالی به زرین‌پال ناقص یا نامعتبر است (احتمالاً آدرس بازگشت یا مبلغ).",
        -10: "کد مرچنت یا IP پذیرنده در زرین‌پال معتبر نیست.",
        -11: "مرچنت زرین‌پال فعال نیست.",
        -15: "دسترسی پایانهٔ زرین‌پال مسدود شده است.",
        -50: "مبلغ تأیید با مبلغ تراکنش مطابقت ندارد.",
        -51: "پرداخت توسط کاربر انجام نشده یا ناموفق بوده است.",
        -52: "خطای غیرمنتظره در بانک؛ در صورت کسر وجه طی ۷۲ ساعت بازگردانده می‌شود.",
        -53: "شناسهٔ Authority متعلق به این مرچنت نیست.",
        -54: "زمان اعتبار این تراکنش برای تأیید به پایان رسیده است.",
    }

    def __init__(self, merchant_id: str, callback_url: str = "", sandbox: bool | None = None, transport=None):
        super().__init__(transport)
        self.merchant_id = (merchant_id or "").strip()
        self.callback_url = (callback_url or "").strip()
        self.sandbox = settings.ZARINPAL_SANDBOX if sandbox is None else sandbox
        host = "https://sandbox.zarinpal.com" if self.sandbox else "https://payment.zarinpal.com"
        self.api_base = f"{host}/pg/v4/payment"
        self.start_base = f"{host}/pg/StartPay"

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.merchant_id:
            return PaymentResponse(success=False, message="زرین‌پال تنظیم نشده است (کد مرچنت خالی است).")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) زرین‌پال تنظیم نشده است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.api_base}/request.json",
                    json={
                        "merchant_id": self.merchant_id,
                        "currency": "IRT",
                        "amount": int(req.amount),
                        "callback_url": callback,
                        "description": (req.description or "پرداخت TinTin")[:250],
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("ZarinPal request network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        code = safe_int(payload.get("code"))
        authority = payload.get("authority")
        if code == 100 and authority:
            return PaymentResponse(
                success=True,
                payment_url=f"{self.start_base}/{authority}",
                authority=str(authority),
                extra={"sandbox": self.sandbox},
            )
        err_code = self._first_error_code(data)
        logger.warning("ZarinPal request failed HTTP=%s err_code=%s", resp.status_code, err_code)
        return PaymentResponse(success=False, message=f"زرین‌پال: {self.ERRORS.get(err_code, f'خطا (کد {err_code if err_code is not None else resp.status_code})')}")

    @staticmethod
    def _first_error_code(data: dict) -> int | None:
        errs = data.get("errors")
        if isinstance(errs, dict):
            return safe_int(errs.get("code"))
        if isinstance(errs, list) and errs and isinstance(errs[0], dict):
            return safe_int(errs[0].get("code"))
        return None

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        if not self.merchant_id:
            return VerifyResponse(success=False, message="زرین‌پال تنظیم نشده است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.api_base}/verify.json",
                    json={
                        "merchant_id": self.merchant_id,
                        "currency": "IRT",
                        "amount": int(amount),
                        "authority": str(authority),
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("ZarinPal verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        data = _parse_json(resp)
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        code = safe_int(payload.get("code"))
        if code in (100, 101):
            ref_id = str(payload.get("ref_id") or "").strip()
            if not ref_id or ref_id == "0":
                return VerifyResponse(success=False, message="کد پیگیری معتبر از زرین‌پال دریافت نشد.", retryable=True)
            return VerifyResponse(
                success=True,
                message="پرداخت تأیید شد ✅",
                amount=int(amount),
                ref_number=ref_id,
                already_verified=(code == 101),
                extra={"card_pan": payload.get("card_pan", ""), "fee": payload.get("fee")},
            )
        err_code = self._first_error_code(data)
        if err_code is None and resp.status_code >= 500:
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        msg = self.ERRORS.get(err_code, f"تأیید ناموفق (کد {err_code if err_code is not None else resp.status_code})")
        return VerifyResponse(success=False, message=f"زرین‌پال: {msg}", retryable=(err_code == -52))


class PayirGateway(PaymentGateway):
    name = "payir"
    display_name = "پی‌یر (Pay.ir)"
    requires_callback = True
    BASE = "https://pay.ir/pg"

    def __init__(self, api_key: str, callback_url: str = "", transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="پی‌یر تنظیم نشده است.")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) پی‌یر تنظیم نشده است.")
        rial = toman_to_rial(req.amount)
        if rial < 10000:
            return PaymentResponse(success=False, message="حداقل مبلغ پرداخت پی‌یر ۱٬۰۰۰ تومان است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/send",
                    data={
                        "api": self.api_key,
                        "amount": str(rial),
                        "redirect": callback,
                        "factorNumber": str(req.payment_id or ""),
                        "description": (req.description or "")[:255],
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("Pay.ir send network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        if safe_int(data.get("status")) == 1 and data.get("token"):
            token = str(data["token"])
            return PaymentResponse(success=True, payment_url=f"{self.BASE}/{token}", authority=token, track_id=token)
        code = safe_int(data.get("errorCode"), resp.status_code)
        return PaymentResponse(success=False, message=f"خطای پی‌یر (کد {code}).")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        try:
            async with self._http_client() as c:
                # Official pay.ir verify takes ONLY api + token.
                resp = await c.post(f"{self.BASE}/verify", data={"api": self.api_key, "token": str(authority)})
        except httpx.HTTPError as exc:
            logger.warning("Pay.ir verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        data = _parse_json(resp)
        if safe_int(data.get("status")) == 1:
            trans_id = str(data.get("transId") or "").strip()
            returned_rial = safe_int(data.get("amount"))
            expected_rial = toman_to_rial(amount)
            # Pay.ir may include payer-side fee in `amount`; never accept LESS than expected.
            if returned_rial is not None and returned_rial < expected_rial:
                logger.error("Pay.ir amount mismatch: got %s expected >= %s", returned_rial, expected_rial)
                return VerifyResponse(success=False, message="مبلغ پرداخت‌شده کمتر از مبلغ سفارش است.")
            factor = str(data.get("factorNumber") or "").strip()
            expected_order = str(kwargs.get("order_id") or "").strip()
            if factor and expected_order and factor != expected_order:
                return VerifyResponse(success=False, message="شمارهٔ فاکتور تراکنش با سفارش مطابقت ندارد.")
            if not trans_id:
                return VerifyResponse(success=False, message="شناسهٔ transId از پی‌یر دریافت نشد.", retryable=True)
            return VerifyResponse(
                success=True, message="پرداخت تأیید شد ✅", amount=int(amount),
                ref_number=trans_id, extra={"card_number": data.get("cardNumber", "")},
            )
        code = safe_int(data.get("errorCode"), resp.status_code)
        return VerifyResponse(success=False, message=f"پرداخت در پی‌یر تأیید نشد (کد {code}).", retryable=(resp.status_code >= 500))


class NextPayGateway(PaymentGateway):
    name = "nextpay"
    display_name = "نکست‌پی (NextPay)"
    requires_callback = True
    BASE = "https://nextpay.org/nx/gateway"

    def __init__(self, api_key: str, callback_url: str = "", transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="نکست‌پی تنظیم نشده است.")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) نکست‌پی تنظیم نشده است.")
        if not req.payment_id:
            return PaymentResponse(success=False, message="شناسهٔ سفارش داخلی موجود نیست.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/token",
                    data={
                        "api_key": self.api_key,
                        "order_id": str(req.payment_id),
                        "amount": str(int(req.amount)),  # Toman (default currency IRT)
                        "callback_uri": callback,
                        "auto_verify": "no",
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("NextPay token network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        code = safe_int(data.get("code"))
        trans_id = data.get("trans_id")
        # Official NextPay REST docs: code == -1 means token issued successfully!
        if code == -1 and trans_id:
            return PaymentResponse(
                success=True,
                payment_url=f"{self.BASE}/payment/{trans_id}",
                authority=str(trans_id),
                track_id=str(trans_id),
            )
        return PaymentResponse(success=False, message=f"خطای نکست‌پی در صدور توکن (کد {code}).")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        order_id = str(kwargs.get("order_id") or "").strip()
        if not order_id:
            return VerifyResponse(success=False, message="شناسهٔ سفارش برای استعلام نکست‌پی الزامی است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/verify",
                    data={
                        "api_key": self.api_key,
                        "order_id": order_id,
                        "amount": str(int(amount)),  # Toman
                        "trans_id": str(authority),
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("NextPay verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        data = _parse_json(resp)
        code = safe_int(data.get("code"))
        if code == 0:
            ret_amount = safe_int(data.get("amount"))
            if ret_amount is not None and ret_amount < int(amount):
                return VerifyResponse(success=False, message="مبلغ تأییدشدهٔ نکست‌پی کمتر از مبلغ سفارش است.")
            ref = str(data.get("Shaparak_Refid") or data.get("ref_id") or f"{order_id}:{authority}")
            return VerifyResponse(
                success=True, message="پرداخت تأیید شد ✅", amount=int(amount),
                ref_number=ref, extra={"card_holder": data.get("card_holder", "")},
            )
        # -1 = waiting for payment / not paid yet
        retryable = code in (-1, -2) or resp.status_code >= 500
        return VerifyResponse(success=False, message=f"تراکنش در نکست‌پی هنوز تأیید نشده است (کد {code}).", retryable=retryable)


class IDPayGateway(PaymentGateway):
    name = "idpay"
    display_name = "آیدی‌پی (IDPay)"
    requires_callback = True
    BASE = "https://api.idpay.ir/v1.1/payment"

    ERRORS = {
        11: "کاربر مسدود شده است.",
        12: "کلید API آیدی‌پی یافت نشد.",
        13: "IP سرور با IP ثبت‌شده در آیدی‌پی مطابقت ندارد.",
        14: "وب‌سرویس آیدی‌پی تأیید نشده است.",
        21: "حساب بانکی متصل به آیدی‌پی تأیید نشده است.",
        23: "آدرس بازگشت (callback) با دامنهٔ ثبت‌شده مطابقت ندارد.",
        34: "مبلغ از حداقل مجاز آیدی‌پی کمتر است.",
        36: "مبلغ از حداکثر مجاز آیدی‌پی بیشتر است.",
        53: "تأیید پرداخت در وضعیت فعلی امکان‌پذیر نیست.",
        54: "مهلت ۱۰ دقیقه‌ای تأیید پرداخت به پایان رسیده است.",
    }

    def __init__(self, api_key: str, callback_url: str = "", sandbox: bool | None = None, transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()
        self.sandbox = settings.IDPAY_SANDBOX if sandbox is None else sandbox

    def _headers(self) -> dict:
        return {
            "X-API-KEY": self.api_key,
            "X-SANDBOX": "1" if self.sandbox else "0",
            "Content-Type": "application/json",
        }

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="آیدی‌پی تنظیم نشده است.")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) آیدی‌پی تنظیم نشده است.")
        if not req.payment_id:
            return PaymentResponse(success=False, message="شناسهٔ سفارش داخلی موجود نیست.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}",
                    json={
                        "order_id": str(req.payment_id),
                        "amount": toman_to_rial(req.amount),
                        "callback": callback,
                        "desc": (req.description or "")[:255],
                    },
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            logger.warning("IDPay request network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        if resp.status_code in (200, 201) and data.get("id") and data.get("link"):
            return PaymentResponse(
                success=True, payment_url=str(data["link"]), authority=str(data["id"]),
                track_id=str(data.get("track_id") or ""), extra={"sandbox": self.sandbox},
            )
        err_code = safe_int(data.get("error_code"))
        msg = self.ERRORS.get(err_code, f"خطا (کد {err_code if err_code is not None else resp.status_code})")
        return PaymentResponse(success=False, message=f"آیدی‌پی: {msg}")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        order_id = str(kwargs.get("order_id") or "").strip()
        if not order_id:
            return VerifyResponse(success=False, message="شناسهٔ سفارش برای استعلام آیدی‌پی الزامی است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/verify",
                    json={"id": str(authority), "order_id": order_id},
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            logger.warning("IDPay verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        data = _parse_json(resp)
        status = safe_int(data.get("status"))
        if status in (100, 101):
            if str(data.get("order_id") or "") != order_id:
                return VerifyResponse(success=False, message="شمارهٔ سفارش آیدی‌پی مطابقت ندارد.")
            ret_rial = safe_int(data.get("amount"))
            if ret_rial is not None and ret_rial < toman_to_rial(amount):
                return VerifyResponse(success=False, message="مبلغ پرداخت‌شده کمتر از مبلغ سفارش است.")
            track_id = str(data.get("track_id") or "").strip()
            if not track_id:
                return VerifyResponse(success=False, message="کد رهگیری آیدی‌پی دریافت نشد.", retryable=True)
            pay_info = data.get("payment") if isinstance(data.get("payment"), dict) else {}
            return VerifyResponse(
                success=True, message="پرداخت تأیید شد ✅", amount=int(amount),
                ref_number=track_id, already_verified=(status == 101),
                extra={"card_no": pay_info.get("card_no", ""), "hashed_card_no": pay_info.get("hashed_card_no", "")},
            )
        err_code = safe_int(data.get("error_code"))
        msg = self.ERRORS.get(err_code, f"پرداخت هنوز تأیید نشده است (وضعیت {status if status is not None else resp.status_code})")
        return VerifyResponse(success=False, message=f"آیدی‌پی: {msg}", retryable=(status in (1, 10) or resp.status_code >= 500))


class ZibalGateway(PaymentGateway):
    name = "zibal"
    display_name = "زیبال (Zibal)"
    requires_callback = True
    BASE = "https://gateway.zibal.ir"

    def __init__(self, api_key: str, callback_url: str = "", transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="زیبال تنظیم نشده است.")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) زیبال تنظیم نشده است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/v1/request",
                    json={
                        "merchant": self.api_key,
                        "amount": toman_to_rial(req.amount),
                        "callbackUrl": callback,
                        "description": (req.description or "")[:255],
                        "orderId": str(req.payment_id or ""),
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("Zibal request network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        track_id = data.get("trackId")
        if safe_int(data.get("result")) == 100 and track_id is not None:
            return PaymentResponse(
                success=True,
                payment_url=f"{self.BASE}/start/{track_id}",
                authority=str(track_id),
                track_id=str(track_id),
            )
        code = safe_int(data.get("result"), resp.status_code)
        return PaymentResponse(success=False, message=f"خطای زیبال (کد {code}).")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        track_id = safe_int(authority)
        if track_id is None:
            return VerifyResponse(success=False, message="شناسهٔ trackId زیبال نامعتبر است.")
        expected_rial = toman_to_rial(amount)
        order_id = str(kwargs.get("order_id") or "").strip()
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/v1/verify",
                    json={"merchant": self.api_key, "trackId": track_id},
                )
                data = _parse_json(resp)
                result = safe_int(data.get("result"))
                if result == 201:
                    # Already verified: 201 omits amount -> confirm amount/status via inquiry.
                    inq = await c.post(
                        f"{self.BASE}/v1/inquiry",
                        json={"merchant": self.api_key, "trackId": track_id},
                    )
                    data = _parse_json(inq)
                    result = safe_int(data.get("result"))
                    if result != 100:
                        return VerifyResponse(success=False, message="استعلام تراکنش تأییدشدهٔ زیبال ناموفق بود.", retryable=True)
                    already = True
                elif result == 100:
                    already = False
                elif result == 202:
                    return VerifyResponse(success=False, message="سفارش در زیبال پرداخت نشده یا ناموفق بوده است.", retryable=True)
                else:
                    return VerifyResponse(
                        success=False, message=f"تأیید زیبال ناموفق بود (کد {result if result is not None else resp.status_code}).",
                        retryable=(resp.status_code >= 500),
                    )
        except httpx.HTTPError as exc:
            logger.warning("Zibal verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)

        ret_rial = safe_int(data.get("amount"))
        if ret_rial is not None and ret_rial != expected_rial:
            logger.error("Zibal amount mismatch trackId=%s got=%s expected=%s", track_id, ret_rial, expected_rial)
            return VerifyResponse(success=False, message="مبلغ تراکنش زیبال با مبلغ سفارش مطابقت ندارد.")
        ret_order = str(data.get("orderId") or "").strip()
        if ret_order and order_id and ret_order != order_id:
            return VerifyResponse(success=False, message="شمارهٔ سفارش زیبال مطابقت ندارد.")
        # status 1 = paid (and -1/2 etc. pending/refunded states exist); if present require paid.
        st = safe_int(data.get("status"))
        if st is not None and st not in (1, 2):  # 1=paid, 2=paid/verified in some docs
            return VerifyResponse(success=False, message=f"وضعیت تراکنش زیبال نهایی نیست (status={st}).", retryable=True)
        ref = str(data.get("refNumber") or "").strip() or str(track_id)
        return VerifyResponse(
            success=True, message="پرداخت تأیید شد ✅", amount=int(amount),
            ref_number=ref, already_verified=already, extra={"card_number": data.get("cardNumber", "")},
        )


class PaypingGateway(PaymentGateway):
    name = "payping"
    display_name = "پی‌پینگ (PayPing)"
    requires_callback = True
    BASE = "https://api.payping.ir/v2/pay"

    def __init__(self, api_key: str, callback_url: str = "", transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="پی‌پینگ تنظیم نشده است.")
        callback = req.callback_url or self.callback_url
        if not callback:
            return PaymentResponse(success=False, message="آدرس بازگشت (callback) پی‌پینگ تنظیم نشده است.")
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}",
                    json={
                        "amount": int(req.amount),  # PayPing uses Toman across all APIs
                        "returnUrl": callback,
                        "description": (req.description or "")[:255],
                        "clientRefId": str(req.payment_id or ""),
                        "payerIdentity": str(req.user_id),
                    },
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            logger.warning("PayPing create network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        data = _parse_json(resp)
        code = data.get("code")
        # Official PayPing v2 returns {"code": "xxxx"} (a string payment code, NOT 200).
        if resp.status_code in (200, 201) and isinstance(code, str) and code.strip():
            code = code.strip()
            return PaymentResponse(
                success=True,
                payment_url=f"{self.BASE}/gotoipg/{code}",
                authority=code,
                track_id=code,
            )
        return PaymentResponse(success=False, message=f"خطای پی‌پینگ در ساخت پرداخت (HTTP {resp.status_code}).")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        extra = kwargs.get("extra") or {}
        ref_id = str(kwargs.get("ref_number") or extra.get("refid") or "").strip()
        if not ref_id:
            return VerifyResponse(
                success=False,
                message="کد پیگیری (refId) پی‌پینگ هنوز دریافت نشده است؛ ابتدا پرداخت را کامل و به سایت بازگردید.",
                retryable=True,
            )
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/verify",
                    json={"refId": ref_id, "amount": int(amount)},  # Toman
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            logger.warning("PayPing verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        if resp.status_code == 200:
            data = _parse_json(resp)
            ret_amount = safe_int(data.get("amount"))
            if ret_amount is not None and ret_amount < int(amount):
                return VerifyResponse(success=False, message="مبلغ تأییدشدهٔ پی‌پینگ کمتر از مبلغ سفارش است.")
            return VerifyResponse(
                success=True, message="پرداخت تأیید شد ✅", amount=int(amount),
                ref_number=ref_id, extra={"card_number": data.get("cardNumber", ""), "card_hash": data.get("cardHashPan", "")},
            )
        return VerifyResponse(
            success=False, message=f"تأیید پی‌پینگ ناموفق بود (HTTP {resp.status_code}).",
            retryable=(resp.status_code in (202, 429, 500, 502, 503, 504)),
        )
