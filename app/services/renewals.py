"""Service renewal provisioning (extends expiry + traffic on existing panel account)."""
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import update

from app.database import Order, Plan, SessionLocal, UserConfig
from app.panels.manager import PanelManager
from app.services.orders import ProvisionResult, _handle_provision_failure, _snapshot_from_panel_user, _utcnow_naive

log = logging.getLogger(__name__)

GIB = 1024 * 1024 * 1024


async def provision_renewal(order_id: int, config_id: int) -> ProvisionResult:
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        cfg = db.get(UserConfig, config_id)
        if not order or not cfg:
            return ProvisionResult(False, "سرویس برای تمدید یافت نشد.", order_id=order_id)
        if order.status == "active" and order.config_id == config_id:
            db.expunge(cfg)
            return ProvisionResult(True, "سرویس قبلاً تمدید شده است.", cfg, order_id, already_active=True)
        if cfg.user_id != order.user_id:
            return ProvisionResult(False, "مالکیت سرویس با سفارش مطابقت ندارد.", order_id=order_id)
        plan = db.get(Plan, order.plan_id) if order.plan_id else None
        if not plan:
            return ProvisionResult(False, "پلن تمدید یافت نشد.", order_id=order_id)
        panel_id = cfg.panel_id
        username = cfg.panel_username
        plan_id = plan.id
        add_days = int(plan.days or 0)
        add_gb = float(plan.traffic_gb or 0)
    finally:
        db.close()

    cur = await PanelManager.operate_on_panel(panel_id, "get_user", username=username)
    if not cur.success or not cur.user:
        return await _handle_provision_failure(order_id, f"خواندن وضعیت فعلی سرویس: {cur.message}", allow_compensation=False)

    now_ts = int(time.time())
    current_exp = cur.user.expire_at or 0
    is_expired = (current_exp > 0 and current_exp <= now_ts) or cur.user.status in ("expired", "limited", "disabled")
    base_ts = max(current_exp, now_ts) if add_days > 0 else 0
    new_expire_ts = (base_ts + add_days * 86400) if add_days > 0 else (current_exp or None)

    if add_gb > 0:
        remaining_bytes = max(0, (cur.user.data_limit or 0) - (cur.user.used_traffic or 0)) if not is_expired else 0
        new_limit_gb = (remaining_bytes / GIB) + add_gb
    else:
        new_limit_gb = 0.0  # unlimited

    # Reset usage first so the remaining quota becomes the new baseline. If the reset
    # fails we must NOT quietly hand the user less than they paid for: the new limit is
    # raised to cover the usage that is still counted, and the failure is recorded for
    # the operator instead of being swallowed.
    reset_ok = True
    if add_gb > 0:
        reset = await PanelManager.operate_on_panel(panel_id, "reset_traffic", username=username)
        reset_ok = bool(getattr(reset, "success", False))
        if not reset_ok:
            log.warning("Renewal of %s on panel %s: traffic reset failed (%s); "
                        "adjusting the new limit instead", username, panel_id, reset.message)
            used_gb = float(cur.user.used_traffic or 0) / GIB
            new_limit_gb += used_gb
    upd = await PanelManager.operate_on_panel(
        panel_id, "update_user",
        username=username,
        traffic_gb=new_limit_gb if add_gb > 0 else (0.0 if (cur.user.data_limit or 0) == 0 else None),
        expire_ts=new_expire_ts,
        status="active",
    )
    if not upd.success:
        return await _handle_provision_failure(order_id, f"به‌روزرسانی پنل: {upd.message}", allow_compensation=False)

    refreshed = await PanelManager.operate_on_panel(panel_id, "get_user", username=username)
    pu = (refreshed.user if refreshed.success and refreshed.user else upd.user) or cur.user
    snap = _snapshot_from_panel_user(panel_id, pu)

    db = SessionLocal()
    try:
        cfg = db.get(UserConfig, config_id)
        exp_ts = snap.get("expire_at") or new_expire_ts
        cfg.expire_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc).replace(tzinfo=None) if exp_ts else None
        cfg.traffic_gb = new_limit_gb if add_gb > 0 else 0.0
        cfg.days = (cfg.days or 0) + add_days
        cfg.plan_id = plan_id
        cfg.plan_name = plan.name if (plan := db.get(Plan, plan_id)) else cfg.plan_name
        cfg.status = "active"
        cfg.last_renewed = _utcnow_naive()
        cfg.notified_expiry = False
        if snap.get("subscription_url"):
            cfg.subscription_url = snap["subscription_url"]
        if snap.get("links"):
            cfg.config_links = snap["links"]
        db.execute(
            update(Order)
            .where(Order.id == order_id)
            .values(
                panel_id=panel_id, panel_snapshot=snap, config_id=config_id,
                status="active", attempts=Order.attempts + 1,
                last_error=None if reset_ok else "renewed without traffic reset (limit adjusted)",
                updated_at=_utcnow_naive(),
            )
        )
        db.commit()
        db.refresh(cfg)
        db.expunge(cfg)
        return ProvisionResult(True, "سرویس با موفقیت تمدید شد ✅", cfg, order_id)
    except Exception:
        db.rollback()
        log.exception("Renewal applied on panel but DB update failed for order %s", order_id)
        return ProvisionResult(False, "تمدید روی پنل انجام شد و ثبت نهایی در ربات در صف بازیابی است.", order_id=order_id)
    finally:
        db.close()
