"""
Order provisioning state machine, orphan reconciliation and compensation.

Invariants:
  - One Order per Payment (unique payment_id + idempotency_key `pay:<id>`).
  - panel_username is generated ONCE at checkout and reused on every retry.
  - No DB transaction is held open across panel HTTP calls.
  - Panel result is snapshotted BEFORE creating UserConfig; if DB persistence fails,
    order becomes `provisioned_unsynced` and reconciler finishes DB sync without
    ever calling create_user on the panel again.
  - Delivery notification is claimed atomically (`delivered` 0 -> 1) so a user click
    and the background reconciler never send duplicate configs.
"""
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import update

from app.database import (
    Order, Payment, Plan, SessionLocal, Transaction, User, UserConfig, get_setting,
)
from app.panels.base import PanelUser
from app.panels.manager import PanelManager

log = logging.getLogger(__name__)

_locks_guard = asyncio.Lock()
_order_locks: dict[int, asyncio.Lock] = {}


async def _order_lock(order_id: int) -> asyncio.Lock:
    async with _locks_guard:
        if order_id not in _order_locks:
            _order_locks[order_id] = asyncio.Lock()
        if len(_order_locks) > 2048:
            for k, lk in list(_order_locks.items()):
                if not lk.locked() and k != order_id:
                    _order_locks.pop(k, None)
        return _order_locks[order_id]


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class ProvisionResult:
    ok: bool
    message: str
    config: UserConfig | None = None
    order_id: int | None = None
    already_active: bool = False
    compensated: bool = False


def _snapshot_from_panel_user(panel_id: int, u: PanelUser) -> dict[str, Any]:
    return {
        "panel_id": panel_id,
        "username": u.username,
        "status": u.status or "active",
        "data_limit": int(u.data_limit or 0),
        "used_traffic": int(u.used_traffic or 0),
        "expire_at": int(u.expire_at) if u.expire_at else None,
        "subscription_url": u.subscription_url,
        "links": list(u.links or []),
    }


def _persist_config_from_snapshot(order_id: int) -> tuple[bool, str, UserConfig | None]:
    """Idempotently write UserConfig from order.panel_snapshot and mark order active."""
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        if not order:
            return False, "سفارش یافت نشد.", None
        if order.status == "active" and order.config_id:
            cfg = db.get(UserConfig, order.config_id)
            if cfg:
                db.expunge(cfg)
                return True, "سرویس قبلاً فعال شده است.", cfg
        snap = order.panel_snapshot or {}
        if not snap or not snap.get("panel_id"):
            return False, "اطلاعات سرویس ساخته‌شده روی پنل موجود نیست.", None
        panel_id = int(snap["panel_id"])
        username = order.panel_username or snap.get("username")
        plan = db.get(Plan, order.plan_id) if order.plan_id else None

        existing = (
            db.query(UserConfig)
            .filter(UserConfig.panel_id == panel_id, UserConfig.panel_username == username)
            .first()
        )
        if existing:
            if order.config_id != existing.id or order.status != "active":
                order.config_id = existing.id
                order.status = "active"
                order.last_error = None
                order.updated_at = _utcnow_naive()
                db.commit()
            db.expunge(existing)
            return True, "سرویس فعال است.", existing

        exp_ts = snap.get("expire_at")
        if exp_ts:
            expiry = datetime.fromtimestamp(int(exp_ts), tz=timezone.utc).replace(tzinfo=None)
        elif plan and plan.days and plan.days > 0:
            expiry = _utcnow_naive() + timedelta(days=plan.days)
        else:
            expiry = None

        cfg = UserConfig(
            user_id=order.user_id,
            panel_id=panel_id,
            plan_id=order.plan_id,
            panel_username=username,
            plan_name=plan.name if plan else "سرویس",
            traffic_gb=float(plan.traffic_gb if plan else 0),
            days=int(plan.days if plan else 0),
            expire_at=expiry,
            status="active" if snap.get("status") in ("active", "on_hold", None, "") else snap.get("status"),
            subscription_url=snap.get("subscription_url"),
            config_links=snap.get("links") or [],
            created_at=_utcnow_naive(),
        )
        db.add(cfg)
        db.flush()
        user = db.query(User).filter(User.telegram_id == order.user_id).first()
        if user:
            user.total_configs = (user.total_configs or 0) + 1
        order.config_id = cfg.id
        order.status = "active"
        order.last_error = None
        order.updated_at = _utcnow_naive()
        db.commit()
        db.refresh(cfg)
        db.expunge(cfg)
        return True, "سرویس ساخته شد.", cfg
    except Exception as exc:
        db.rollback()
        log.exception("Failed to persist UserConfig from snapshot for order %s", order_id)
        # Ensure it is marked for background reconciliation without re-provisioning.
        try:
            db.execute(update(Order).where(Order.id == order_id, Order.status != "active").values(
                status="provisioned_unsynced", last_error=f"DB sync error: {type(exc).__name__}"
            ))
            db.commit()
        except Exception:
            db.rollback()
        return False, "سرویس روی پنل ساخته شد و در صف ثبت نهایی در ربات است؛ به‌زودی خودکار تحویل داده می‌شود.", None
    finally:
        db.close()


