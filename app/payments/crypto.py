"""
TinTin VPN Bot - Crypto Gateways
NowPayments, Plisio, Manual USDT (TRC20)

All internal req.amount / verify amount values are in integer Toman; conversion
to USD uses the configured USDT rate (Toman per 1 USDT).
"""
import hashlib
import hmac
import json
import logging
import re
import uuid
from typing import Any

import httpx

from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse
from app.utils.security import redact

logger = logging.getLogger(__name__)

_NETWORK_MSG = "خطای شبکه در ارتباط با درگاه رمزارز؛ لطفاً کمی بعد دوباره بررسی کنید."
TRC20_RE = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")
_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def is_valid_trc20_address(addr: str) -> bool:
    """Full Base58Check validation for TRON mainnet addresses (version byte 0x41)."""
    addr = (addr or "").strip()
    if not TRC20_RE.match(addr):
        return False
    num = 0
    for ch in addr:
        num = num * 58 + _B58_ALPHABET.index(ch)
    raw = num.to_bytes(25, "big")
    if raw[0] != 0x41:
        return False
    body, checksum = raw[:-4], raw[-4:]
    digest = hashlib.sha256(hashlib.sha256(body).digest()).digest()[:4]
    return hmac.compare_digest(checksum, digest)


class NowPaymentsGateway(PaymentGateway):
    name = "nowpayments"
    display_name = "کریپتو (NowPayments)"
    currency = "USDT"
    BASE = "https://api.nowpayments.io/v1"

    def __init__(self, api_key: str, callback_url: str = "", rate_toman: float = 90000, pay_currency: str = "usdttrc20", transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()
        self.rate = float(rate_toman or 90000)
        self.pay_currency = (pay_currency or "usdttrc20").strip().lower()

    def toman_to_usd(self, toman: float) -> float:
        return round(float(toman) / self.rate, 2) if self.rate > 0 else 0.0

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="NowPayments تنظیم نشده است.")
        if not req.payment_id:
            return PaymentResponse(success=False, message="شناسهٔ سفارش داخلی موجود نیست.")
        usd = req.extra.get("usdt_amount") if req.extra else None
        price_usd = float(usd) if usd else self.toman_to_usd(req.amount)
        if price_usd <= 0:
            return PaymentResponse(success=False, message="نرخ تبدیل USDT معتبر نیست.")
        order_id = f"TT-{req.payment_id}"
        body: dict[str, Any] = {
            "price_amount": price_usd,
            "price_currency": "usd",
            "pay_currency": self.pay_currency,
            "order_id": order_id,
            "order_description": (req.description or "TinTin")[:200],
            "is_fixed_rate": False,
            "is_fee_paid_by_user": False,
        }
        if self.callback_url:
            body["ipn_callback_url"] = self.callback_url
        try:
            async with self._http_client() as c:
                resp = await c.post(
                    f"{self.BASE}/payment",
                    json=body,
                    headers={"x-api-key": self.api_key, "Content-Type": "application/json"},
                )
        except httpx.HTTPError as exc:
            logger.warning("NowPayments create network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code in (200, 201) and isinstance(data, dict) and data.get("payment_id") and data.get("pay_address"):
            pay_amount = float(data.get("pay_amount") or 0)
            return PaymentResponse(
                success=True,
                payment_url=str(data["pay_address"]),
                authority=str(data["payment_id"]),
                track_id=str(data["payment_id"]),
                extra={
                    "pay_address": data["pay_address"],
                    "pay_amount": pay_amount,
                    "pay_currency": data.get("pay_currency", self.pay_currency),
                    "price_amount": price_usd,
                    "order_ref": order_id,
                    "network": "TRC20" if "trc20" in self.pay_currency else self.pay_currency,
                },
            )
        err = data.get("message") if isinstance(data, dict) else None
        logger.warning("NowPayments create failed HTTP=%s msg=%s", resp.status_code, redact(err))
        return PaymentResponse(success=False, message=f"خطای NowPayments (HTTP {resp.status_code}).")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        extra = kwargs.get("extra") or {}
        payment_id = kwargs.get("payment_id") or kwargs.get("order_id")
        try:
            async with self._http_client() as c:
                resp = await c.get(
                    f"{self.BASE}/payment/{authority}",
                    headers={"x-api-key": self.api_key},
                )
        except httpx.HTTPError as exc:
            logger.warning("NowPayments verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        if resp.status_code >= 500:
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        try:
            data = resp.json()
        except ValueError:
            return VerifyResponse(success=False, message="پاسخ نامعتبر NowPayments.", retryable=True)
        if not isinstance(data, dict) or resp.status_code != 200:
            return VerifyResponse(success=False, message="تراکنش در NowPayments یافت نشد.")

        expected_order = str(extra.get("order_ref") or (f"TT-{payment_id}" if payment_id else ""))
        got_order = str(data.get("order_id") or "")
        if expected_order and got_order != expected_order:
            logger.error("NowPayments order mismatch: got=%s expected=%s", got_order, expected_order)
            return VerifyResponse(success=False, message="شناسهٔ سفارش تراکنش رمزارز مطابقت ندارد.")

        status = str(data.get("payment_status") or "").lower()
        pay_amount = float(data.get("pay_amount") or extra.get("pay_amount") or 0)
        actually_paid = float(data.get("actually_paid") or 0)
        pay_currency = str(data.get("pay_currency") or "").lower()
        if pay_currency and pay_currency != self.pay_currency:
            return VerifyResponse(success=False, message="ارز/شبکهٔ واریزی با شبکهٔ درخواستی مطابقت ندارد.")

        if status == "finished":
            if pay_amount > 0 and actually_paid + 1e-8 < pay_amount:
                return VerifyResponse(
                    success=False,
                    message=f"مبلغ واریزی ({actually_paid}) کمتر از مبلغ فاکتور ({pay_amount}) است؛ نیاز به بررسی مدیر دارد.",
                )
            return VerifyResponse(
                success=True, message="پرداخت رمزارز تأیید شد ✅", amount=int(amount),
                ref_number=str(data.get("payment_id") or authority),
                extra={"actually_paid": actually_paid, "pay_amount": pay_amount, "pay_address": data.get("pay_address", "")},
            )
        if status == "partially_paid":
            return VerifyResponse(
                success=False,
                message=f"واریز ناقص است ({actually_paid} از {pay_amount} {pay_currency.upper()}). برای تسویهٔ ما‌به‌التفاوت با پشتیبانی تماس بگیرید.",
            )
        if status in ("failed", "refunded", "expired"):
            return VerifyResponse(success=False, message=f"تراکنش رمزارز ناموفق/منقضی شده است (وضعیت: {status}).")
        # waiting / confirming / confirmed / sending -> NOT final yet (official docs: only finished is final)
        return VerifyResponse(
            success=False,
            message=f"تراکنش هنوز نهایی نشده است (وضعیت: {status or 'waiting'}). پس از تأیید نهایی شبکه دوباره بررسی کنید.",
            retryable=True,
        )

    @staticmethod
    def verify_ipn_signature(raw_body: bytes, signature_header: str, ipn_secret: str) -> dict | None:
        if not ipn_secret or not signature_header:
            return None
        try:
            payload = json.loads(raw_body.decode("utf-8"))
            canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        expected = hmac.new(ipn_secret.encode("utf-8"), canonical, hashlib.sha512).hexdigest()
        if not hmac.compare_digest(expected, signature_header.strip().lower()):
            return None
        return payload if isinstance(payload, dict) else None


class PlisioGateway(PaymentGateway):
    name = "plisio"
    display_name = "کریپتو (Plisio)"
    currency = "USDT"
    BASE = "https://api.plisio.net/api/v1"

    def __init__(self, api_key: str, callback_url: str = "", rate_toman: float = 90000, transport=None):
        super().__init__(transport)
        self.api_key = (api_key or "").strip()
        self.callback_url = (callback_url or "").strip()
        self.rate = float(rate_toman or 90000)

    def toman_to_usd(self, toman: float) -> float:
        return round(float(toman) / self.rate, 2) if self.rate > 0 else 0.0

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.api_key:
            return PaymentResponse(success=False, message="Plisio تنظیم نشده است.")
        if not req.payment_id:
            return PaymentResponse(success=False, message="شناسهٔ سفارش داخلی موجود نیست.")
        usd = req.extra.get("usdt_amount") if req.extra else None
        price_usd = float(usd) if usd else self.toman_to_usd(req.amount)
        if price_usd <= 0:
            return PaymentResponse(success=False, message="نرخ تبدیل USDT معتبر نیست.")
        callback = self.callback_url
        if callback:
            callback += ("&" if "?" in callback else "?") + "json=true"
        params = {
            "api_key": self.api_key,
            "currency": "USDT_TRX",
            "source_currency": "USD",
            "source_amount": f"{price_usd:.2f}",
            "order_number": str(req.payment_id),
            "order_name": (req.description or "TinTin")[:120],
            "expire_min": "60",
        }
        if callback:
            params["callback_url"] = callback
        try:
            async with self._http_client() as c:
                resp = await c.get(f"{self.BASE}/invoices/new", params=params)
        except httpx.HTTPError as exc:
            logger.warning("Plisio create network error: %s", redact(exc))
            return PaymentResponse(success=False, message=_NETWORK_MSG)
        try:
            data = resp.json()
        except ValueError:
            data = {}
        d = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
        if data.get("status") == "success" and d.get("txn_id"):
            return PaymentResponse(
                success=True,
                payment_url=str(d.get("invoice_url") or ""),
                authority=str(d["txn_id"]),
                track_id=str(d["txn_id"]),
                extra={
                    "invoice_url": d.get("invoice_url", ""),
                    "pay_amount": float(d["amount"]) if d.get("amount") else None,
                    "source_amount": price_usd,
                    "wallet_hash": d.get("wallet_hash", ""),
                    "network": "TRC20",
                },
            )
        msg = (d.get("message") or data.get("message") or f"HTTP {resp.status_code}") if isinstance(data, dict) else f"HTTP {resp.status_code}"
        return PaymentResponse(success=False, message=f"خطای Plisio: {redact(msg)[:150]}")

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        extra = kwargs.get("extra") or {}
        payment_id = kwargs.get("payment_id") or kwargs.get("order_id")
        try:
            async with self._http_client() as c:
                resp = await c.get(f"{self.BASE}/operations/{authority}", params={"api_key": self.api_key})
        except httpx.HTTPError as exc:
            logger.warning("Plisio verify network error: %s", redact(exc))
            return VerifyResponse(success=False, message=_NETWORK_MSG, retryable=True)
        try:
            data = resp.json()
        except ValueError:
            return VerifyResponse(success=False, message="پاسخ نامعتبر Plisio.", retryable=True)
        d = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
        if data.get("status") != "success" or not d:
            return VerifyResponse(success=False, message="تراکنش در Plisio یافت نشد.", retryable=(resp.status_code >= 500))

        params = d.get("params") if isinstance(d.get("params"), dict) else {}
        got_order = str(params.get("order_number") or "")
        if payment_id and got_order and got_order != str(payment_id):
            return VerifyResponse(success=False, message="شمارهٔ سفارش Plisio مطابقت ندارد.")
        expected_usd = float(extra.get("source_amount") or self.toman_to_usd(amount))
        got_usd = params.get("source_amount")
        if got_usd is not None and abs(float(got_usd) - expected_usd) > 0.01:
            return VerifyResponse(success=False, message="مبلغ فاکتور Plisio با سفارش مطابقت ندارد.")

        status = str(d.get("status") or "").lower()
        if status == "completed":
            expected_crypto = float(params.get("amount") or extra.get("pay_amount") or 0)
            received_crypto = float(d.get("amount") or 0)
            if expected_crypto > 0 and received_crypto + 1e-8 < expected_crypto:
                return VerifyResponse(success=False, message="مبلغ دریافتی Plisio کمتر از مبلغ فاکتور است.")
            tx_ids = d.get("tx_id") or []
            ref = str(tx_ids[0]) if isinstance(tx_ids, list) and tx_ids else str(d.get("id") or authority)
            return VerifyResponse(
                success=True, message="پرداخت Plisio تأیید شد ✅", amount=int(amount),
                ref_number=f"plisio:{authority}:{ref}",
                extra={"received_crypto": received_crypto, "tx_ids": tx_ids},
            )
        if status in ("mismatch",) or (status == "expired" and float(d.get("amount") or 0) > 0):
            return VerifyResponse(
                success=False,
                message=f"مبلغ واریزی با فاکتور مطابقت ندارد (وضعیت: {status})؛ برای بررسی با پشتیبانی تماس بگیرید.",
            )
        if status in ("cancelled", "cancelled duplicate", "error", "expired"):
            return VerifyResponse(success=False, message=f"فاکتور Plisio باطل/منقضی شده است ({status}).")
        # new / pending / pending internal -> not final ("confirmed" is NOT paid in Plisio)
        return VerifyResponse(
            success=False,
            message=f"پرداخت Plisio هنوز کامل نشده است (وضعیت: {status or 'pending'}).",
            retryable=True,
        )

    @staticmethod
    def verify_callback_signature(raw_body: bytes, verify_hash: str, api_key: str) -> dict | None:
        """Verify Plisio ?json=true callback HMAC-SHA1. Caller must ALSO re-query operations API."""
        if not verify_hash or not api_key:
            return None
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        body_copy = {k: v for k, v in payload.items() if k != "verify_hash"}
        for candidate in (
            json.dumps(body_copy, sort_keys=True),
            json.dumps(body_copy, sort_keys=True, separators=(",", ":")),
            raw_body.decode("utf-8"),
        ):
            digest = hmac.new(api_key.encode("utf-8"), candidate.encode("utf-8"), hashlib.sha1).hexdigest()
            if hmac.compare_digest(digest, verify_hash.strip().lower()):
                return payload
        return None


class ManualCryptoGateway(PaymentGateway):
    """Manual USDT TRC20: user sends to wallet, submits tx hash/receipt, admin verifies."""

    name = "crypto_manual"
    display_name = "USDT دستی (TRC20)"
    currency = "USDT"
    is_manual = True

    def __init__(self, address: str, rate_toman: float = 90000, transport=None):
        super().__init__(transport)
        self.address = (address or "").strip()
        self.rate = float(rate_toman or 90000)

    def toman_to_usdt(self, toman: float) -> float:
        return round(float(toman) / self.rate, 4) if self.rate > 0 else 0.0

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.address:
            return PaymentResponse(success=False, message="آدرس کیف پول USDT تنظیم نشده است.")
        if not is_valid_trc20_address(self.address):
            return PaymentResponse(success=False, message="آدرس کیف پول TRC20 ثبت‌شده نامعتبر است (باید با T شروع و ۳۴ کاراکتر باشد).")
        usdt = self.toman_to_usdt(req.amount)
        return PaymentResponse(
            success=True,
            payment_url=self.address,
            authority=f"manual_{req.payment_id or req.user_id}_{uuid.uuid4().hex[:8]}",
            extra={"usdt_amount": usdt, "address": self.address, "network": "TRC20"},
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        return VerifyResponse(success=False, message="پرداخت دستی پس از ارسال هش تراکنش و تأیید مدیر نهایی می‌شود.")
