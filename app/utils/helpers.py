"""
TinTin VPN Bot - Helpers
"""
import re
import secrets
import string
import time
from datetime import datetime, timezone

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def to_int(value, default: int = 0) -> int:
    """Parse int safely, accepting Persian/Arabic digits and thousands separators."""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    try:
        cleaned = str(value).strip().translate(_FA_DIGITS).replace(",", "").replace("٬", "").replace(" ", "")
        return int(float(cleaned))
    except (TypeError, ValueError):
        return default


def gen_panel_username(telegram_id: int) -> str:
    """Generate unique panel username: tintin_{tgid}_{rand}"""
    alphabet = string.ascii_lowercase + string.digits
    suffix = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"tintin_{telegram_id}_{suffix}"


def gen_order_id(prefix: str = "TT") -> str:
    return f"{prefix}{int(time.time())}{secrets.randbelow(900) + 100}"


def is_admin(telegram_id: int) -> bool:
    from app.config import settings
    from app.database import SessionLocal, User
    admin_ids = getattr(settings, "admin_ids", None) or {settings.ADMIN_ID}
    if telegram_id in admin_ids:
        return True
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.telegram_id == telegram_id).first()
        return bool(u and u.is_admin)
    finally:
        db.close()


def days_left(expire_at) -> int:
    if not expire_at:
        return 9999
    if expire_at.tzinfo is None:
        expire_at = expire_at.replace(tzinfo=timezone.utc)
    delta = expire_at - datetime.now(timezone.utc)
    return delta.days


def format_bytes(num: int) -> str:
    if not num:
        return "0 B"
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(num) < 1024:
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} PB"