def compensate_order(order_id: int, reason: str = "") -> bool:
    """Refund a failed order to the user's wallet exactly once."""
    db = SessionLocal()
    try:
        claim = db.execute(
            update(Order)
            .where(Order.id == order_id, Order.status.in_(("failed",)))
            .values(status="refunded", last_error=reason or Order.last_error, updated_at=_utcnow_naive())
        )
        if claim.rowcount != 1:
            return False
        order = db.get(Order, order_id)
        payment = db.get(Payment, order.payment_id)
        user = db.query(User).filter(User.telegram_id == order.user_id).first()
        if not payment or not user:
            db.rollback()
            return False
        # Atomic credit: a refund raced with another credit must not lose the increment.
        db.execute(
            update(User)
            .where(User.telegram_id == user.telegram_id)
            .values(balance=User.balance + payment.amount)
        )
        db.add(Transaction(
            user_id=user.telegram_id, amount=payment.amount, type="refund",
            description=f"عودت وجه سفارش ناموفق #{order.id}: {(reason or '')[:120]}",
            created_at=_utcnow_naive(),
        ))
        db.commit()
        log.info("Compensated order %s to wallet of user %s amount=%s", order_id, user.telegram_id, payment.amount)
        return True
    except Exception:
        db.rollback()
        log.exception("Compensation failed for order %s", order_id)
        return False
    finally:
        db.close()


def retry_order(order_id: int) -> bool:
    """Allow manual/admin retry of a failed (not refunded) order."""
    db = SessionLocal()
    try:
        res = db.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == "failed")
            .values(status="provisioning", updated_at=_utcnow_naive())
        )
        db.commit()
        return res.rowcount == 1
    finally:
        db.close()


