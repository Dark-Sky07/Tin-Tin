"""Background jobs: order reconciliation, expiry alerts, auto-renew, license refresh, backups."""
import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import settings
from app.database import Payment, SessionLocal, User, UserConfig, get_setting, set_setting
from app.licensing import Edition, get_edition
from app.services.orders import deliver_order_if_needed, provision_order, reconcile_orders, reconcile_stale_payments
from app.utils.texts import esc, format_toman

log = logging.getLogger(__name__)

# Guards against two backups writing the same file (the job runs hourly and a snapshot
# of a large database can take longer than that).
_BACKUP_RUNNING = threading.Lock()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


async def job_reconcile(context) -> None:
    try:
        stats = await asyncio.to_thread(reconcile_stale_payments)
        ord_stats = await reconcile_orders(context.bot, limit=20)
        if stats.get("recovered_settling") or ord_stats.get("synced") or ord_stats.get("recovered"):
            log.info("Reconciliation: payments=%s orders=%s", stats, ord_stats)
    except Exception:
        log.exception("job_reconcile failed")


async def job_license_refresh(context) -> None:
    try:
        from app.licensing import refresh_license_cache
        await asyncio.to_thread(refresh_license_cache)
    except Exception as exc:
        log.warning("License cache refresh skipped/failed: %s", type(exc).__name__)


async def job_expiry_and_autorenew(context) -> None:
    """Send expiry reminders (3 days & 1 day) and process VIP wallet auto-renewals."""
    vip = get_edition() == Edition.VIP
    now = _now()
    db = SessionLocal()
    try:
        upcoming = (
            db.query(UserConfig)
            .filter(UserConfig.expire_at.isnot(None), UserConfig.status.in_(("active", "on_hold")))
            .all()
        )
        reminders: list[tuple[int, int, str, int]] = []
        autorenew_ids: list[int] = []
        for c in upcoming:
            exp = _naive(c.expire_at)
            if not exp:
                continue
            hours_left = (exp - now).total_seconds() / 3600.0
            if hours_left < -1:
                # Mark expired locally if > 1h past expiry
                c.status = "expired"
                continue
            if hours_left <= 72:
                already = c.notified_expiry or False
                if not already:
                    days = max(1, int(hours_left // 24) + (1 if hours_left % 24 > 0 else 0))
                    reminders.append((c.user_id, c.id, c.plan_name or "سرویس", days))
                    if not (vip and c.auto_renew and hours_left <= 24):
                        c.notified_expiry = True
                if vip and c.auto_renew and hours_left <= 24:
                    autorenew_ids.append(c.id)
        db.commit()
    finally:
        db.close()

    for uid, cid, name, days in reminders:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("♻️ تمدید سرویس", callback_data=f"cfg:renew:{cid}")]])
        try:
            await context.bot.send_message(
                uid,
                f"⏰ <b>یادآوری انقضای سرویس</b>\n\n"
                f"سرویس «{esc(name)}» حدود <b>{days} روز</b> دیگر منقضی می‌شود.\n"
                "برای جلوگیری از قطعی، از دکمه زیر تمدید کنید.",
                parse_mode="HTML", reply_markup=kb,
            )
        except Exception as exc:      # expired/blocked chat
            log.info("expiry reminder to %s failed: %s", uid, exc)

    for cid in autorenew_ids:
        await _auto_renew_config(context.bot, cid)


