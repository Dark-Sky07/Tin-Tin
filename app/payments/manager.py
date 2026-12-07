"""Payment gateway registry, callback URL resolution and availability checks."""
import logging

from app.config import settings
from app.database import get_setting
from app.licensing import has_feature
from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse
from app.payments.card import RotatingCardGateway, SimpleCardGateway, get_active_cards
from app.payments.crypto import ManualCryptoGateway, NowPaymentsGateway, PlisioGateway, is_valid_trc20_address
from app.payments.rial import (
    IDPayGateway, NextPayGateway, PayirGateway, PaypingGateway, ZarinPalGateway, ZibalGateway,
)
from app.utils.security import join_base_url, register_secret

logger = logging.getLogger(__name__)

MANUAL_GATEWAYS = {"card_simple", "card_rotating", "crypto_manual"}
CRYPTO_AUTO_GATEWAYS = {"nowpayments", "plisio"}
ONLINE_GATEWAYS = {"zarinpal", "payir", "nextpay", "idpay", "zibal", "payping"} | CRYPTO_AUTO_GATEWAYS

GATEWAY_FEATURES = {
    "zarinpal": "zarinpal",
    "payir": "payir",
    "nextpay": "nextpay",
    "idpay": "idpay",
    "zibal": "zibal",
    "payping": "payping",
    "nowpayments": "crypto_auto",
    "plisio": "crypto_auto",
    "crypto_manual": "crypto_manual",
    "card_simple": "card_simple",
    "card_rotating": "card_rotating",
    "balance": "wallet",
}


class BalanceGateway(PaymentGateway):
    name = "balance"
    display_name = "کیف پول"

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        return PaymentResponse(success=True, authority=f"balance_{req.payment_id or req.user_id}")

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=True, amount=int(amount))


def get_usdt_rate() -> float:
    try:
        rate = float(get_setting("usdt_rate", "90000") or 90000)
        return rate if rate > 0 else 90000.0
    except ValueError:
        return 90000.0


def build_callback_url(gateway_name: str) -> str:
    """Resolve return/webhook URL: per-gateway DB setting -> PUBLIC_BASE_URL -> legacy env."""
    name = (gateway_name or "").lower()
    specific = get_setting(f"{name}_callback", "").strip()
    if specific:
        return specific
    if settings.PUBLIC_BASE_URL:
        return join_base_url(settings.PUBLIC_BASE_URL, f"/callback/{name}")
    if name == "zarinpal" and settings.ZARINPAL_CALLBACK_URL:
        return settings.ZARINPAL_CALLBACK_URL.strip()
    return ""


def _secret(key: str, env_fallback: str = "") -> str:
    val = get_setting(key, "") or env_fallback
    if val:
        register_secret(val)
    return val


def get_gateway(name: str) -> PaymentGateway | None:
    name = (name or "").lower()
    if name == "balance":
        return BalanceGateway()
    try:
        if name == "zarinpal":
            return ZarinPalGateway(_secret("zarinpal_merchant", settings.ZARINPAL_MERCHANT_ID), build_callback_url(name))
        if name == "payir":
            return PayirGateway(_secret("payir_api", settings.PAYIR_API_KEY), build_callback_url(name))
        if name == "nextpay":
            return NextPayGateway(_secret("nextpay_api", settings.NEXTPAY_API_KEY), build_callback_url(name))
        if name == "idpay":
            return IDPayGateway(_secret("idpay_api", settings.IDPAY_API_KEY), build_callback_url(name))
        if name == "zibal":
            return ZibalGateway(_secret("zibal_api", settings.ZIBAL_API_KEY), build_callback_url(name))
        if name == "payping":
            return PaypingGateway(_secret("payping_api", settings.PAYPING_API_KEY), build_callback_url(name))
        if name == "nowpayments":
            return NowPaymentsGateway(_secret("nowpayments_api", settings.NOWPAYMENTS_API_KEY), build_callback_url(name), get_usdt_rate())
        if name == "plisio":
            return PlisioGateway(_secret("plisio_api", settings.PLISIO_API_KEY), build_callback_url(name), get_usdt_rate())
        if name == "crypto_manual":
            return ManualCryptoGateway(get_setting("usdt_address", settings.USDT_TRC20_ADDRESS), get_usdt_rate())
        if name == "card_simple":
            return SimpleCardGateway()
        if name == "card_rotating":
            return RotatingCardGateway()
    except Exception as e:
        logger.warning("get_gateway %s failed: %s", name, e)
    return None


