"""
TinTin VPN Bot - Licensing System (Fail-Closed)
FREE edition vs VIP (Licensed) edition.

Security model:
  - NO secret is embedded in this distributed code.
  - Offline licenses are Ed25519-signed tokens (`TNT1.<payload>.<signature>`)
    verified against LICENSE_PUBLIC_KEY. The signing private key stays with the
    vendor (use `python -m app.tools.license_cli` outside the bot deployment).
  - Alternatively, opaque keys can be verified against LICENSE_SERVER_URL over HTTPS.
  - If neither verifier is configured (or verification fails), activation is REJECTED
    and any unverifiable DB record grants only FREE edition.
"""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.config import settings
from app.database import SessionLocal, License, get_setting, set_setting

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "TNT1"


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


class LicenseValidationError(ValueError):
    """Raised when a license fails cryptographic or policy validation."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(part: str) -> bytes:
    if not part or not all(c.isalnum() or c in "-_" for c in part):
        raise LicenseValidationError("قالب کد لایسنس نامعتبر است.")
    pad = "=" * (-len(part) % 4)
    try:
        return base64.urlsafe_b64decode(part + pad)
    except (binascii.Error, ValueError) as exc:
        raise LicenseValidationError("قالب کد لایسنس نامعتبر است.") from exc


def get_hwid() -> str:
    """Stable installation identifier (never derived from secrets in DB)."""
    if settings.INSTANCE_ID:
        return hashlib.sha256(settings.INSTANCE_ID.encode("utf-8")).hexdigest()[:32]
    path = Path(settings.SECRETS_DIR) / "instance_id"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            val = path.read_text(encoding="utf-8").strip()
            if val:
                return val
        val = uuid.uuid4().hex
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(val)
        return val
    except OSError:
        # Read-only fallback: stable per ADMIN_ID + bot username
        seed = f"{settings.ADMIN_ID}:{settings.BOT_USERNAME}"
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _canonical_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sign_license(payload: dict[str, Any], private_key: Ed25519PrivateKey) -> str:
    """Create a TNT1 token. Used by the vendor CLI and tests (never by activation)."""
    body = _b64url_encode(_canonical_payload(payload).encode("utf-8"))
    signing_input = f"{TOKEN_PREFIX}.{body}".encode("ascii")
    sig = private_key.sign(signing_input)
    return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}"


def load_public_key(material: str | None = None) -> Ed25519PublicKey:
    raw = (material if material is not None else settings.license_public_key_material()).strip()
    if not raw:
        raise LicenseValidationError("کلید عمومی لایسنس (LICENSE_PUBLIC_KEY) تنظیم نشده است.")
    try:
        if "-----BEGIN" in raw:
            key = serialization.load_pem_public_key(raw.encode("utf-8"))
            if not isinstance(key, Ed25519PublicKey):
                raise LicenseValidationError("کلید عمومی باید از نوع Ed25519 باشد.")
            return key
        # Accept base64 (raw 32 bytes / 44 chars with '=') or 64-char hex
        try:
            key_bytes = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=False)
        except Exception:
            key_bytes = b""
        if len(key_bytes) != 32 and len(raw) == 64:
            key_bytes = bytes.fromhex(raw)
        if len(key_bytes) != 32:
            raise LicenseValidationError("کلید عمومی Ed25519 نامعتبر است.")
        return Ed25519PublicKey.from_public_bytes(key_bytes)
    except LicenseValidationError:
        raise
    except Exception as exc:
        raise LicenseValidationError("خواندن کلید عمومی لایسنس ناموفق بود.") from exc


def _parse_expiry(value: Any) -> int:
    if isinstance(value, bool):
        raise LicenseValidationError("تاریخ انقضای لایسنس نامعتبر است.")
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            dt = _as_utc(dt)
            return int(dt.timestamp())
        except ValueError:
            pass
        if value.isdigit():
            return int(value)
    raise LicenseValidationError("تاریخ انقضای لایسنس نامعتبر است.")


def verify_offline_token(key: str, hwid: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Verify an Ed25519 TNT1 token. Raises LicenseValidationError on any failure."""
    now = _as_utc(now) or _utcnow()
    parts = (key or "").strip().split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise LicenseValidationError("قالب لایسنس آفلاین نامعتبر است (باید با TNT1 شروع شود).")
    public_key = load_public_key()
    sig = _b64url_decode(parts[2])
    if len(sig) != 64:
        raise LicenseValidationError("امضای لایسنس نامعتبر است.")
    try:
        public_key.verify(sig, f"{TOKEN_PREFIX}.{parts[1]}".encode("ascii"))
    except InvalidSignature as exc:
        raise LicenseValidationError("امضای لایسنس معتبر نیست یا کلید دستکاری شده است.") from exc

    try:
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LicenseValidationError("محتوای لایسنس قابل خواندن نیست.") from exc
    if not isinstance(payload, dict):
        raise LicenseValidationError("محتوای لایسنس نامعتبر است.")
    return _validate_claims(payload, hwid=hwid, now=now)


