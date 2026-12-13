"""
TinTin VPN Bot - Database Layer (SQLAlchemy + SQLite)
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer,
    String, Text, create_engine
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from app.config import settings
from app.utils.security import EncryptedString, EncryptedText, get_cipher, redact, register_secret

logger = logging.getLogger(__name__)

# Setting keys whose values must be encrypted at rest in the settings table.
SECRET_SETTING_KEYS = {
    "zarinpal_merchant",
    "payir_api",
    "nextpay_api",
    "idpay_api",
    "zibal_api",
    "payping_api",
    "nowpayments_api",
    "plisio_api",
    "nowpayments_ipn_secret",
    "license_server_token",
}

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
    password = Column(EncryptedString(512), nullable=True)
    api_token = Column(EncryptedText, nullable=True)  # for 3x-ui API token
    subscription_base_url = Column(String(512), nullable=True)  # optional public sub URL override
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
    used_gb = Column(Float, default=0.0)
    last_synced = Column(DateTime, nullable=True)
    auto_renew = Column(Boolean, default=False)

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
    # pending/paid/failed/expired - indexed: reconciliation scans by status every few minutes
    status = Column(String(32), default="pending", index=True)
    authority = Column(String(256), nullable=True)
    track_id = Column(String(256), nullable=True)
    provider_ref = Column(String(160), nullable=True, index=True)  # unique verified provider tx ref
    receipt_url = Column(Text, nullable=True)
    receipt_file_id = Column(String(256), nullable=True)
    receipt_unique_id = Column(String(128), nullable=True, index=True)  # Telegram file_unique_id (catches forwards)
    receipt_type = Column(String(32), nullable=True)  # photo / document / text
    receipt_note = Column(Text, nullable=True)
    receipt_hash = Column(String(128), nullable=True, index=True)  # normalized txid / bank ref hash
    submitted_at = Column(DateTime, nullable=True)
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    reject_reason = Column(Text, nullable=True)
    card_number = Column(String(32), nullable=True)
    extra = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)
    paid_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="payments")
    order = relationship("Order", back_populates="payment", uselist=False, cascade="all, delete-orphan")


class Order(Base):
    """Order state machine bridging settled Payment -> Panel account -> UserConfig.

    States:
      pending_payment       -> created at checkout, awaiting settlement
      provisioning          -> payment settled, external panel call in flight
      provisioned_unsynced  -> panel account exists (snapshot saved), DB UserConfig sync pending
      active                -> UserConfig persisted
      failed                -> provisioning failed on all panels
      refunded              -> compensated to user wallet (exactly once)
    """
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.telegram_id"), nullable=False, index=True)
    plan_id = Column(Integer, ForeignKey("plans.id"), nullable=True)
    renew_config_id = Column(Integer, ForeignKey("user_configs.id"), nullable=True)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=True)
    panel_username = Column(String(128), nullable=True)
    idempotency_key = Column(String(128), unique=True, nullable=False)
    status = Column(String(32), default="pending_payment", nullable=False, index=True)
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(Text, nullable=True)
    panel_snapshot = Column(JSON, nullable=True)
    config_id = Column(Integer, ForeignKey("user_configs.id"), nullable=True)
    delivered = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)

    payment = relationship("Payment", back_populates="order")
    config = relationship("UserConfig", foreign_keys=[config_id])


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


class TicketMessage(Base):
    __tablename__ = "ticket_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), nullable=False, index=True)
    sender_id = Column(Integer, nullable=False)
    is_admin = Column(Boolean, default=False, nullable=False)
    body = Column(Text, nullable=False)
    file_id = Column(String(256), nullable=True)
    file_type = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=_utcnow)

    ticket = relationship("Ticket", backref="messages")


class License(Base):
    __tablename__ = "licenses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(512), unique=True, nullable=False)
    key_hash = Column(String(64), unique=True, nullable=True, index=True)
    license_id = Column(String(128), nullable=True)
    hwid = Column(String(128), nullable=True)
    expire_at = Column(DateTime, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    cache_until = Column(DateTime, nullable=True)
    payload = Column(JSON, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_utcnow)


# ═══════════════════════════════════════════════════════════
# Engine / Session
# ═══════════════════════════════════════════════════════════

IS_SQLITE = "sqlite" in settings.DATABASE_URL


# WAL is a database-wide, persistent setting, so it only needs to be applied once.
# Setting it on every connection would take a write lock on each checkout for no gain.
_WAL_ENSURED = False


def _sqlite_on_connect(dbapi_connection, _record) -> None:
    """SQLite ships with foreign keys OFF; without this every REFERENCES is decorative.

    Enforcing them turns a class of silent corruption (configs pointing at deleted
    users, orders whose payment vanished) into an error at write time.
    """
    global _WAL_ENSURED
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=20000")   # wait for a competing writer
        if not _WAL_ENSURED:
            mode = cursor.execute("PRAGMA journal_mode=WAL").fetchone()
            _WAL_ENSURED = bool(mode) and str(mode[0]).lower() == "wal"
    finally:
        cursor.close()


# SQLite serialises writers itself (WAL + busy_timeout), so a deeper pool than the
# QueuePool default (5+10) is safe and prevents pool-exhaustion timeouts when several
# users hit DB-backed handlers while an admin runs an expensive to_thread report.
_POOL_ARGS = (
    {"pool_size": 20, "max_overflow": 30, "pool_timeout": 30, "pool_pre_ping": True}
    if IS_SQLITE else
    {"pool_size": 10, "max_overflow": 20, "pool_timeout": 30, "pool_pre_ping": True,
     "pool_recycle": 1800}
)

engine = create_engine(
    settings.DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False, "timeout": 20} if IS_SQLITE else {},
    **_POOL_ARGS,
)
if IS_SQLITE:
    from sqlalchemy import event
    event.listen(engine, "connect", _sqlite_on_connect)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)


def init_db():
    for sec in (
        settings.BOT_TOKEN,
        settings.ZARINPAL_MERCHANT_ID,
        settings.PAYIR_API_KEY,
        settings.NEXTPAY_API_KEY,
        settings.IDPAY_API_KEY,
        settings.ZIBAL_API_KEY,
        settings.PAYPING_API_KEY,
        settings.NOWPAYMENTS_API_KEY,
        settings.PLISIO_API_KEY,
    ):
        register_secret(sec)
    if settings.AUTO_MIGRATE:
        from app.migrations import run_migrations
        run_migrations(engine)
    else:
        Base.metadata.create_all(bind=engine)
    logger.info("Database initialized: %s", redact(settings.DATABASE_URL))
    _seed_defaults()
    if settings.LICENSE_KEY:
        from app.licensing import activate_license, get_edition, Edition
        if get_edition() != Edition.VIP:
            ok, msg = activate_license(settings.LICENSE_KEY)
            if not ok:
                logger.warning("LICENSE_KEY from env was not activated: %s", msg)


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
            "referral_first_only": "1",
            "wallet_min_charge": "10000",
            "wallet_max_charge": "10000000",
            "compensation_mode": "wallet",
            "auto_backup_enabled": "1",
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
            "payping_api": settings.PAYPING_API_KEY,
            "nowpayments_api": settings.NOWPAYMENTS_API_KEY,
            "plisio_api": settings.PLISIO_API_KEY,
            "nowpayments_ipn_secret": "",
            "maintenance_mode": "0",
            "force_join_enabled": "0",
            "force_join_channel": "",
            "privacy_policy": "",
            "terms_of_service": "",
            "refund_policy": "",
            "support_policy": "",
        }
        cipher = get_cipher()
        for k, v in defaults.items():
            stored = cipher.encrypt(v) if k in SECRET_SETTING_KEYS else v
            if not db.get(Setting, k):
                db.add(Setting(key=k, value=stored))
                if k in SECRET_SETTING_KEYS and v:
                    register_secret(v)
        db.commit()

        # Ensure admin user exists and always has admin flag when ADMIN_ID is set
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
            elif not admin.is_admin:
                admin.is_admin = True
                db.commit()
    finally:
        db.close()


def _gen_referral_code(telegram_id: int) -> str:
    """Short, non-reversible referral code.

    Keyed SHA-256 (keyed with the instance secret) instead of a bare digest: codes are
    public, so nobody should be able to enumerate or precompute them from Telegram IDs,
    and the secret keeps the mapping instance-specific.
    """
    import hashlib
    import secrets

    key = (settings.SECRET_ENCRYPTION_KEY or settings.INSTANCE_ID or "tintin").encode("utf-8")
    digest = hashlib.sha256(key + b"|referral|" + str(telegram_id).encode()).hexdigest()
    code = digest[:8].upper()
    db = SessionLocal()
    try:
        # extremely unlikely, but never hand out a duplicate code
        for _ in range(5):
            if not db.query(User).filter(User.referral_code == code).first():
                break
            code = secrets.token_hex(4).upper()
    finally:
        db.close()
    return code


def get_setting(key: str, default: str = "") -> str:
    from sqlalchemy.exc import SQLAlchemyError
    db = SessionLocal()
    try:
        row = db.get(Setting, key)
        if not row or row.value is None:
            return default
        if key in SECRET_SETTING_KEYS:
            val = get_cipher().decrypt(row.value)
            if val:
                register_secret(val)
            return val if val is not None else default
        return row.value
    except SQLAlchemyError:
        # Settings table may not exist before init_db() / during early imports.
        return default
    finally:
        db.close()


def set_setting(key: str, value: str):
    db = SessionLocal()
    try:
        stored = get_cipher().encrypt(value) if key in SECRET_SETTING_KEYS else value
        if key in SECRET_SETTING_KEYS and value:
            register_secret(value)
        row = db.get(Setting, key)
        if row:
            row.value = stored
        else:
            db.add(Setting(key=key, value=stored))
        db.commit()
    finally:
        db.close()


def encrypt_existing_secrets() -> dict[str, int]:
    """Re-encrypt any legacy plaintext panel credentials and secret settings in place."""
    cipher = get_cipher()
    counts = {"panels": 0, "settings": 0}
    db = SessionLocal()
    try:
        from sqlalchemy import text as sa_text
        rows = db.execute(sa_text("SELECT id, password, api_token FROM panels")).fetchall()
        for row_id, pwd, tok in rows:
            new_pwd = cipher.encrypt(pwd) if pwd and not cipher.is_encrypted(pwd) else pwd
            new_tok = cipher.encrypt(tok) if tok and not cipher.is_encrypted(tok) else tok
            if new_pwd != pwd or new_tok != tok:
                db.execute(
                    sa_text("UPDATE panels SET password = :p, api_token = :t WHERE id = :i"),
                    {"p": new_pwd, "t": new_tok, "i": row_id},
                )
                counts["panels"] += 1
        for key in SECRET_SETTING_KEYS:
            row = db.get(Setting, key)
            if row and row.value and not cipher.is_encrypted(row.value):
                register_secret(row.value)
                row.value = cipher.encrypt(row.value)
                counts["settings"] += 1
        db.commit()
        return counts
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
