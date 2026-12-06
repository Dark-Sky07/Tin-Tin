"""
TinTin VPN Bot - Helpers
"""
import random
import string
import time
from datetime import datetime, timezone


def gen_panel_username(telegram_id: int) -> str:
    """Generate unique panel username: tintin_{tgid}_{rand}"""
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"tintin_{telegram_id}_{suffix}"


def gen_order_id(prefix: str = "TT") -> str:
    return f"{prefix}{int(time.time())}{random.randint(100, 999)}"


def is_admin(telegram_id: int) -> bool:
    from app.config import settings
    from app.database import SessionLocal, User
    if telegram_id == settings.ADMIN_ID:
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