async def _auto_renew_config(bot, config_id: int) -> None:
    from app.services.sales import confirm_payment, create_pending_payment, quote_price

    db = SessionLocal()
    try:
        c = db.get(UserConfig, config_id)
        if not c or not c.auto_renew or c.status not in ("active", "on_hold"):
            return
        exp = _naive(c.expire_at)
        if not exp or (exp - _now()) > timedelta(hours=24):
            return
        # Don't create duplicate pending auto-renew payments
        recent = (
            db.query(Payment)
            .filter(Payment.user_id == c.user_id, Payment.status.in_(("pending", "paid", "settling")))
            .order_by(Payment.id.desc()).limit(20).all()
        )
        for p in recent:
            ex = p.extra or {}
            if ex.get("renew_config_id") == config_id and ex.get("auto_renew"):
                created = p.created_at or _now()
                if p.status == "paid" or (_now() - created) < timedelta(hours=12):
                    return
        plan_id = c.plan_id
        uid = c.user_id
    finally:
        db.close()

    if not plan_id:
        return
    quote = quote_price(plan_id, uid)
    if quote.error or quote.final_price <= 0:
        return
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.telegram_id == uid).first()
        if not u or (u.balance or 0) < quote.final_price:
            bal = u.balance if u else 0
        else:
            bal = None
    finally:
        db.close()
    if bal is not None:
        try:
            await bot.send_message(
                uid,
                f"🤖 تمدید خودکار سرویس «{esc(c.plan_name or '')}» به دلیل کافی نبودن موجودی کیف پول "
                f"({format_toman(bal)} از {format_toman(quote.final_price)}) انجام نشد. کیف پول را شارژ کنید.",
                parse_mode="HTML",
            )
        except Exception as exc:
            log.info("auto-renew insufficient-balance notice to %s failed: %s", uid, exc)
        db = SessionLocal()
        try:
            row = db.get(UserConfig, config_id)
            if row:
                row.notified_expiry = True
                db.commit()
        finally:
            db.close()
        return

    pid = create_pending_payment(uid, "balance", quote.final_price, {
        "plan_id": plan_id, "renew_config_id": config_id, "auto_renew": True,
    })
    settle = confirm_payment(pid)
    if settle.changed and settle.order_id:
        res = await provision_order(settle.order_id)
        if res.ok:
            await deliver_order_if_needed(bot, settle.order_id)
        try:
            await bot.send_message(uid, f"🤖 تمدید خودکار از کیف پول انجام شد ({format_toman(quote.final_price)}).")
        except Exception as exc:
            log.warning("auto-renew success notice to %s failed: %s", uid, exc)


async def job_daily_backup(context) -> None:
    if get_setting("auto_backup_enabled", "1") != "1":
        return
    now = _now()
    last = get_setting("last_backup_date", "")
    today = now.strftime("%Y-%m-%d")
    if last == today or now.hour < 3:
        return
    if not (settings.DATABASE_URL or "").startswith("sqlite"):
        return
    # One backup at a time: on a large database a run can outlast the hourly tick, and
    # two concurrent snapshots race on the same output name.
    if not _BACKUP_RUNNING.acquire(blocking=False):
        log.info("Daily backup skipped: previous run still in progress")
        return
    try:
        from app.services.backup import backup_directory, rotate_backups, write_encrypted_backup
        dest = backup_directory()
        path = await asyncio.to_thread(write_encrypted_backup, dest)
        await asyncio.to_thread(rotate_backups, dest, 7)
        set_setting("last_backup_date", today)
        set_setting("last_backup_status", "ok")
        log.info("Encrypted daily backup written: %s", path)
    except Exception as exc:
        # Remember the attempt. Otherwise a persistent failure (disk full, unwritable
        # directory) retries every hour and leaves partial snapshots behind; one try per
        # day plus a loud log is enough for the operator to notice in /diagnose.
        set_setting("last_backup_date", today)
        set_setting("last_backup_status", f"failed: {type(exc).__name__}")
        log.exception("Daily backup failed")
    finally:
        _BACKUP_RUNNING.release()


def register_jobs(application) -> None:
    jq = application.job_queue
    if jq is None:
        log.warning("JobQueue unavailable; install python-telegram-bot[job-queue] for scheduler tasks.")
        return
    # max_instances=1: never overlap a slow run with the next tick (PTB defaults to 1 but
    # being explicit documents the intent and survives a future default change).
    jq.run_repeating(job_reconcile, interval=max(30, settings.RECONCILE_MINUTES * 60), first=15,
                     name="reconcile_orders", job_kwargs={"max_instances": 1, "coalesce": True})
    jq.run_repeating(job_expiry_and_autorenew, interval=max(300, settings.EXPIRY_CHECK_MINUTES * 60), first=60,
                     name="expiry_autorenew", job_kwargs={"max_instances": 1, "coalesce": True})
    jq.run_repeating(job_license_refresh, interval=6 * 3600, first=120,
                     name="license_refresh", job_kwargs={"max_instances": 1, "coalesce": True})
    jq.run_repeating(job_daily_backup, interval=3600, first=180,
                     name="daily_backup", job_kwargs={"max_instances": 1, "coalesce": True})