async def provision_order(order_id: int, allow_compensation: bool = True) -> ProvisionResult:
    lock = await _order_lock(order_id)
    async with lock:
        db = SessionLocal()
        try:
            order = db.get(Order, order_id)
            if not order:
                return ProvisionResult(False, "سفارش یافت نشد.", order_id=order_id)
            if order.status == "active" and order.config_id:
                cfg = db.get(UserConfig, order.config_id)
                if cfg:
                    db.expunge(cfg)
                return ProvisionResult(True, "سرویس فعال است.", cfg, order_id, already_active=True)
            if order.status == "refunded":
                return ProvisionResult(False, "وجه این سفارش قبلاً به کیف پول بازگردانده شد.", order_id=order_id)
            if order.status == "failed":
                return ProvisionResult(False, order.last_error or "ساخت سرویس ناموفق بود؛ توسط مدیر قابل تلاش مجدد است.", order_id=order_id)

            payment = db.get(Payment, order.payment_id)
            if not payment or payment.status != "paid":
                return ProvisionResult(False, "پرداخت این سفارش هنوز نهایی نشده است.", order_id=order_id)

            if order.status == "provisioned_unsynced" and order.panel_snapshot:
                ok, msg, cfg = _persist_config_from_snapshot(order_id)
                return ProvisionResult(ok, msg, cfg, order_id, already_active=ok)

            plan = db.get(Plan, order.plan_id) if order.plan_id else None
            renew_config_id = order.renew_config_id
            user_id = order.user_id
            username = order.panel_username
            existing_panel_id = order.panel_id
            plan_id_for_panel = order.plan_id
            plan_data = None
            if plan:
                plan_data = {"name": plan.name, "days": plan.days, "traffic_gb": plan.traffic_gb, "protocol": plan.protocol}
        finally:
            db.close()

        # Renewal path (implemented in services.renewals)
        if renew_config_id:
            from app.services.renewals import provision_renewal
            return await provision_renewal(order_id, renew_config_id)

        if not plan_data or not username:
            return ProvisionResult(False, "اطلاعات پلن سفارش ناقص است.", order_id=order_id)

        snap: dict[str, Any] | None = None
        # If a previous attempt already recorded a panel_id, check panel first instead of re-creating.
        if existing_panel_id:
            check = await PanelManager.operate_on_panel(existing_panel_id, "get_user", username=username)
            if check.success and check.user:
                snap = _snapshot_from_panel_user(existing_panel_id, check.user)
                log.info("Recovered existing panel account %s on panel %s for order %s", username, existing_panel_id, order_id)
            else:
                msg = (check.message or "").lower()
                not_found = check.error_kind == "not_found" or any(t in msg for t in ("404", "یافت نشد", "not found", "پیدا نشد"))
                if not not_found:
                    # Ambiguous/network failure: do NOT create on another panel (would risk duplicates).
                    db = SessionLocal()
                    try:
                        db.execute(update(Order).where(Order.id == order_id).values(
                            last_error=f"بررسی مجدد پنل ناموفق: {check.message[:250]}",
                            updated_at=_utcnow_naive(),
                        ))
                        db.commit()
                    finally:
                        db.close()
                    return ProvisionResult(
                        False,
                        "اتصال به پنل برای بررسی وضعیت سرویس برقرار نشد؛ تلاش خودکار مجدد انجام می‌شود.",
                        order_id=order_id,
                    )

        if snap is None:
            def _record_panel_attempt(pid: int) -> None:
                sdb = SessionLocal()
                try:
                    sdb.execute(update(Order).where(Order.id == order_id).values(panel_id=pid, updated_at=_utcnow_naive()))
                    sdb.commit()
                finally:
                    sdb.close()

            panel, result = await PanelManager.create_user_on_best_panel(
                plan_id_for_panel, username, plan_data["traffic_gb"], plan_data["days"], plan_data["protocol"],
                on_attempt=_record_panel_attempt,
            )
            if not result.success or not result.user:
                err_msg = (result.message if result else "ساخت سرویس روی پنل ناموفق بود.") or "خطای نامشخص پنل"
                if result.error_kind == "ambiguous":
                    # Account MAY exist on `panel`; keep order in `provisioning` so the reconciler
                    # runs get_user on that exact panel before deciding to fail/compensate.
                    db = SessionLocal()
                    try:
                        vals: dict[str, Any] = {"last_error": f"وضعیت نامشخص (timeout): {err_msg[:300]}", "updated_at": _utcnow_naive()}
                        if panel is not None:
                            vals["panel_id"] = panel.id
                        db.execute(update(Order).where(Order.id == order_id).values(**vals))
                        db.commit()
                    finally:
                        db.close()
                    return ProvisionResult(
                        False,
                        "ارتباط با پنل هنگام ساخت سرویس قطع شد؛ وضعیت سرویس به‌صورت خودکار بررسی و تحویل داده می‌شود.",
                        order_id=order_id,
                    )
                return await _handle_provision_failure(order_id, err_msg, allow_compensation)
            snap = _snapshot_from_panel_user(panel.id, result.user)
            snap["username"] = username

        # Persist panel snapshot BEFORE writing UserConfig (crash-safe recovery point).
        db = SessionLocal()
        try:
            db.execute(
                update(Order)
                .where(Order.id == order_id)
                .values(
                    panel_id=snap["panel_id"],
                    panel_snapshot=snap,
                    status="provisioned_unsynced",
                    attempts=Order.attempts + 1,
                    updated_at=_utcnow_naive(),
                )
            )
            db.commit()
        except Exception:
            db.rollback()
            log.exception("Could not save panel snapshot for order %s (panel_id=%s user=%s)", order_id, snap["panel_id"], username)
            # Try once more; never lose the snapshot silently.
            try:
                db.execute(
                    update(Order).where(Order.id == order_id).values(
                        panel_id=snap["panel_id"], panel_snapshot=snap, status="provisioned_unsynced"
                    )
                )
                db.commit()
            except Exception:
                db.rollback()
                log.critical(
                    "ORPHAN ACCOUNT ALERT order=%s user=%s panel=%s username=%s snapshot=%s",
                    order_id, user_id, snap["panel_id"], username, snap,
                )
                return ProvisionResult(
                    False,
                    "سرویس ساخته شد اما ثبت در دیتابیس موقتاً خطا داد؛ مدیر سیستم مطلع شد و در صلاحیت بازیابی خودکار است.",
                    order_id=order_id,
                )
        finally:
            db.close()

        ok, msg, cfg = _persist_config_from_snapshot(order_id)
        return ProvisionResult(ok, msg, cfg, order_id)


