"""Payment gateway registry and configuration."""
import logging
from app.database import get_setting
from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse
from app.payments.card import RotatingCardGateway, SimpleCardGateway, get_active_cards
from app.payments.crypto import ManualCryptoGateway, NowPaymentsGateway, PlisioGateway
from app.payments.rial import IDPayGateway, NextPayGateway, PayirGateway, PaypingGateway, ZarinPalGateway, ZibalGateway

logger = logging.getLogger(__name__)

class BalanceGateway(PaymentGateway):
    name = "balance"
    display_name = "کیف پول"
    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        return PaymentResponse(success=True, authority=f"balance_{req.user_id}")
    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=True, amount=amount)


def get_gateway(name: str) -> PaymentGateway | None:
    name = (name or "").lower()
    try:
        if name == "zarinpal": return ZarinPalGateway(get_setting("zarinpal_merchant", ""), get_setting("zarinpal_callback", ""))
        if name == "payir": return PayirGateway(get_setting("payir_api", ""), get_setting("payir_callback", ""))
        if name == "nextpay": return NextPayGateway(get_setting("nextpay_api", ""), get_setting("nextpay_callback", ""))
        if name == "idpay": return IDPayGateway(get_setting("idpay_api", ""), get_setting("idpay_callback", ""))
        if name == "zibal": return ZibalGateway(get_setting("zibal_api", ""), get_setting("zibal_callback", ""))
        if name == "payping": return PaypingGateway(get_setting("payping_api", ""), get_setting("payping_callback", ""))
        if name == "nowpayments": return NowPaymentsGateway(get_setting("nowpayments_api", ""))
        if name == "plisio": return PlisioGateway(get_setting("plisio_api", ""))
        if name == "crypto_manual": return ManualCryptoGateway(get_setting("usdt_address", ""), float(get_setting("usdt_rate", "90000") or 90000))
        if name == "card_simple": return SimpleCardGateway()
        if name == "card_rotating": return RotatingCardGateway()
        if name == "balance": return BalanceGateway()
    except Exception as e:
        logger.warning("get_gateway %s failed: %s", name, e)
    return None


def list_available_gateways() -> list[dict]:
    checks = [("zarinpal", "زرین‌پال", "zarinpal_merchant"), ("payir", "پی‌یر", "payir_api"), ("nextpay", "نکست‌پی", "nextpay_api"), ("idpay", "آیدی‌پی", "idpay_api"), ("zibal", "زیبال", "zibal_api"), ("payping", "پی‌پینگ", "payping_api"), ("nowpayments", "NowPayments (USDT)", "nowpayments_api"), ("plisio", "Plisio (USDT)", "plisio_api"), ("crypto_manual", "USDT دستی TRC20", "usdt_address")]
    result = [{"name": n, "display": d, "configured": bool(get_setting(k, ""))} for n,d,k in checks]
    cards = get_active_cards()
    result.extend([{"name":"card_simple","display":"کارت‌به‌کارت","configured":bool(cards)}, {"name":"card_rotating","display":"کارت‌به‌کارت چرخشی","configured":bool(cards)}])
    return result
