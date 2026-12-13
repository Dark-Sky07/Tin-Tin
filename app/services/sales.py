"""Transactional purchase, payment settlement and verification orchestration."""
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.database import (
    DiscountCode, Payment, Plan, SessionLocal, Transaction, User, get_setting,
)
from app.payments.base import VerifyResponse
from app.utils.helpers import gen_panel_username
from app.utils.security import redact

log = logging.getLogger(__name__)


def add_balance(
    telegram_id: int,
    amount: float,
    *,
    type_: str = "charge",
    description: str = "",
    db=None,
) -> float | None:
    """Credit/debit a wallet atomically and record the ledger entry.

    ``UPDATE users SET balance = balance + :amount`` runs in the database, so two
    concurrent credits can never overwrite each other (the classic read-modify-write
    lost update). Pass an open session to make it part of a larger transaction;
    otherwise it commits on its own. Returns the new balance, or ``None`` if the user
    does not exist (and, for negative amounts, if the balance would go below zero).
    """
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    own_session = db is None
    session = db or SessionLocal()
    try:
        conditions = [User.telegram_id == telegram_id]
        if amount < 0:
            conditions.append(User.balance >= -amount)
        result = session.execute(
            update(User).where(*conditions).values(balance=User.balance + amount)
        )
        if result.rowcount != 1:
            if own_session:
                session.rollback()
            return None
        if description:
            session.add(Transaction(
                user_id=telegram_id, amount=amount, type=type_, description=description,
                created_at=_dt.now(_tz.utc).replace(tzinfo=None),
            ))
        if own_session:
            session.commit()
        return session.query(User.balance).filter(User.telegram_id == telegram_id).scalar()
    except Exception:
        if own_session:
            session.rollback()
        log.exception("add_balance failed for user %s amount=%s", telegram_id, amount)
        return None
    finally:
        if own_session:
            session.close()


@dataclass
class SettleResult:
    changed: bool
    user_id: int | None
    plan_id: int | None
    status: str = ""
    message: str = ""
    referral_bonus: float = 0.0
    referrer_id: int | None = None
    order_id: int | None = None
    renew_config_id: int | None = None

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


GATEWAY_DISPLAY_ORDER = (
    "zarinpal", "zibal", "payir", "nextpay", "idpay", "payping",
    "card_simple", "card_rotating", "nowpayments", "plisio", "crypto_manual", "balance",
)


def methods_for_user(vip: bool | None = None) -> list[str]:
    """Return gateways that are licensed, enabled and properly configured (stable UI order)."""
    from app.payments.manager import list_available_gateways
    configured = {g["name"] for g in list_available_gateways() if g["configured"]}
    configured.add("balance")
    return [g for g in GATEWAY_DISPLAY_ORDER if g in configured]


@dataclass
class PriceQuote:
    plan_id: int
    base_price: int
    final_price: int
    plan_discount_pct: float = 0.0
    code_id: int | None = None
    code: str | None = None
    code_pct: float = 0.0
    error: str = ""


def validate_discount_code(code: str, user_id: int) -> tuple[DiscountCode | None, str]:
    """Validate a discount code for a user (active, not expired, usage limit, per-user limit)."""
    from app.licensing import Edition, get_edition
    if get_edition() != Edition.VIP:
        return None, "کد تخفیف فقط در نسخهٔ VIP فعال است."
    code_norm = (code or "").strip().upper()
    if not code_norm:
        return None, "کد تخفیف خالی است."
    db = SessionLocal()
    try:
        dc = db.query(DiscountCode).filter(DiscountCode.code == code_norm).first()
        if not dc or not dc.is_active:
            return None, "کد تخفیف نامعتبر یا غیرفعال است."
        now = _utcnow_naive()
        exp = dc.expire_at
        if exp is not None:
            if exp.tzinfo is not None:
                exp = exp.astimezone(timezone.utc).replace(tzinfo=None)
            if exp < now:
                return None, "مهلت استفاده از این کد تخفیف به پایان رسیده است."
        if dc.max_uses and dc.max_uses > 0 and (dc.used_count or 0) >= dc.max_uses:
            return None, "ظرفیت استفاده از این کد تخفیف تکمیل شده است."
        # Check JSON extra discount_code_id via python-side count (SQLite JSON1 varies)
        cnt = 0
        for p in db.query(Payment.extra).filter(Payment.user_id == user_id, Payment.status.in_(("paid", "settling"))).all():
            if (p[0] or {}).get("discount_code_id") == dc.id:
                cnt += 1
        if cnt >= 1:
            return None, "هر کاربر فقط یک‌بار می‌تواند از این کد تخفیف استفاده کند."
        if not (0 < float(dc.percent) <= 100):
            return None, "درصد کد تخفیف نامعتبر است."
        db.expunge(dc)
        return dc, ""
    finally:
        db.close()


def quote_price(plan_id: int, user_id: int, discount_code: str | None = None) -> PriceQuote:
    """Compute authoritative checkout price from DB plan + discounts."""
    plan = get_plan(plan_id)
    if not plan or not plan.is_active:
        return PriceQuote(plan_id, 0, 0, error="پلن معتبر نیست یا غیرفعال شده است.")
    base = max(0, int(round(float(plan.price or 0))))
    plan_pct = min(100.0, max(0.0, float(plan.discount_percent or 0)))
    price = base - int(round(base * plan_pct / 100.0))
    quote = PriceQuote(plan_id, base, price, plan_discount_pct=plan_pct)
    if discount_code:
        dc, err = validate_discount_code(discount_code, user_id)
        if err:
            quote.error = err
            return quote
        quote.code_id = dc.id
        quote.code = dc.code
        quote.code_pct = float(dc.percent)
        quote.final_price = max(0, price - int(round(price * quote.code_pct / 100.0)))
    return quote