async def _handle_provision_failure(order_id: int, err_msg: str, allow_compensation: bool) -> ProvisionResult:
    mode = get_setting("compensation_mode", "wallet")  # wallet | manual
    db = SessionLocal()
    try:
        db.execute(
            update(Order)
            .where(Order.id == order_id, Order.status.in_(("provisioning", "pending_payment")))
            .values(status="failed", attempts=Order.attempts + 1, last_error=err_msg[:500], updated_at=_utcnow_naive())
        )
        db.commit()
    finally:
        db.close()
    compensated = False
    if allow_compensation and mode == "wallet":
        compensated = compensate_order(order_id, err_msg)
    if compensated:
        msg = (
            "ساخت سرویس روی پنل موفق نبود و مبلغ پرداختی به‌صورت خودکار به کیف پول شما بازگردانده شد. "
            "می‌توانید مجدداً تلاش کنید یا با پشتیبانی در میان بگذارید."
        )
    else:
        msg = f"ساخت سرویس ناموفق بود ({err_msg[:200]})؛ سفارش برای بررسی/تلاش مجدد مدیر ثبت شد."
    return ProvisionResult(False, msg, order_id=order_id, compensated=compensated)


def claim_delivery(order_id: int) -> tuple[bool, int | None, int | None]:
    """Atomically claim delivery notification. Returns (claimed, user_id, config_id)."""
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        if not order or order.status != "active" or not order.config_id:
            return False, None, None
        res = db.execute(
            update(Order)
            .where(Order.id == order_id, Order.delivered.is_(False))
            .values(delivered=True, updated_at=_utcnow_naive())
        )
        db.commit()
        return res.rowcount == 1, order.user_id, order.config_id
    finally:
        db.close()


def release_delivery(order_id: int) -> None:
    db = SessionLocal()
    try:
        db.execute(update(Order).where(Order.id == order_id).values(delivered=False))
        db.commit()
    finally:
        db.close()


async def deliver_order_if_needed(bot, order_id: int, force: bool = False) -> bool:
    """Send config delivery (+ QR) at most once unless force=True."""
    from telegram.error import Forbidden, BadRequest
    from app.utils.qr import make_qr
    from app.utils.texts import delivery_text

    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        if not order or order.status != "active" or not order.config_id:
            return False
        if force:
            user_id, config_id = order.user_id, order.config_id
            claimed = True
        else:
            claimed, user_id, config_id = claim_delivery(order_id)
        if not claimed:
            return False
        cfg = db.get(UserConfig, config_id)
        text = delivery_text(cfg)
        if order.renew_config_id:
            text = "♻️ <b>سرویس شما با موفقیت تمدید شد!</b>\n\n" + text.split("\n", 1)[1]
        qr_target = cfg.subscription_url or (cfg.config_links[0] if cfg.config_links else None)
    finally:
        db.close()

    try:
        qr_buf = await asyncio.to_thread(make_qr, qr_target) if qr_target else None
        if qr_buf:
            qr_buf.name = "config_qr.png"
            if len(text) <= 1000:
                await bot.send_photo(user_id, photo=qr_buf, caption=text, parse_mode="HTML")
            else:
                await bot.send_message(user_id, text, parse_mode="HTML")
                await bot.send_photo(user_id, photo=qr_buf, caption="📷 QR سابسکریپشن شما")
        else:
            await bot.send_message(user_id, text, parse_mode="HTML")
        return True
    except Forbidden:
        log.warning("User %s blocked bot; keeping delivered=%s for order %s", user_id, not force, order_id)
        return False
    except BadRequest as exc:
        log.warning("BadRequest delivering order %s: %s", order_id, exc)
        # Fallback without HTML if a link broke parsing
        try:
            from app.utils.texts import strip_html
            await bot.send_message(user_id, strip_html(text))
            return True
        except Exception:
            if not force:
                release_delivery(order_id)
            return False
    except Exception:
        log.exception("Transient error delivering order %s", order_id)
        if not force:
            release_delivery(order_id)
        return False


