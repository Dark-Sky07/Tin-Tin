"""Transactional purchase, payment settlement and verification orchestration."""
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.database import (
    DiscountCode, Payment, Plan, SessionLocal, Transaction, User, UserConfig, get_setting,
)
from app.panels.manager import PanelManager
from app.payments.base import VerifyResponse
from app.utils.helpers import gen_panel_username
from app.utils.security import redact

log = logging.getLogger(__name__)


@dataclass
class SettleResult:
    changed: bool
    user_id: int | None
    plan_id: int | None
    status: str = ""
    message: str = ""
    referral_bonus: float = 0.0
    referrer_id: int | None = None

    def __iter__(self):
        # Backward-compatible 3-tuple unpacking: changed, user_id, plan_id
        yield self.changed
        yield self.user_id
        yield self.plan_id


@dataclass
class VerifyOutcome:
    payment_found: bool
    already_paid: bool
    verify: VerifyResponse | None
    settle: SettleResult | None
    gateway: str = ""
    user_id: int | None = None


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def active_plans():
    db = SessionLocal()
    try:
        plans = db.query(Plan).filter(Plan.is_active.is_(True)).order_by(Plan.sort_order, Plan.id).all()
        db.expunge_all()
        return plans
    finally:
        db.close()


def get_plan(plan_id: int):
    db = SessionLocal()
    try:
        plan = db.get(Plan, plan_id)
        if plan:
            db.expunge(plan)
        return plan
    finally:
        db.close()


def methods_for_user(vip: bool | None = None) -> list[str]:
    """Return gateways that are licensed, enabled and properly configured."""
    from app.payments.manager import list_available_gateways
    configured = {g["name"] for g in list_available_gateways() if g["configured"]}
    configured.add("balance")
    return sorted(configured)