def create_pending_payment(user_id: int, gateway: str, amount: float, extra: dict | None = None) -> int:
    if amount <= 0:
        raise ValueError("مبلغ پرداخت باید بزرگ‌تر از صفر باشد.")
    db = SessionLocal()
    try:
        now = _utcnow_naive()
        row = Payment(user_id=user_id, gateway=gateway, amount=float(amount), status="pending", extra=extra or {}, created_at=now)
        db.add(row)
        db.flush()
        extra = extra or {}
        if extra.get("plan_id") or extra.get("renew_config_id"):
            from app.database import Order
            from app.utils.helpers import gen_panel_username as _gen
            db.add(Order(
                payment_id=row.id, user_id=user_id,
                plan_id=extra.get("plan_id"), renew_config_id=extra.get("renew_config_id"),
                panel_username=_gen(user_id), idempotency_key=f"pay:{row.id}",
                status="pending_payment", created_at=now, updated_at=now,
            ))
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
            return SettleResult(
                False, existing.user_id, plan_id, existing.status, msg,
                order_id=existing.order.id if existing.order else None,
                renew_config_id=(existing.extra or {}).get("renew_config_id"),
            )

        p = db.get(Payment, payment_id)
        extra = dict(p.extra or {})
        plan_id = extra.get("plan_id")
        renew_config_id = extra.get("renew_config_id")
        ref = (ref_number or extra.get("manual_ref") or "").strip() or None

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
                # Wallet top-up (online OR admin-approved manual top-up).
                # Atomic increment: a concurrent charge must not be overwritten.
                db.execute(
                    update(User)
                    .where(User.telegram_id == user.telegram_id)
                    .values(balance=User.balance + p.amount)
                )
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
                        db.execute(
                            update(User)
                            .where(User.telegram_id == referrer.telegram_id)
                            .values(balance=User.balance + referral_bonus)
                        )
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
            p.reviewed_by = reviewed_by
            p.reviewed_at = now
        # Create/reuse the Order row in the SAME transaction as settlement so a paid
        # payment always has a durable provisioning record even if the process dies next.
        if (plan_id or renew_config_id) and p.order is None:
            from app.database import Order
            db.add(Order(
                payment_id=p.id,
                user_id=p.user_id,
                plan_id=plan_id,
                renew_config_id=renew_config_id,
                panel_username=gen_panel_username(p.user_id),
                idempotency_key=f"pay:{p.id}",
                status="provisioning",
                created_at=now,
                updated_at=now,
            ))
        elif (plan_id or renew_config_id) and p.order is not None and p.order.status == "pending_payment":
            p.order.status = "provisioning"
            p.order.updated_at = now
        db.commit()
        return SettleResult(
            True, p.user_id, plan_id, "paid", "پرداخت با موفقیت ثبت شد.",
            referral_bonus=referral_bonus, referrer_id=referrer_id,
            order_id=p.order.id if p.order else None, renew_config_id=renew_config_id,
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
        p_user_id = p.user_id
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
            # Terminal negative verify from the bank: close the payment so the user stops
            # being offered an endless "check again" button. Conditional on the current
            # status so a callback that settled it in the meantime is never overwritten.
            # (NextPay/Zibal/PayPing stay pending: their callbacks may still arrive.)
            db = SessionLocal()
            try:
                db.execute(
                    update(Payment)
                    .where(Payment.id == payment_id, Payment.status.in_(("pending", "awaiting_review")))
                    .values(status="failed", updated_at=_utcnow_naive())
                )
                db.commit()
            except Exception as exc:      # never turn a verify into a 500
                db.rollback()
                log.warning("could not fail closed payment %s: %s", payment_id, exc)
            finally:
                db.close()
        return VerifyOutcome(True, False, verified, None, gateway=gateway_name, user_id=p_user_id)

    settle = confirm_payment(payment_id, ref_number=verified.ref_number or "", verify_extra=verified.extra)
    return VerifyOutcome(True, settle.status == "paid" and not settle.changed, verified, settle, gateway=gateway_name, user_id=settle.user_id or p_user_id)


async def purchase_plan(user_id: int, plan_id: int, username: str | None = None):
    """Create panel user via the Order state machine (used for admin grants / zero-cost gifts).

    Paid checkouts should go through create_payment -> confirm_payment -> provision_order.
    """
    from app.services.orders import provision_order

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == user_id).first()
        plan = db.get(Plan, plan_id)
        if not user or not plan or not plan.is_active:
            return False, "کاربر یا پلن معتبر نیست", None
        now = _utcnow_naive()
        pay = Payment(
            user_id=user_id, gateway="admin_grant", amount=float(plan.price or 0),
            status="paid", paid_at=now, created_at=now, updated_at=now,
            extra={"plan_id": plan_id},
        )
        db.add(pay)
        db.flush()
        from app.database import Order
        order = Order(
            payment_id=pay.id, user_id=user_id, plan_id=plan_id,
            panel_username=username or gen_panel_username(user_id),
            idempotency_key=f"pay:{pay.id}", status="provisioning",
            created_at=now, updated_at=now,
        )
        db.add(order)
        db.commit()
        order_id = order.id
    except Exception:
        db.rollback()
        log.exception("purchase_plan failed to create grant order")
        return False, "خطا در ثبت سفارش", None
    finally:
        db.close()

    res = await provision_order(order_id)
    return res.ok, res.message, res.config
