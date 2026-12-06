"""
TinTin VPN Bot - Database Layer (SQLAlchemy + SQLite)
"""
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer,
    String, Text, create_engine
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from app.config import settings

logger = logging.getLogger(__name__)

Base = declarative_base()


def _utcnow():
    return datetime.now(timezone.utc)


# ═══════════════════════════════════════════════════════════
# Models
# ═══════════════════════════════════════════════════════════

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(Integer, unique=True, nullable=False, index=True)
    username = Column(String(64), nullable=True)
    first_name = Column(String(128), nullable=True)
    balance = Column(Float, default=0.0)  # Toman
    is_admin = Column(Boolean, default=False)
    is_banned = Column(Boolean, default=False)
    referral_code = Column(String(16), unique=True, nullable=True)
    referred_by = Column(Integer, ForeignKey("users.telegram_id"), nullable=True)
    total_spent = Column(Float, default=0.0)
    total_configs = Column(Integer, default=0)
    created_at = Column(DateTime, default=_utcnow)
    last_seen = Column(DateTime, default=_utcnow)

    configs = relationship("UserConfig", back_populates="user", cascade="all, delete-orphan")
    transactions = relationship("Transaction", back_populates="user", cascade="all, delete-orphan")
    payments = relationship("Payment", back_populates="user", cascade="all, delete-orphan")


class Panel(Base):
    __tablename__ = "panels"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False)
    # marzban | pasarguard | phoenix | alireza | xui
    panel_type = Column(String(32), default="marzban")
    base_url = Column(String(512), nullable=False)
    username = Column(String(128), nullable=True)
    password = Column(String(256), nullable=True)
    api_token = Column(Text, nullable=True)  # for 3x-ui API token
    is_active = Column(Boolean, default=True)
    priority = Column(Integer, default=1)  # lower = higher priority
    max_users = Column(Integer, default=0)  # 0 = unlimited
    current_users = Column(Integer, default=0)
    last_check = Column(DateTime, nullable=True)
    status = Column(String(32), default="unknown")  # online/offline/unknown
    created_at = Column(DateTime, default=_utcnow)

    configs = relationship("UserConfig", back_populates="panel")


class Plan(Base):
    __tablename__ = "plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False)
    description = Column(Text, nullable=True)
    price = Column(Float, default=0.0)  # Toman
    days = Column(Integer, default=30)
    traffic_gb = Column(Float, default=50.0)  # 0 = unlimited
    protocol = Column(String(32), default="vless")  # vless/vmess/trojan/shadowsocks
    is_active = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)
    discount_percent = Column(Float, default=0.0)
    created_at = Column(DateTime, default=_utcnow)

    # Many-to-many with panels via PlanPanel
    plan_panels = relationship("PlanPanel", back_populates="plan", cascade="all, delete-orphan")
    configs = relationship("UserConfig", back_populates="plan")


class PlanPanel(Base):
    __tablename__ = "plan_panels"

    id = Column(Integer, primary_key=True, autoincrement=True)
    plan_id = Column(Integer, ForeignKey("plans.id"), nullable=False)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=False)
    inbound_ids = Column(JSON, nullable=True)  # list of inbound ids/names, null = all
    priority = Column(Integer, default=1)

    plan = relationship("Plan", back_populates="plan_panels")
    panel = relationship("Panel", back_populates=None)


class UserConfig(Base):
    __tablename__ = "user_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.telegram_id"), nullable=False, index=True)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=False)
    plan_id = Column(Integer, ForeignKey("plans.id"), nullable=True)
    panel_username = Column(String(128), nullable=False)  # username/email on panel
    plan_name = Column(String(128), nullable=True)
    traffic_gb = Column(Float, default=0.0)
    days = Column(Integer, default=0)
    expire_at = Column(DateTime, nullable=True)
    status = Column(String(32), default="active")  # active/expired/disabled
    subscription_url = Column(Text, nullable=True)
    config_links = Column(JSON, nullable=True)  # list of vless:// etc
    created_at = Column(DateTime, default=_utcnow)
    last_renewed = Column(DateTime, nullable=True)
    notified_expiry = Column(Boolean, default=False)

    user = relationship("User", back_populates="configs")
    panel = relationship("Panel", back_populates="configs")
    plan = relationship("Plan", back_populates="configs")


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.telegram_id"), nullable=False, index=True)
    amount = Column(Float, nullable=False)  # +charge / -purchase
    type = Column(String(32), nullable=False)  # charge/purchase/refund/bonus/referral
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utcnow)

    user = relationship("User", back_populates="transactions")


class Payment(Base):
    __tablename__ = "payments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.telegram_id"), nullable=False, index=True)
    gateway = Column(String(64), nullable=False)  # zarinpal/payir/card/crypto/...
    amount = Column(Float, nullable=False)
    status = Column(String(32), default="pending")  # pending/paid/failed/expired
    authority = Column(String(256), nullable=True)
    track_id = Column(String(256), nullable=True)
    receipt_url = Column(Text, nullable=True)
    card_number = Column(String(32), nullable=True)
    extra = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=_utcnow)
    paid_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="payments")