def create_pending_payment(user_id: int, gateway: str, amount: float, extra: dict | None = None) -> int:
    if amount <= 0:
        raise ValueError("مبلغ پرداخت باید بزرگ‌تر از صفر باشد.")
    db = SessionLocal()
    try:
        row = Payment(user_id=user_id, gateway=gateway, amount=float(amount), status="pending", extra=extra or {})
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def confirm_payment(
    payment_id: int,
    ref_number: str = "",
    verify_extra: dict | None = None,
    reviewed_by: int | None = None,
) -> SettleResult:
    """Atomically and idempotently settle a payment exactly once.

    Uses a conditional status transition (`pending`/`awaiting_review` -> `settling`)
    inside a single DB transaction so concurrent clicks, callbacks and admin approvals
    cannot double-credit wallets or double-deliver orders. Also rejects provider refs
    already consumed by another payment (double-spend protection).
    """
    from app.licensing import has_feature

    # Read license/settings BEFORE opening the write transaction: nested SessionLocal()
    # calls inside an open transaction can lock or roll back shared SQLite connections.
    referral_allowed = has_feature("referral") and get_setting("referral_enabled", "1") == "1"
    try:
        referral_pct = float(get_setting("referral_percent", "10") or 0)
    except ValueError:
        referral_pct = 0.0
    try:
        referral_min_spend = float(get_setting("referral_min_amount", "0") or 0)
    except ValueError:
        referral_min_spend = 0.0
    referral_first_only = get_setting("referral_first_only", "1") == "1"

    db = SessionLocal()
    try:
        claim = db.execute(
            update(Payment)
            .where(Payment.id == payment_id, Payment.status.in_(("pending", "awaiting_review")))
            .values(status="settling")
        )
        if claim.rowcount != 1:
            existing = db.get(Payment, payment_id)
            if not existing:
                return SettleResult(False, None, None, "missing", "پرداخت یافت نشد.")
            plan_id = (existing.extra or {}).get("plan_id")
            msg = "این پرداخت قبلاً ثبت شده است." if existing.status == "paid" else f"پرداخت در وضعیت «{existing.status}» قابل تأیید نیست."
            return SettleResult(False, existing.user_id, plan_id, existing.status, msg)

        p = db.get(Payment, payment_id)
        extra = dict(p.extra or {})
        plan_id = extra.get("plan_id")
        renew_config_id = extra.get("renew_config_id")
        ref = (ref_number or "").strip() or None

        if ref and p.gateway != "balance":
            clash = (
                db.query(Payment.id)
                .filter(Payment.gateway == p.gateway, Payment.provider_ref == ref, Payment.id != p.id)
                .first()
            )
            if clash:
                p.status = "failed"
                p.extra = {**extra, "failure_reason": "duplicate_provider_ref"}
                db.commit()
                log.warning("Rejected duplicate provider ref gateway=%s payment=%s clash=%s", p.gateway, p.id, clash[0])
                return SettleResult(False, p.user_id, plan_id, "failed", "این شناسهٔ تراکنش قبلاً برای پرداخت دیگری استفاده شده است.")

        user = db.query(User).filter(User.telegram_id == p.user_id).first()
        if not user:
            p.status = "failed"
            db.commit()
            return SettleResult(False, p.user_id, plan_id, "failed", "کاربر پرداخت‌کننده یافت نشد.")

        now = _utcnow_naive()
        if p.gateway == "balance":
            deducted = db.execute(
                update(User)
                .where(User.telegram_id == user.telegram_id, User.balance >= p.amount)
                .values(balance=User.balance - p.amount, total_spent=(User.total_spent or 0) + p.amount)
            )
            if deducted.rowcount != 1:
                p.status = "failed"
                db.commit()
                return SettleResult(False, p.user_id, plan_id, "failed", "موجودی کیف پول کافی نیست.")
            db.add(Transaction(
                user_id=user.telegram_id, amount=-p.amount, type="purchase",
                description=f"خرید سفارش #{p.id}" + (f" (پلن {plan_id})" if plan_id else ""),
                created_at=now,
            ))
        else:
            if plan_id or renew_config_id:
                user.total_spent = (user.total_spent or 0) + p.amount
                db.add(Transaction(
                    user_id=user.telegram_id, amount=p.amount, type="purchase_external",
                    description=f"پرداخت {p.gateway} سفارش #{p.id}",
                    created_at=now,
                ))
            else:
                # Wallet top-up (online OR admin-approved manual top-up)
                user.balance = (user.balance or 0) + p.amount
                db.add(Transaction(
                    user_id=user.telegram_id, amount=p.amount, type="charge",
                    description=f"شارژ کیف پول ({p.gateway}) #{p.id}",
                    created_at=now,
                ))

        # Consume discount code once (if attached)
        dc_id = extra.get("discount_code_id")
        if dc_id:
            db.execute(
                update(DiscountCode)
                .where(DiscountCode.id == int(dc_id))
                .where((DiscountCode.max_uses == 0) | (DiscountCode.used_count < DiscountCode.max_uses))
                .values(used_count=DiscountCode.used_count + 1)
            )

        # Referral reward on real external deposits/purchases (never on internal wallet spends)
        referral_bonus = 0.0
        referrer_id = None
        if p.gateway != "balance" and referral_allowed and user.referred_by:
            pct = referral_pct
            min_spend = referral_min_spend
            first_only = referral_first_only
            db.flush()
            prior_external = (
                db.query(Transaction.id)
                .filter(
                    Transaction.user_id == user.telegram_id,
                    Transaction.type.in_(("purchase_external", "charge")),
                )
                .count()
            )
            # Exclude the transaction we just flushed for this payment
            if pct > 0 and p.amount >= min_spend and (not first_only or prior_external <= 1):
                referrer = db.query(User).filter(User.telegram_id == user.referred_by).first()
                if referrer and not referrer.is_banned:
                    referral_bonus = float(int(p.amount * pct / 100.0))
                    if referral_bonus > 0:
                        referrer_id = referrer.telegram_id
                        referrer.balance = (referrer.balance or 0) + referral_bonus
                        db.add(Transaction(
                            user_id=referrer.telegram_id, amount=referral_bonus, type="referral",
                            description=f"پاداش معرفی از خرید کاربر {user.telegram_id} (پرداخت #{p.id})",
                            created_at=now,
                        ))

        if verify_extra:
            extra.update(verify_extra)
        p.extra = extra
        p.status = "paid"
        p.paid_at = now
        p.track_id = ref or p.track_id
        if ref and p.gateway != "balance":
            p.provider_ref = ref
        if reviewed_by is not None:
            p.extra = {**p.extra, "reviewed_by": reviewed_by, "reviewed_at": now.isoformat()}
        db.commit()
        return SettleResult(
            True, p.user_id, plan_id, "paid", "پرداخت با موفقیت ثبت شد.",
            referral_bonus=referral_bonus, referrer_id=referrer_id,
        )
    except IntegrityError:
        db.rollback()
        log.warning("IntegrityError while settling payment %s (likely duplicate provider_ref)", payment_id)
        return SettleResult(False, None, None, "failed", "شناسهٔ تراکنش تکراری است؛ قبلاً ثبت شده است.")
    except Exception:
        db.rollback()
        log.exception("Failed to settle payment %s", payment_id)
        return SettleResult(False, None, None, "error", "خطای داخلی در ثبت پرداخت؛ دوباره تلاش کنید.")
    finally:
        db.close()