def _validate_claims(payload: dict[str, Any], hwid: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = _as_utc(now) or _utcnow()
    if payload.get("edition") != Edition.VIP.value:
        raise LicenseValidationError("نسخهٔ لایسنس VIP نیست.")
    lid = payload.get("lid") or payload.get("license_id")
    if not isinstance(lid, str) or not lid.strip():
        raise LicenseValidationError("شناسهٔ لایسنس موجود نیست.")
    exp_ts = _parse_expiry(payload.get("expires_at", payload.get("exp")))
    if now.timestamp() >= exp_ts:
        raise LicenseValidationError("لایسنس منقضی شده است.")
    if payload.get("not_before") is not None:
        nb = _parse_expiry(payload["not_before"])
        if now.timestamp() < nb:
            raise LicenseValidationError("زمان شروع اعتبار این لایسنس هنوز فرا نرسیده است.")
    bound_hwid = payload.get("hwid")
    current_hwid = hwid or get_hwid()
    if bound_hwid:
        if not isinstance(bound_hwid, str) or not hmac.compare_digest(bound_hwid.lower(), current_hwid.lower()):
            raise LicenseValidationError("این لایسنس برای شناسهٔ نصب (HWID) دیگری صادر شده است.")
    feats = payload.get("features", ["*"])
    if not isinstance(feats, list) or not all(isinstance(f, str) for f in feats):
        raise LicenseValidationError("فهرست قابلیت‌های لایسنس نامعتبر است.")
    normalized = dict(payload)
    normalized["lid"] = lid.strip()
    normalized["expires_at"] = exp_ts
    normalized["features"] = feats
    return normalized


def _verify_with_server(key: str, hwid: str, timeout: float = 10.0) -> dict[str, Any]:
    url = settings.LICENSE_SERVER_URL.strip()
    if not url:
        raise LicenseValidationError("آدرس سرور اعتبارسنجی لایسنس تنظیم نشده است.")
    parsed = urlsplit(url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise LicenseValidationError("آدرس سرور لایسنس باید HTTPS باشد.")
    headers = {"Accept": "application/json"}
    if settings.LICENSE_SERVER_TOKEN:
        headers["Authorization"] = f"Bearer {settings.LICENSE_SERVER_TOKEN}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, json={"key": key, "hwid": hwid}, headers=headers)
    except httpx.HTTPError as exc:
        raise LicenseValidationError("ارتباط با سرور اعتبارسنجی لایسنس برقرار نشد.") from exc
    if resp.status_code in (401, 403, 404):
        raise LicenseValidationError("لایسنس نامعتبر یا غیرفعال است.")
    if resp.status_code >= 400:
        raise LicenseValidationError(f"پاسخ نامعتبر سرور لایسنس (HTTP {resp.status_code}).")
    try:
        data = resp.json()
    except ValueError as exc:
        raise LicenseValidationError("پاسخ سرور لایسنس JSON معتبر نیست.") from exc
    if not isinstance(data, dict) or data.get("valid") is not True:
        raise LicenseValidationError(str(data.get("message") or "لایسنس توسط سرور تأیید نشد."))
    # If the server returns a signed TNT1 token and we have a public key, verify it too.
    signed = data.get("signed_token")
    if signed and settings.license_public_key_material():
        return verify_offline_token(str(signed), hwid=hwid)
    return _validate_claims(data, hwid=hwid)


def _claims_to_record_fields(claims: dict[str, Any]) -> dict[str, Any]:
    now = _utcnow().replace(tzinfo=None)
    exp_dt = datetime.fromtimestamp(claims["expires_at"], tz=timezone.utc).replace(tzinfo=None)
    cache_until = None
    if claims.get("source") == "server":
        ttl = max(60, settings.LICENSE_CACHE_TTL)
        cache_until = min(now + timedelta(seconds=ttl), exp_dt)
    return {
        "license_id": claims["lid"],
        "expire_at": exp_dt,
        "verified_at": now,
        "cache_until": cache_until,
        "payload": claims,
    }


def _evaluate_license(lic: License | None, allow_network: bool = True) -> tuple[Edition, dict[str, Any] | None, str]:
    """Evaluate a stored License row. Never trusts is_active alone."""
    if not lic or not lic.is_active:
        return Edition.FREE, None, ""
    now = _utcnow()
    key = (lic.key or "").strip()
    claims = lic.payload if isinstance(lic.payload, dict) else None

    if key.startswith(f"{TOKEN_PREFIX}."):
        try:
            verified = verify_offline_token(key, hwid=lic.hwid or get_hwid(), now=now)
            return Edition.VIP, verified, ""
        except LicenseValidationError as exc:
            return Edition.FREE, None, str(exc)

    if claims and claims.get("source") == "server":
        exp = _as_utc(lic.expire_at)
        if exp and now >= exp:
            return Edition.FREE, None, "لایسنس منقضی شده است."
        cache_until = _as_utc(lic.cache_until)
        if cache_until and now < cache_until:
            return Edition.VIP, claims, ""
        verified_at = _as_utc(lic.verified_at)
        grace_deadline = (verified_at + timedelta(seconds=max(0, settings.LICENSE_OFFLINE_GRACE))) if verified_at else None
        if allow_network and settings.LICENSE_SERVER_URL:
            try:
                fresh = _verify_with_server(key, lic.hwid or get_hwid())
                fresh["source"] = "server"
            except LicenseValidationError as exc:
                # Only network-type failures may use bounded offline grace; explicit rejection revokes.
                if "ارتباط" in str(exc) and grace_deadline and now < grace_deadline:
                    logger.warning("License server unreachable; within offline grace until %s", grace_deadline)
                    return Edition.VIP, claims, ""
                return Edition.FREE, None, str(exc)
            db = SessionLocal()
            try:
                row = db.get(License, lic.id)
                if row:
                    for k, v in _claims_to_record_fields(fresh).items():
                        setattr(row, k, v)
                    db.commit()
            finally:
                db.close()
            return Edition.VIP, fresh, ""
        if grace_deadline and now < grace_deadline and settings.LICENSE_SERVER_URL == "":
            return Edition.FREE, None, "سرور لایسنس پیکربندی نشده است."

    # Legacy/placeholder row without verifiable proof -> fail closed.
    return Edition.FREE, None, "لایسنس فعلی فاقد امضای معتبر است؛ لطفاً دوباره لایسنس معتبر فعال کنید."


def get_edition() -> Edition:
    """Determine current edition from verified DB license (fail-closed)."""
    try:
        db = SessionLocal()
        try:
            lic = db.query(License).filter(License.is_active.is_(True)).order_by(License.id.desc()).first()
            if lic:
                db.expunge(lic)
        finally:
            db.close()
        edition, _, _ = _evaluate_license(lic)
        return edition
    except Exception:
        logger.exception("Failed to read license state; defaulting to FREE")
        return Edition.FREE


def is_vip() -> bool:
    return get_edition() == Edition.VIP


def refresh_license_cache() -> bool:
    """Re-validate cached license with network if server mode is configured.

    Returns True when VIP is active after refresh. Called by the background scheduler.
    """
    db = SessionLocal()
    try:
        lic = db.query(License).filter(License.is_active.is_(True)).order_by(License.id.desc()).first()
        if not lic:
            return False
        key = (lic.key or "").strip()
        if not key or key == "__env__":
            key = (settings.LICENSE_KEY or "").strip()
        if not key:
            return False
        db.expunge(lic)
    finally:
        db.close()
    if settings.LICENSE_SERVER_URL:
        # _evaluate_license refreshes from server when cache_until has passed;
        # force re-check by clearing cache_until first.
        db = SessionLocal()
        try:
            lic = db.query(License).filter(License.is_active.is_(True)).order_by(License.id.desc()).first()
            if lic:
                lic.cache_until = _utcnow().replace(tzinfo=None) - timedelta(seconds=1)
                db.commit()
                db.expunge(lic)
            else:
                return False
        finally:
            db.close()
        edition, _, _ = _evaluate_license(lic, allow_network=True)
        return edition == Edition.VIP
    return get_edition() == Edition.VIP


def _active_claims() -> dict[str, Any] | None:
    db = SessionLocal()
    try:
        lic = db.query(License).filter(License.is_active.is_(True)).order_by(License.id.desc()).first()
        if lic:
            db.expunge(lic)
    finally:
        db.close()
    _, claims, _ = _evaluate_license(lic)
    return claims


def has_feature(feature: str) -> bool:
    required = FEATURES.get(feature, Edition.VIP)
    if required == Edition.FREE:
        return True
    if not is_vip():
        return False
    claims = _active_claims()
    feats = (claims or {}).get("features", ["*"])
    return "*" in feats or feature in feats


def require_vip(feature: str = "") -> str:
    """Return upsell message if VIP required, else empty string."""
    if has_feature(feature) if feature else is_vip():
        return ""
    name = feature or "این قابلیت"
    return (
        f"🔒 {name} فقط در نسخه VIP فعال است.\n\n"
        "برای فعال‌سازی نسخه VIP، از پنل مدیریت بخش «لایسنس» کلید لایسنس معتبر را در پیوی ربات وارد کنید.\n"
        f"شناسهٔ نصب (HWID): <code>{get_hwid()}</code>"
    )


def activate_license(key: str, hwid: str | None = None) -> tuple[bool, str]:
    """Verify and activate a license key. Fails closed if no verifier is configured."""
    # Do NOT .upper(): base64url signatures are case-sensitive.
    key = (key or "").strip()
    if not key or len(key) > 8192:
        return False, "❌ کلید لایسنس خالی یا نامعتبر است."
    current_hwid = hwid or get_hwid()

    if key.startswith(f"{TOKEN_PREFIX}."):
        try:
            claims = verify_offline_token(key, hwid=current_hwid)
            claims["source"] = "offline"
        except LicenseValidationError as exc:
            return False, f"❌ فعال‌سازی لایسنس ناموفق بود: {exc}"
    elif settings.LICENSE_SERVER_URL:
        try:
            claims = _verify_with_server(key, hwid=current_hwid)
            claims["source"] = "server"
        except LicenseValidationError as exc:
            return False, f"❌ فعال‌سازی لایسنس ناموفق بود: {exc}"
    else:
        return False, (
            "❌ فعال‌سازی لایسنس به دلایل امنیتی غیرفعال است (fail-closed).\n"
            "هیچ ابزار اعتبارسنجی تنظیم نشده است. مدیر سیستم باید یکی از این دو را در `.env` تنظیم کند:\n"
            "• `LICENSE_PUBLIC_KEY` برای لایسنس‌های امضاشدهٔ `TNT1...`\n"
            "• `LICENSE_SERVER_URL` برای اعتبارسنجی سمت سرور\n\n"
            f"شناسهٔ نصب (HWID): <code>{current_hwid}</code>"
        )

    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    db = SessionLocal()
    try:
        existing = db.query(License).filter(License.key_hash == key_hash).first()
        if existing and existing.is_active:
            return True, "ℹ️ این لایسنس هم‌اکنون فعال است."

        db.query(License).update({License.is_active: False})
        fields = _claims_to_record_fields(claims)
        stored_key = key if key.startswith(f"{TOKEN_PREFIX}.") else f"srv:{key_hash}"
        lic = License(
            key=stored_key[:512],
            key_hash=key_hash,
            hwid=current_hwid,
            is_active=True,
            **fields,
        )
        db.add(lic)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("License activation DB write failed")
        return False, "❌ خطا در ذخیرهٔ لایسنس در پایگاه داده."
    finally:
        db.close()
    set_setting("license_key", stored_key[:128] if not stored_key.startswith("srv:") else "server-managed")
    logger.info("VIP license activated: license_id=%s expires_at=%s", claims["lid"], fields["expire_at"])
    exp_str = fields["expire_at"].strftime("%Y-%m-%d")
    return True, f"✅ لایسنس VIP با موفقیت فعال شد!\nاعتبار تا: {exp_str}\nهمهٔ قابلیت‌های مجاز باز شد 🎉"


def deactivate_license() -> bool:
    db = SessionLocal()
    try:
        db.query(License).update({License.is_active: False})
        db.commit()
    finally:
        db.close()
    set_setting("license_key", "")
    return True


def get_license_info() -> dict[str, Any]:
    db = SessionLocal()
    try:
        lic = db.query(License).filter(License.is_active.is_(True)).order_by(License.id.desc()).first()
        if lic:
            db.expunge(lic)
    finally:
        db.close()
    edition, claims, error = _evaluate_license(lic)
    return {
        "edition": edition.value,
        "license_id": (claims or {}).get("lid"),
        "key": None,  # never echo full key back to UI
        "expire_at": lic.expire_at if lic and edition == Edition.VIP else None,
        "hwid": (lic.hwid if lic else None) or get_hwid(),
        "source": (claims or {}).get("source"),
        "features": (claims or {}).get("features", []),
        "error": error,
    }