def is_gateway_enabled(name: str) -> bool:
    """Check explicit enable/disable toggle (defaults to enabled for backwards compatibility)."""
    name = (name or "").lower()
    if name in ("card_simple", "card_rotating") and get_setting("card_to_card_enabled", "1") != "1":
        return False
    if name in CRYPTO_AUTO_GATEWAYS | {"crypto_manual"} and get_setting("crypto_enabled", "1") != "1":
        return False
    return get_setting(f"gw_enabled_{name}", "1") == "1"


def gateway_config_issues(name: str) -> list[str]:
    """Return human-readable configuration problems for admin diagnostics."""
    name = (name or "").lower()
    issues: list[str] = []
    feature = GATEWAY_FEATURES.get(name, "")
    if feature and not has_feature(feature):
        issues.append("نیازمند لایسنس VIP")
    secret_keys = {
        "zarinpal": ("zarinpal_merchant", settings.ZARINPAL_MERCHANT_ID),
        "payir": ("payir_api", settings.PAYIR_API_KEY),
        "nextpay": ("nextpay_api", settings.NEXTPAY_API_KEY),
        "idpay": ("idpay_api", settings.IDPAY_API_KEY),
        "zibal": ("zibal_api", settings.ZIBAL_API_KEY),
        "payping": ("payping_api", settings.PAYPING_API_KEY),
        "nowpayments": ("nowpayments_api", settings.NOWPAYMENTS_API_KEY),
        "plisio": ("plisio_api", settings.PLISIO_API_KEY),
    }
    if name in secret_keys:
        k, fallback = secret_keys[name]
        if not (get_setting(k, "") or fallback):
            issues.append("کلید API / مرچنت تنظیم نشده")
        gw = get_gateway(name)
        if gw and gw.requires_callback and not build_callback_url(name):
            issues.append("آدرس بازگشت (callback یا PUBLIC_BASE_URL) تنظیم نشده")
    elif name == "crypto_manual":
        addr = get_setting("usdt_address", settings.USDT_TRC20_ADDRESS)
        if not addr:
            issues.append("آدرس کیف پول USDT تنظیم نشده")
        elif not is_valid_trc20_address(addr):
            issues.append("فرمت آدرس TRC20 نامعتبر است")
    elif name in ("card_simple", "card_rotating"):
        if not get_active_cards():
            issues.append("هیچ کارت فعالی ثبت نشده")
    return issues


def is_gateway_available(name: str) -> bool:
    if not is_gateway_enabled(name):
        return False
    feature = GATEWAY_FEATURES.get(name, "")
    if feature and not has_feature(feature):
        return False
    return not gateway_config_issues(name)


def list_available_gateways() -> list[dict]:
    checks = [
        ("zarinpal", "زرین‌پال"),
        ("payir", "پی‌یر"),
        ("nextpay", "نکست‌پی"),
        ("idpay", "آیدی‌پی"),
        ("zibal", "زیبال"),
        ("payping", "پی‌پینگ"),
        ("nowpayments", "NowPayments (USDT)"),
        ("plisio", "Plisio (USDT)"),
        ("crypto_manual", "USDT دستی TRC20"),
        ("card_simple", "کارت‌به‌کارت"),
        ("card_rotating", "کارت‌به‌کارت چرخشی"),
    ]
    result = []
    for n, d in checks:
        issues = gateway_config_issues(n)
        result.append({
            "name": n,
            "display": d,
            "configured": is_gateway_available(n),
            "enabled": is_gateway_enabled(n),
            "issues": issues,
        })
    return result