async def verify_online_payment(
    payment_id: int,
    expected_user_id: int | None = None,
    cooldown_seconds: float = 4.0,
    force: bool = False,
) -> VerifyOutcome:
    """Query provider API for an online payment and settle it atomically if verified."""
    from app.payments.manager import MANUAL_GATEWAYS, get_gateway

    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if not p or (expected_user_id is not None and p.user_id != expected_user_id):
            return VerifyOutcome(False, False, None, None)
        if p.status == "paid":
            return VerifyOutcome(True, True, None, None, gateway=p.gateway, user_id=p.user_id)
        if p.status not in ("pending", "awaiting_review"):
            v = VerifyResponse(False, message=f"پرداخت در وضعیت «{p.status}» است.")
            return VerifyOutcome(True, False, v, None, gateway=p.gateway, user_id=p.user_id)
        if p.gateway in MANUAL_GATEWAYS or p.gateway == "balance":
            v = VerifyResponse(False, message="این پرداخت از طریق استعلام آنلاین قابل تأیید نیست.")
            return VerifyOutcome(True, False, v, None, gateway=p.gateway, user_id=p.user_id)

        extra = dict(p.extra or {})
        last_try = float(extra.get("last_verify_ts") or 0)
        now_ts = time.time()
        if not force and cooldown_seconds > 0 and (now_ts - last_try) < cooldown_seconds:
            wait = int(cooldown_seconds - (now_ts - last_try)) + 1
            v = VerifyResponse(False, message=f"لطفاً {wait} ثانیه صبر کنید و دوباره بررسی کنید.", retryable=True)
            return VerifyOutcome(True, False, v, None, gateway=p.gateway, user_id=p.user_id)
        extra["last_verify_ts"] = now_ts
        p.extra = extra
        db.commit()

        gateway_name, authority, amount = p.gateway, p.authority, int(round(p.amount))
    finally:
        db.close()

    gateway = get_gateway(gateway_name)
    if not gateway or not authority:
        v = VerifyResponse(False, message="اطلاعات پرداخت یا تنظیمات درگاه ناقص است.")
        return VerifyOutcome(True, False, v, None, gateway=gateway_name, user_id=expected_user_id)

    try:
        verified = await gateway.verify_payment(
            authority, amount, order_id=str(payment_id), payment_id=payment_id, extra=extra,
        )
    except Exception as exc:
        log.warning("Gateway %s verify raised: %s", gateway_name, redact(exc))
        verified = VerifyResponse(False, message="خطا در استعلام از درگاه؛ کمی بعد تلاش کنید.", retryable=True)

    if not verified.success:
        if not verified.retryable and gateway_name in ("zarinpal", "payir", "idpay"):
            # Terminal negative verify from bank: mark failed so UI stops offering endless checks.
            # (Keep pending for NextPay/Zibal/PayPing where callbacks may still arrive within window.)
            pass
        return VerifyOutcome(True, False, verified, None, gateway=gateway_name)

    settle = confirm_payment(payment_id, ref_number=verified.ref_number or "", verify_extra=verified.extra)
    return VerifyOutcome(True, settle.status == "paid" and not settle.changed, verified, settle, gateway=gateway_name, user_id=settle.user_id)


async def purchase_plan(user_id: int, plan_id: int, username: str | None = None):
    """Create panel user then persist config. Caller must only invoke after payment is settled."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == user_id).first()
        plan = db.get(Plan, plan_id)
        if not user or not plan or not plan.is_active:
            return False, "کاربر یا پلن معتبر نیست", None
        username = username or gen_panel_username(user_id)
        plan_data = {"name": plan.name, "days": plan.days, "traffic_gb": plan.traffic_gb, "protocol": plan.protocol}
    finally:
        db.close()

    panel, result = await PanelManager.create_user_on_best_panel(
        plan_id, username, plan_data["traffic_gb"], plan_data["days"], plan_data["protocol"]
    )
    if not result.success or not panel or not result.user:
        return False, result.message or "ساخت سرویس ناموفق بود", None

    expiry = datetime.fromtimestamp(result.user.expire_at, timezone.utc).replace(tzinfo=None) if result.user.expire_at else (
        _utcnow_naive() + timedelta(days=plan_data["days"]) if plan_data["days"] > 0 else None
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
        db.expunge(config)
        return True, "سرویس ساخته شد", config
    except Exception:
        db.rollback()
        log.exception("Panel account %s created but DB persistence failed", username)
        return False, "ساخت انجام شد اما ثبت سفارش در پایگاه داده خطا داشت؛ با پشتیبانی تماس بگیرید", None
    finally:
        db.close()