def reconcile_stale_payments(online_ttl_minutes: int = 30, manual_ttl_hours: int = 24) -> dict[str, int]:
    """Recover crashed `settling` rows and expire abandoned unpaid checkouts."""
    now = _utcnow_naive()
    stats = {"recovered_settling": 0, "expired": 0}
    db = SessionLocal()
    try:
        stuck_before = now - timedelta(minutes=5)
        stuck = (
            db.query(Payment)
            .filter(Payment.status == "settling", Payment.updated_at < stuck_before)
            .all()
        )
        for p in stuck:
            p.status = "pending"
            stats["recovered_settling"] += 1
        online_cutoff = now - timedelta(minutes=online_ttl_minutes)
        manual_cutoff = now - timedelta(hours=manual_ttl_hours)
        manual = ("card_simple", "card_rotating", "crypto_manual")
        rows = db.query(Payment).filter(Payment.status == "pending", Payment.receipt_file_id.is_(None)).all()
        for p in rows:
            created = p.created_at or now
            cutoff = manual_cutoff if p.gateway in manual else online_cutoff
            if created < cutoff:
                p.status = "expired"
                stats["expired"] += 1
        db.commit()
        return stats
    finally:
        db.close()


async def reconcile_orders(bot=None, limit: int = 20) -> dict[str, int]:
    """Background reconciliation: finish unsynced orders, recover stuck ones, deliver undelivered."""
    stats = {"synced": 0, "recovered": 0, "delivered": 0, "failed": 0}
    now = _utcnow_naive()
    stuck_cutoff = now - timedelta(seconds=90)
    db = SessionLocal()
    try:
        unsynced = (
            db.query(Order.id)
            .filter(Order.status == "provisioned_unsynced")
            .order_by(Order.id).limit(limit).all()
        )
        stuck = (
            db.query(Order.id)
            .join(Payment, Payment.id == Order.payment_id)
            .filter(Order.status == "provisioning", Payment.status == "paid", Order.updated_at < stuck_cutoff)
            .order_by(Order.id).limit(limit).all()
        )
        undelivered = (
            db.query(Order.id)
            .filter(Order.status == "active", Order.delivered.is_(False))
            .order_by(Order.id).limit(limit).all()
        ) if bot is not None else []
        unsynced_ids = [r[0] for r in unsynced]
        stuck_ids = [r[0] for r in stuck if r[0] not in unsynced_ids]
        undelivered_ids = [r[0] for r in undelivered]
    finally:
        db.close()

    for oid in unsynced_ids:
        ok, _, _ = _persist_config_from_snapshot(oid)
        stats["synced" if ok else "failed"] += 1
        if ok and bot is not None and oid not in undelivered_ids:
            undelivered_ids.append(oid)
    for oid in stuck_ids:
        res = await provision_order(oid, allow_compensation=False)
        if res.ok:
            stats["recovered"] += 1
            if bot is not None and oid not in undelivered_ids:
                undelivered_ids.append(oid)
        else:
            stats["failed"] += 1
    for oid in undelivered_ids:
        if await deliver_order_if_needed(bot, oid):
            stats["delivered"] += 1
    return stats