class Card(Base):
    __tablename__ = "cards"

    id = Column(Integer, primary_key=True, autoincrement=True)
    card_number = Column(String(32), nullable=False)
    owner_name = Column(String(128), nullable=True)
    bank_name = Column(String(128), nullable=True)
    is_active = Column(Boolean, default=True)
    usage_count = Column(Integer, default=0)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow)


class Setting(Base):
    __tablename__ = "settings"

    key = Column(String(128), primary_key=True)
    value = Column(Text, nullable=True)


class DiscountCode(Base):
    __tablename__ = "discount_codes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(32), unique=True, nullable=False)
    percent = Column(Float, default=10.0)
    max_uses = Column(Integer, default=0)  # 0 = unlimited
    used_count = Column(Integer, default=0)
    expire_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_utcnow)


class Ticket(Base):
    __tablename__ = "tickets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.telegram_id"), nullable=False, index=True)
    subject = Column(String(256), nullable=True)
    message = Column(Text, nullable=False)
    status = Column(String(32), default="open")  # open/answered/closed
    admin_reply = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class License(Base):
    __tablename__ = "licenses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(128), unique=True, nullable=False)
    hwid = Column(String(128), nullable=True)
    expire_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_utcnow)


# ═══════════════════════════════════════════════════════════
# Engine / Session
# ═══════════════════════════════════════════════════════════

engine = create_engine(
    settings.DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {},
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db():
    Base.metadata.create_all(bind=engine)
    logger.info("Database initialized: %s", settings.DATABASE_URL)
    _seed_defaults()


def _seed_defaults():
    """Seed default settings and admin user."""
    db = SessionLocal()
    try:
        defaults = {
            "bot_name": settings.BOT_NAME,
            "support_username": settings.SUPPORT_USERNAME,
            "channel_username": settings.CHANNEL_USERNAME,
            "welcome_text": (
                "👋 سلام! به ربات فروش فیلترشکن TinTin خوش آمدید\n\n"
                "اینجا می‌تونید سریع و خودکار سرویس بخرید و تحویل بگیرید.\n"
                "از منوی پایین انتخاب کنید 👇"
            ),
            "referral_percent": "10",
            "referral_enabled": "1",
            "min_charge_amount": "10000",
            "card_to_card_enabled": "1",
            "card_mode": "simple",  # simple | rotating
            "crypto_enabled": "1",
            "usdt_address": settings.USDT_TRC20_ADDRESS,
            "usdt_rate": "90000",  # Toman per USDT
            "zarinpal_merchant": settings.ZARINPAL_MERCHANT_ID,
            "payir_api": settings.PAYIR_API_KEY,
            "nextpay_api": settings.NEXTPAY_API_KEY,
            "idpay_api": settings.IDPAY_API_KEY,
            "zibal_api": settings.ZIBAL_API_KEY,
            "nowpayments_api": settings.NOWPAYMENTS_API_KEY,
            "plisio_api": settings.PLISIO_API_KEY,
            "maintenance_mode": "0",
            "force_join_enabled": "0",
            "force_join_channel": "",
        }
        for k, v in defaults.items():
            if not db.get(Setting, k):
                db.add(Setting(key=k, value=v))
        db.commit()

        # Ensure admin user exists
        if settings.ADMIN_ID:
            admin = db.query(User).filter(User.telegram_id == settings.ADMIN_ID).first()
            if not admin:
                db.add(User(
                    telegram_id=settings.ADMIN_ID,
                    is_admin=True,
                    balance=0,
                    referral_code=_gen_referral_code(settings.ADMIN_ID),
                ))
                db.commit()
                logger.info("Admin user seeded: %s", settings.ADMIN_ID)
    finally:
        db.close()


def _gen_referral_code(telegram_id: int) -> str:
    import hashlib
    h = hashlib.md5(str(telegram_id).encode()).hexdigest()[:8].upper()
    return h


def get_setting(key: str, default: str = "") -> str:
    db = SessionLocal()
    try:
        row = db.get(Setting, key)
        return row.value if row and row.value is not None else default
    finally:
        db.close()


def set_setting(key: str, value: str):
    db = SessionLocal()
    try:
        row = db.get(Setting, key)
        if row:
            row.value = value
        else:
            db.add(Setting(key=key, value=value))
        db.commit()
    finally:
        db.close()


def get_or_create_user(telegram_id: int, username: str = None, first_name: str = None) -> User:
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == telegram_id).first()
        if not user:
            user = User(
                telegram_id=telegram_id,
                username=username,
                first_name=first_name,
                balance=0,
                referral_code=_gen_referral_code(telegram_id),
                is_admin=(telegram_id == settings.ADMIN_ID),
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        else:
            user.username = username or user.username
            user.first_name = first_name or user.first_name
            user.last_seen = _utcnow()
            db.commit()
            db.refresh(user)
        return user
    finally:
        db.close()
