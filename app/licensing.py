"""
TinTin VPN Bot - Licensing System
FREE edition vs VIP (Licensed) edition

FREE features (routine):
  - 1 panel (Marzban family OR 3x-ui)
  - Card-to-card simple payment only
  - Basic buy / wallet / my-configs
  - Max 5 plans
  - No referral, no discount codes, no broadcast
  - No crypto, no online gateways (ZarinPal etc.)
  - No auto-renew, no multi-panel failover
  - TinTin branding

VIP features (all):
  - Unlimited panels, all types
  - All gateways: ZarinPal, Payir, NextPay, IDPay, Zibal, Payping,
    Crypto (NowPayments/Plisio/manual USDT), Card-to-card rotating
  - Referral system, discount codes, wallet bonuses
  - Broadcast, ticket system, advanced stats
  - Auto-renew, expiry notifications, traffic reset scheduler
  - Multi-panel load balancing + failover
  - Custom welcome text, no branding
  - Unlimited plans
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone
from enum import Enum

from app.database import SessionLocal, License, get_setting, set_setting

logger = logging.getLogger(__name__)


class Edition(str, Enum):
    FREE = "FREE"
    VIP = "VIP"


# Feature flags: feature_name -> required edition
FEATURES = {
    # Core (free)
    "basic_buy": Edition.FREE,
    "wallet": Edition.FREE,
    "my_configs": Edition.FREE,
    "card_simple": Edition.FREE,
    "single_panel": Edition.FREE,
    "max_plans_5": Edition.FREE,
    # VIP
    "multi_panel": Edition.VIP,
    "all_panel_types": Edition.VIP,
    "zarinpal": Edition.VIP,
    "payir": Edition.VIP,
    "nextpay": Edition.VIP,
    "idpay": Edition.VIP,
    "zibal": Edition.VIP,
    "payping": Edition.VIP,
    "crypto_auto": Edition.VIP,
    "crypto_manual": Edition.VIP,
    "card_rotating": Edition.VIP,
    "referral": Edition.VIP,
    "discount_codes": Edition.VIP,
    "broadcast": Edition.VIP,
    "tickets": Edition.VIP,
    "auto_renew": Edition.VIP,
    "expiry_notify": Edition.VIP,
    "load_balancing": Edition.VIP,
    "advanced_stats": Edition.VIP,
    "custom_texts": Edition.VIP,
    "unlimited_plans": Edition.VIP,
    "no_branding": Edition.VIP,
}

# License secret (in production, move to server-side verification)
_LICENSE_SECRET = "tintin-vip-secret-2026"


def _make_key(hwid: str, expire_ts: int) -> str:
    """Generate a license key: TNT-XXXXXX-YYYYYY-CHECK"""
    payload = f"{hwid}:{expire_ts}"
    sig = hmac.new(_LICENSE_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:10].upper()
    # Encode expire in base36-ish
    exp_part = hashlib.md5(str(expire_ts).encode()).hexdigest()[:6].upper()
    hwid_part = hashlib.md5(hwid.encode()).hexdigest()[:6].upper()
    return f"TNT-{hwid_part}-{exp_part}-{sig}"


def verify_key_format(key: str) -> bool:
    """Basic format check (real verification should be server-side)."""
    if not key or not key.startswith("TNT-"):
        return False
    parts = key.split("-")
    return len(parts) == 4


def get_edition() -> Edition:
    """Determine current edition from DB license."""
    db = SessionLocal()
    try:
        lic = db.query(License).filter(License.is_active == True).first()
        if not lic:
            return Edition.FREE
        if lic.expire_at:
            exp = lic.expire_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp:
                return Edition.FREE
        return Edition.VIP
    finally:
        db.close()


def is_vip() -> bool:
    return get_edition() == Edition.VIP


def has_feature(feature: str) -> bool:
    required = FEATURES.get(feature, Edition.VIP)
    if required == Edition.FREE:
        return True
    return is_vip()


def require_vip(feature: str = "") -> str:
    """Return upsell message if VIP required, else empty string."""
    if is_vip():
        return ""
    name = feature or "این قابلیت"
    return (
        f"🔒 {name} فقط در نسخه VIP فعال است.\n\n"
        "برای فعال‌سازی نسخه VIP، از پنل مدیریت بخش «لایسنس» کلید لایسنس را وارد کنید.\n"
        "نسخه VIP شامل: همه درگاه‌ها، چند پنل، زیرمجموعه‌گیری، کد تخفیف، برادکست و..."
    )


def activate_license(key: str, hwid: str = "default") -> tuple[bool, str]:
    """Activate a license key. Returns (success, message)."""
    key = (key or "").strip().upper()
    if not verify_key_format(key):
        return False, "❌ فرمت کلید لایسنس نامعتبر است. مثال: TNT-ABCDEF-123456-ABCDEF1234"

    db = SessionLocal()
    try:
        # Check existing
        existing = db.query(License).filter(License.key == key).first()
        if existing and existing.is_active:
            return False, "این کلید قبلاً فعال شده است."

        # In production: verify signature server-side.
        # Here we accept any well-formed key and set 1-year expiry.
        # TODO: Replace with real license server verification.
        from datetime import timedelta
        expire_at = datetime.now(timezone.utc) + timedelta(days=365)

        lic = License(key=key, hwid=hwid, expire_at=expire_at, is_active=True)
        # Deactivate others
        db.query(License).update({License.is_active: False})
        db.add(lic)
        db.commit()
        set_setting("license_key", key)
        logger.info("License activated: %s", key[:12] + "...")
        return True, "✅ لایسنس VIP با موفقیت فعال شد! همه امکانات باز شد 🎉"
    except Exception as e:
        db.rollback()
        logger.exception("License activation failed")
        return False, f"خطا در فعال‌سازی: {e}"
    finally:
        db.close()


def deactivate_license() -> bool:
    db = SessionLocal()
    try:
        db.query(License).update({License.is_active: False})
        db.commit()
        set_setting("license_key", "")
        return True
    finally:
        db.close()


def get_license_info() -> dict:
    db = SessionLocal()
    try:
        lic = db.query(License).filter(License.is_active == True).first()
        if not lic:
            return {"edition": "FREE", "key": None, "expire_at": None}
        return {
            "edition": "VIP",
            "key": lic.key,
            "expire_at": lic.expire_at,
            "hwid": lic.hwid,
        }
    finally:
        db.close()
