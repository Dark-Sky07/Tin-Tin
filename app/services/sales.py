"""Transactional purchase and payment orchestration."""
import logging
from datetime import datetime, timedelta, timezone

from app.database import (Payment, Plan, SessionLocal, Transaction, User, UserConfig)
from app.panels.manager import PanelManager
from app.utils.helpers import gen_panel_username

log = logging.getLogger(__name__)


def active_plans():
    db = SessionLocal()
    try:
        return db.query(Plan).filter(Plan.is_active.is_(True)).order_by(Plan.sort_order, Plan.id).all()
    finally:
        db.close()


def get_plan(plan_id: int):
    db = SessionLocal()
    try:
        return db.get(Plan, plan_id)
    finally:
        db.close()


def methods_for_user(vip: bool) -> list[str]:
    from app.payments.manager import list_available_gateways
    from app.database import get_setting
    allowed = {"card_simple", "balance"}
    if vip:
        allowed.update({"zarinpal", "payir", "nextpay", "idpay", "zibal", "payping", "crypto_manual", "nowpayments", "plisio", "card_rotating"})
    configured = {g["name"] for g in list_available_gateways() if g["configured"]}
    # Wallet spending is always available; sufficient balance is checked at checkout.
    configured.add("balance")
    return sorted(allowed & configured)


def create_pending_payment(user_id: int, gateway: str, amount: float, extra=None) -> int:
    db = SessionLocal()
    try:
        row = Payment(user_id=user_id, gateway=gateway, amount=amount, status="pending", extra=extra or {})
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


async def purchase_plan(user_id: int, plan_id: int, username: str | None = None):
    """Create panel user then persist config. Caller must only invoke after payment is settled."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == user_id).with_for_update().first()
        plan = db.get(Plan, plan_id)
        if not user or not plan or not plan.is_active:
            return False, "کاربر یا پلن معتبر نیست", None
        username = username or gen_panel_username(user_id)
        # Reserve an order marker before external call to reduce duplicate delivery.
        duplicate = db.query(UserConfig).filter(UserConfig.user_id == user_id, UserConfig.panel_username == username).first()
        if duplicate:
            return True, "این سفارش قبلاً ثبت شده است", duplicate
        plan_data = {"name": plan.name, "days": plan.days, "traffic_gb": plan.traffic_gb, "protocol": plan.protocol}
    finally:
        db.close()

    panel, result = await PanelManager.create_user_on_best_panel(
        plan_id, username, plan_data["traffic_gb"], plan_data["days"], plan_data["protocol"]
    )
    if not result.success or not panel or not result.user:
        return False, result.message or "ساخت سرویس ناموفق بود", None

    expiry = datetime.fromtimestamp(result.user.expire_at, timezone.utc).replace(tzinfo=None) if result.user.expire_at else (
        datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=plan_data["days"]) if plan_data["days"] > 0 else None
    )
    db = SessionLocal()
    try:
        config = UserConfig(
            user_id=user_id, panel_id=panel.id, plan_id=plan_id, panel_username=username,
            plan_name=plan_data["name"], traffic_gb=plan_data["traffic_gb"], days=plan_data["days"],
            expire_at=expiry, status="active", subscription_url=result.user.subscription_url,
            config_links=result.user.links or [],
        )
        db.add(config)
        user = db.query(User).filter(User.telegram_id == user_id).first()
        if user:
            user.total_configs = (user.total_configs or 0) + 1
        db.commit()
        db.refresh(config)
        return True, "سرویس ساخته شد", config
    except Exception:
        db.rollback()
        # External account exists but DB write failed; log for reconciliation.
        log.exception("Panel account %s created but DB persistence failed", username)
        return False, "ساخت انجام شد اما ثبت سفارش در پایگاه داده خطا داشت؛ با پشتیبانی تماس بگیرید", None
    finally:
        db.close()


def confirm_payment(payment_id: int, ref_number: str = "") -> tuple[bool, int | None, int | None]:
    """Idempotently mark payment paid. Returns (changed, telegram_id, plan_id)."""
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if not p or p.status == "paid":
            return False, p.user_id if p else None, (p.extra or {}).get("plan_id") if p else None
        p.status = "paid"
        p.track_id = ref_number or p.track_id
        p.paid_at = datetime.now(timezone.utc)
        extra = p.extra or {}
        plan_id = extra.get("plan_id")
        user = db.query(User).filter(User.telegram_id == p.user_id).first()
        if p.gateway == "balance":
            if not user or user.balance < p.amount:
                p.status = "failed"
                db.commit()
                return False, p.user_id, plan_id
            user.balance -= p.amount
            user.total_spent = (user.total_spent or 0) + p.amount
            db.add(Transaction(user_id=user.telegram_id, amount=-p.amount, type="purchase", description=f"Plan {plan_id}"))
        elif p.gateway not in ("card_simple", "card_rotating", "crypto_manual") and not plan_id:
            # Payments without an associated plan are wallet top-ups.
            if user:
                user.balance = (user.balance or 0) + p.amount
                db.add(Transaction(user_id=user.telegram_id, amount=p.amount, type="charge", description=f"پرداخت {p.gateway}"))
        elif user and plan_id:
            user.total_spent = (user.total_spent or 0) + p.amount
            db.add(Transaction(user_id=user.telegram_id, amount=-p.amount, type="purchase", description=f"Plan {plan_id}"))
        db.commit()
        return True, p.user_id, plan_id
    finally:
        db.close()
