"""Customer Telegram flows: menu, plan browsing, checkout, receipts, wallet, configs, tickets."""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from app.config import settings
from app.database import (
    Payment, SessionLocal, Transaction, User, UserConfig,
    get_or_create_user, get_setting,
)
from app.licensing import Edition, get_edition
from app.panels.manager import PanelManager
from app.payments.base import PaymentRequest
from app.payments.manager import build_callback_url, get_gateway
from app.services.orders import deliver_order_if_needed, provision_order
from app.services.receipts import MANUAL_GATEWAYS, notify_admins_of_receipt, submit_receipt
from app.services.sales import (
    SettleResult, active_plans, confirm_payment, create_pending_payment, get_plan,
    methods_for_user, quote_price, verify_online_payment,
)
from app.services.tickets import (
    add_ticket_message, create_ticket, get_ticket, list_user_tickets,
    notify_admins_new_ticket, set_ticket_status,
)
from app.utils.helpers import is_admin, to_int
from app.utils.keyboards import (
    back_kb, charge_amounts_kb, config_list_kb, config_manage_kb, main_menu_kb,
    pay_methods_kb, plans_kb, support_kb, wallet_kb,
)
from app.utils.qr import make_qr
from app.utils.texts import (
    esc, format_days, format_toman, format_traffic, plan_card, welcome_text,
)

log = logging.getLogger(__name__)

USER_INPUT_KEYS = (
    "awaiting_receipt", "awaiting_payping_ref", "awaiting_discount",
    "awaiting_wallet_amount", "ticket_mode",
)
GIB = 1024 ** 3


def clear_user_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    for k in USER_INPUT_KEYS:
        context.user_data.pop(k, None)


class _BadCallback(ValueError):
    """Raised when callback_data carries a non-numeric id (crafted or corrupted)."""


def _cb_int(raw: str) -> int:
    """Parse an id out of callback_data without ever raising a bare ValueError.

    callback_data is attacker-controlled (a user can craft any bytes in it), so every
    id parse goes through here; the outer dispatcher turns it into a friendly reply.
    """
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise _BadCallback(str(raw)[:32]) from exc


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def is_banned_user(user_id: int) -> bool:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.telegram_id == user_id).first()
        return bool(u and u.is_banned)
    finally:
        db.close()


async def _safe_edit(q, text: str, reply_markup=None, parse_mode: str | None = "HTML"):
    try:
        if q.message and q.message.photo:
            await q.message.delete()
            await q.message.chat.send_message(text, reply_markup=reply_markup, parse_mode=parse_mode)
        else:
            await q.edit_message_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except BadRequest as exc:
        if "Message is not modified" in str(exc):
            return
        raise


def _rate_limited(user_id: int) -> bool:
    """True when this user is sending updates too fast (silently drop instead of queueing)."""
    try:
        from app.utils.ratelimit import check_rate_limit
        return not check_rate_limit(user_id)
    except Exception:
        return False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    clear_user_state(context)
    get_or_create_user(tg.id, tg.username, tg.first_name)
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.telegram_id == tg.id).first()
        if u:
            u.username = tg.username
            u.first_name = tg.first_name
            u.last_seen = _now()
            db.commit()
            if u.is_banned:
                await update.message.reply_text("⛔️ دسترسی حساب شما به ربات محدود شده است.")
                return
    finally:
        db.close()
    if context.args and context.args[0].startswith("ref_"):
        _set_referral(tg.id, context.args[0][4:])
    await update.message.reply_text(welcome_text(), reply_markup=main_menu_kb(is_admin(tg.id)), parse_mode="HTML")


def _set_referral(user_id: int, code: str):
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == user_id).first()
        ref = db.query(User).filter(User.referral_code == code.strip()).first()
        if user and ref and user.telegram_id != ref.telegram_id and not user.referred_by and not ref.is_banned:
            user.referred_by = ref.telegram_id
            db.commit()
    finally:
        db.close()


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await _menu_callback_inner(update, context)
    except _BadCallback as exc:
        # A crafted/incomplete callback_data must not surface a crash to the user.
        log.warning("menu_callback: malformed callback_data id %r", exc)
        try:
            await update.callback_query.answer("این گزینه معتبر نیست؛ منو را دوباره باز کنید.", show_alert=True)
        except Exception as answer_exc:
            log.debug("could not answer malformed callback: %s", answer_exc)


async def _menu_callback_inner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    uid = q.from_user.id
    # Never rate-limit destructive/idempotent state queries that the user may need
    # (checking a payment twice is safe and idempotent in confirm_payment).
    if data != "menu:main" and is_banned_user(uid):
        await q.answer("⛔️ دسترسی حساب شما محدود شده است.", show_alert=True)
        return
    if _rate_limited(uid) and not data.startswith(("pay:check:", "pay:baldopay:", "adm:")) and not is_admin(uid):
        try:
            await q.answer("⏳ کمی آرام‌تر! لطفاً چند لحظه بعد دوباره تلاش کنید.", show_alert=False)
        except Exception as exc:      # stale callback query, nothing to notify
            log.debug("rate-limit notice failed: %s", exc)
        return
    await q.answer()
    clear_user_state(context)

    if data == "menu:main":
        await _safe_edit(q, welcome_text(), reply_markup=main_menu_kb(is_admin(uid)))
    elif data == "buy:list":
        plans = active_plans()
        if not plans:
            await _safe_edit(q, "فعلاً پلنی برای فروش تعریف نشده است.", reply_markup=back_kb())
        else:
            await _safe_edit(q, "🛒 پلن موردنظر را انتخاب کنید:", reply_markup=plans_kb(plans))
    elif data.startswith("buy:detail:"):
        parts = data.split(":")
        plan = get_plan(_cb_int(parts[2]))
        code = parts[3] if len(parts) > 3 and parts[3] != "-" else None
        if not plan:
            await _safe_edit(q, "پلن پیدا نشد.", reply_markup=back_kb("buy:list"))
            return
        quote = quote_price(plan.id, uid, code)
        text = plan_card(plan)
        if code and not quote.error:
            text += f"\n🎟 کد تخفیف <code>{esc(quote.code)}</code> اعمال شد ({quote.code_pct:g}%)\n💵 مبلغ قابل پرداخت: <b>{format_toman(quote.final_price)}</b>"
        elif code and quote.error:
            text += f"\n⚠️ {esc(quote.error)}"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 پرداخت و خرید", callback_data=f"buy:pay:{plan.id}:{quote.code or '-'}")],
            [InlineKeyboardButton("🎟 کد تخفیف", callback_data=f"buy:disc:{plan.id}")],
            [InlineKeyboardButton("🔙 لیست پلن‌ها", callback_data="buy:list")],
        ])
        await _safe_edit(q, text, reply_markup=kb)
    elif data.startswith("buy:disc:"):
        plan_id = _cb_int(data.split(":")[-1])
        if get_edition() != Edition.VIP:
            from app.licensing import require_vip
            await _safe_edit(q, require_vip("کد تخفیف"), reply_markup=back_kb(f"buy:detail:{plan_id}"))
            return
        context.user_data["awaiting_discount"] = {"plan_id": plan_id}
        await _safe_edit(q, "🎟 کد تخفیف خود را ارسال کنید (برای لغو /cancel بفرستید):", reply_markup=back_kb(f"buy:detail:{plan_id}"))
    elif data.startswith("buy:pay:"):
        parts = data.split(":")
        plan_id = _cb_int(parts[2])
        code = parts[3] if len(parts) > 3 and parts[3] != "-" else None
        quote = quote_price(plan_id, uid, code)
        if quote.error:
            await _safe_edit(q, f"⚠️ {esc(quote.error)}", reply_markup=back_kb(f"buy:detail:{plan_id}"))
            return
        methods = methods_for_user()
        extra = [[InlineKeyboardButton("🎟 تغییر کد تخفیف", callback_data=f"buy:disc:{plan_id}")]] if get_edition() == Edition.VIP else []
        disc_line = f"\n🎟 تخفیف: <code>{esc(quote.code)}</code>" if quote.code else ""
        await _safe_edit(
            q,
            f"💰 مبلغ قابل پرداخت: <b>{format_toman(quote.final_price)}</b>{disc_line}\n\nروش پرداخت را انتخاب کنید:",
            reply_markup=pay_methods_kb(
                methods, lambda m: f"buy:gw:{plan_id}:{m}:{quote.code or '-'}", f"buy:detail:{plan_id}", extra,
            ),
        )
    elif data.startswith("buy:gw:"):
        await checkout(update, context, data)
    elif data.startswith("pay:check:"):
        await check_online_payment(update, context, _cb_int(data.split(":")[-1]))
    elif data.startswith("pay:receipt:"):
        pid = _cb_int(data.split(":")[-1])
        db = SessionLocal()
        try:
            p = db.get(Payment, pid)
            if not p or p.user_id != uid or p.status not in ("pending", "awaiting_review"):
                await _safe_edit(q, "این پرداخت دیگر قابل ارسال رسید نیست.", reply_markup=back_kb())
                return
            gw = p.gateway
        finally:
            db.close()
        context.user_data["awaiting_receipt"] = pid
        hint = (
            "هش تراکنش (TXID) ۶۴ رقمی ترون یا تصویر رسید را همینجا ارسال کنید."
            if gw == "crypto_manual"
            else "تصویر رسید واریز و شماره پیگیری کارت‌به‌کارت را همینجا ارسال کنید."
        )
        await _safe_edit(
            q,
            f"📤 <b>ثبت رسید پرداخت #{pid}</b>\n\n{hint}\n\n⚠️ هر رسید/کد پیگیری فقط یک‌بار قابل استفاده است.\nبرای انصراف /cancel بفرستید.",
            reply_markup=back_kb("menu:main"),
        )
    elif data.startswith("pay:baldopay:"):
        pid = _cb_int(data.split(":")[-1])
        # Ownership must be checked BEFORE settling: confirm_payment already debits the
        # wallet, so settling first would let anyone spend another user's balance by
        # replaying a callback token they saw in a forwarded message.
        db = SessionLocal()
        try:
            owner = db.query(Payment.user_id).filter(Payment.id == pid).scalar()
        finally:
            db.close()
        if owner != uid:
            log.warning("pay:baldopay rejected: payment %s belongs to %s, caller %s", pid, owner, uid)
            await q.answer("این پرداخت متعلق به شما نیست.", show_alert=True)
            return
        settle = confirm_payment(pid)
        if settle.user_id != uid:
            await q.answer("این پرداخت متعلق به شما نیست.", show_alert=True)
            return
        if settle.changed:
            await _safe_edit(q, "👛 پرداخت از کیف پول ثبت شد ✅ در حال آماده‌سازی سفارش...", reply_markup=back_kb())
            await notify_settled_payment(context.bot, pid, settle)
        else:
            await _safe_edit(q, settle.message or "پرداخت کیف پول انجام نشد.", reply_markup=back_kb("wallet:main"))
    elif data.startswith("pay:refid:"):
        pid = _cb_int(data.split(":")[-1])
        context.user_data["awaiting_payping_ref"] = pid
        await _safe_edit(q, f"🔢 کد پیگیری (refId) پی‌پینگ برای پرداخت #{pid} را ارسال کنید:", reply_markup=back_kb())
    elif data.startswith("pay:cancel:"):
        pid = _cb_int(data.split(":")[-1])
        db = SessionLocal()
        try:
            p = db.get(Payment, pid)
            if p and p.user_id == uid and p.status == "pending":
                p.status = "expired"
                p.updated_at = _now()
                db.commit()
        finally:
            db.close()
        await _safe_edit(q, "سفارش پرداخت لغو شد.", reply_markup=back_kb())
    elif data == "cfg:list":
        await show_configs(update)
    elif data.startswith("cfg:"):
        await config_callback(update, context, data)
    elif data.startswith("ren:"):
        await renewal_callback(update, context, data)
    elif data == "wallet:main":
        await show_wallet(q, uid)
    elif data == "wallet:charge":
        min_c = to_int(get_setting("wallet_min_charge", "10000"), 10000)
        await _safe_edit(
            q,
            f"💰 مبلغ شارژ کیف پول را انتخاب کنید (حداقل {format_toman(min_c)}):",
            reply_markup=charge_amounts_kb(),
        )
    elif data == "wallet:custom":
        min_c = to_int(get_setting("wallet_min_charge", "10000"), 10000)
        max_c = to_int(get_setting("wallet_max_charge", "10000000"), 10000000)
        context.user_data["awaiting_wallet_amount"] = True
        await _safe_edit(
            q,
            f"✏️ مبلغ دلخواه را به <b>تومان</b> وارد کنید ({format_toman(min_c)} تا {format_toman(max_c)}):",
            reply_markup=back_kb("wallet:charge"),
        )
    elif data.startswith("wallet:amt:"):
        amount = to_int(data.split(":")[-1], 0)
        min_c = to_int(get_setting("wallet_min_charge", "10000"), 10000)
        max_c = to_int(get_setting("wallet_max_charge", "10000000"), 10000000)
        if amount < min_c or amount > max_c:
            await q.answer("مبلغ خارج از محدوده مجاز است.", show_alert=True)
            return
        methods = [m for m in methods_for_user() if m != "balance"]
        if not methods:
            await _safe_edit(q, "در حال حاضر درگاه پرداختی فعال نیست.", reply_markup=back_kb("wallet:main"))
            return
        await _safe_edit(
            q,
            f"💰 شارژ کیف پول به مبلغ <b>{format_toman(amount)}</b>\nروش پرداخت را انتخاب کنید:",
            reply_markup=pay_methods_kb(methods, lambda m: f"wallet:gw:{amount}:{m}", "wallet:charge"),
        )
    elif data.startswith("wallet:gw:"):
        _, _, amount_s, gw = data.split(":", 3)
        await start_wallet_topup(q, context, uid, to_int(amount_s, 0), gw)
    elif data.startswith("wallet:tx"):
        page = _cb_int(data.split(":")[-1]) if data.count(":") == 2 else 0
        await show_wallet_transactions(q, uid, page)
    elif data == "ref:main":
        if get_edition() != Edition.VIP:
            from app.licensing import require_vip
            await _safe_edit(q, require_vip("زیرمجموعه‌گیری"), reply_markup=back_kb())
            return
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == uid).first()
            code = user.referral_code if user else ""
            invited = db.query(User).filter(User.referred_by == uid).count()
            earned = (
                db.query(Transaction)
                .filter(Transaction.user_id == uid, Transaction.type == "referral")
                .all()
            )
            total_earned = sum(t.amount for t in earned)
        finally:
            db.close()
        me = await context.bot.get_me()
        pct = get_setting("referral_percent", "10")
        await _safe_edit(
            q,
            f"👥 <b>زیرمجموعه‌گیری</b>\n\n"
            f"با دعوت دوستان، <b>{esc(pct)}٪</b> از مبلغ خرید آن‌ها به کیف پول شما اضافه می‌شود.\n\n"
            f"👤 تعداد دعوت‌شده‌ها: <b>{invited}</b>\n"
            f"🎁 مجموع پاداش: <b>{format_toman(total_earned)}</b>\n\n"
            f"🔗 لینک اختصاصی شما:\n<code>https://t.me/{me.username}?start=ref_{esc(code)}</code>",
            reply_markup=back_kb(),
        )
    elif data == "sup:main":
        vip = get_edition() == Edition.VIP
        support = get_setting("support_username", "").strip().lstrip("@")
        tickets = list_user_tickets(uid) if vip else []
        text = "🎧 <b>پشتیبانی</b>\n\n"
        if vip:
            text += "می‌توانید تیکت جدید ثبت کنید یا تیکت‌های قبلی را پیگیری نمایید."
        else:
            text += f"برای ارتباط با پشتیبانی به @{esc(support)} پیام دهید." if support else "بخش تیکتینگ در نسخهٔ VIP فعال است."
        if support:
            text += f"\n📮 آیدی پشتیبانی: @{esc(support)}"
        await _safe_edit(q, text, reply_markup=support_kb(tickets, vip))
    elif data == "sup:new":
        if get_edition() != Edition.VIP:
            await q.answer("تیکتینگ فقط در نسخه VIP است.", show_alert=True)
            return
        context.user_data["ticket_mode"] = {"ticket_id": None}
        await _safe_edit(q, "📝 موضوع و متن پیام خود را ارسال کنید (می‌توانید عکس هم بفرستید).\nبرای لغو /cancel بفرستید.", reply_markup=back_kb("sup:main"))
    elif data.startswith("sup:view:"):
        tid = _cb_int(data.split(":")[-1])
        t, msgs = get_ticket(tid, uid)
        if not t:
            await _safe_edit(q, "تیکت یافت نشد.", reply_markup=back_kb("sup:main"))
            return
        lines = [f"🎟 <b>تیکت #{t.id}</b> — وضعیت: {esc(t.status)}", f"📌 {esc(t.subject or '')}", ""]
        for m in msgs[-8:]:
            who = "👨‍💼 پشتیبانی" if m.is_admin else "👤 شما"
            lines.append(f"{who}: {esc(m.body[:400])}")
        rows = []
        if t.status != "closed":
            rows.append([InlineKeyboardButton("✏️ ارسال پاسخ", callback_data=f"sup:reply:{t.id}"),
                         InlineKeyboardButton("✅ بستن تیکت", callback_data=f"sup:close:{t.id}")])
        rows.append([InlineKeyboardButton("🔙 پشتیبانی", callback_data="sup:main")])
        await _safe_edit(q, "\n\n".join(lines)[:4000], reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("sup:reply:"):
        tid = _cb_int(data.split(":")[-1])
        context.user_data["ticket_mode"] = {"ticket_id": tid}
        await _safe_edit(q, f"✏️ پیام خود را برای تیکت #{tid} ارسال کنید:", reply_markup=back_kb(f"sup:view:{tid}"))
    elif data.startswith("sup:close:"):
        tid = _cb_int(data.split(":")[-1])
        set_ticket_status(tid, "closed", uid)
        await _safe_edit(q, "تیکت بسته شد.", reply_markup=back_kb("sup:main"))
    elif data.startswith("page:"):
        page = data.split(":")[-1]
        titles = {"policy": "📜 قوانین، حریم خصوصی و بازپرداخت", "terms": "📜 قوانین استفاده", "privacy": "🔐 حریم خصوصی", "refund": "💸 سیاست بازپرداخت"}
        keys = {"policy": ("terms_of_service", "privacy_policy", "refund_policy"), "terms": ("terms_of_service",), "privacy": ("privacy_policy",), "refund": ("refund_policy",)}
        labels = {"terms_of_service": "قوانین استفاده", "privacy_policy": "حریم خصوصی", "refund_policy": "بازپرداخت"}
        blocks = []
        for key in keys.get(page, ()):
            val = get_setting(key, "").strip()
            if val:
                blocks.append(f"<b>{labels[key]}</b>\n{esc(val[:1500])}")
        support = get_setting("support_username", "").strip().lstrip("@")
        body = "\n\n".join(blocks) if blocks else "هنوز متن سیاست‌ها توسط مدیر تنظیم نشده است."
        if support:
            body += f"\n\n📮 پشتیبانی: @{esc(support)}"
        await _safe_edit(q, f"{titles.get(page, '📜 سیاست‌ها')}\n\n{body}"[:4000], reply_markup=back_kb("sup:main"))
    else:
        await _safe_edit(q, "دستور نامعتبر بود.", reply_markup=back_kb())


# ═══════════════════════════════════════════════════════════
# Checkout & settlement
# ═══════════════════════════════════════════════════════════

async def checkout(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    uid = q.from_user.id
    parts = data.split(":")
    # buy:gw:{plan_id}:{gateway}[:discount_code]
    plan_id = _cb_int(parts[2])
    gateway_name = parts[3]
    code = parts[4] if len(parts) > 4 and parts[4] != "-" else None
    quote = quote_price(plan_id, uid, code)
    if quote.error:
        await _safe_edit(q, f"⚠️ {esc(quote.error)}", reply_markup=back_kb(f"buy:detail:{plan_id}"))
        return
    if quote.final_price <= 0:
        # 100% discount / free plan: grant directly through order pipeline.
        pid = create_pending_payment(uid, "admin_grant", 1, {"plan_id": plan_id, "free": True})
        db = SessionLocal()
        try:
            p = db.get(Payment, pid)
            p.amount = 0
            p.status = "paid"
            p.paid_at = _now()
            if p.order:
                p.order.status = "provisioning"
            db.commit()
            oid = p.order.id if p.order else None
        finally:
            db.close()
        if oid:
            await _safe_edit(q, "🎁 پلن رایگان شما فعال شد! در حال ساخت سرویس...")
            res = await provision_order(oid)
            if res.ok:
                await deliver_order_if_needed(context.bot, oid)
            else:
                await context.bot.send_message(uid, res.message)
        return

    extra = {"plan_id": plan_id}
    if quote.code_id:
        extra["discount_code_id"] = quote.code_id
        extra["discount_code"] = quote.code
    await _execute_gateway_payment(
        q, context, uid, gateway_name, quote.final_price, extra,
        description=f"خرید {get_plan(plan_id).name}",
        back_target=f"buy:pay:{plan_id}:{code or '-'}",
    )


async def start_wallet_topup(q, context, uid: int, amount: int, gateway_name: str):
    min_c = to_int(get_setting("wallet_min_charge", "10000"), 10000)
    max_c = to_int(get_setting("wallet_max_charge", "10000000"), 10000000)
    if amount < min_c or amount > max_c:
        await _safe_edit(q, "مبلغ شارژ خارج از محدوده مجاز است.", reply_markup=back_kb("wallet:charge"))
        return
    await _execute_gateway_payment(
        q, context, uid, gateway_name, amount, {"purpose": "wallet_charge"},
        description=f"شارژ کیف پول {amount:,} تومان", back_target="wallet:charge",
    )


async def _execute_gateway_payment(
    q, context, uid: int, gateway_name: str, amount: int, extra: dict, description: str, back_target: str,
):
    get_or_create_user(uid, q.from_user.username, q.from_user.first_name)
    allowed = methods_for_user()
    if gateway_name not in allowed:
        await _safe_edit(q, "این روش پرداخت در دسترس نیست.", reply_markup=back_kb(back_target))
        return
    gateway = get_gateway(gateway_name)
    if not gateway:
        await _safe_edit(q, "این روش پرداخت در دسترس نیست.", reply_markup=back_kb(back_target))
        return

    if gateway_name == "balance":
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.telegram_id == uid).first()
            bal = u.balance if u else 0
        finally:
            db.close()
        if bal < amount:
            await _safe_edit(
                q,
                f"موجودی کیف پول شما ({format_toman(bal)}) برای این خرید کافی نیست.",
                reply_markup=back_kb("wallet:charge", "💰 شارژ کیف پول"),
            )
            return
        # Explicit confirmation before deducting wallet balance.
        # Store exact payment intent server-side; callback only references the payment id.
        pid = create_pending_payment(uid, "balance", amount, extra)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"✅ تایید پرداخت {format_toman(amount)}", callback_data=f"pay:baldopay:{pid}")],
            [InlineKeyboardButton("🔙 انصراف", callback_data=f"pay:cancel:{pid}")],
        ])
        await _safe_edit(
            q,
            f"👛 <b>تایید پرداخت از کیف پول</b>\n\n"
            f"📝 {esc(description)}\n"
            f"💰 مبلغ کسرشده: <b>{format_toman(amount)}</b>\n"
            f"موجودی فعلی: {format_toman(bal)}",
            reply_markup=kb,
        )
        return

    payment_id = create_pending_payment(uid, gateway_name, amount, extra)
    try:
        response = await gateway.create_payment(PaymentRequest(
            amount=int(amount), user_id=uid, description=description,
            callback_url=build_callback_url(gateway_name), payment_id=payment_id, extra=extra,
        ))
    except Exception as exc:
        log.warning("create_payment failed gateway=%s payment=%s: %s", gateway_name, payment_id, type(exc).__name__)
        response = None
    if response is None:
        _mark_payment_failed(payment_id)
        await _safe_edit(q, "خطا در اتصال به درگاه پرداخت؛ لطفاً کمی بعد دوباره تلاش کنید.", reply_markup=back_kb(back_target))
        return

    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if not response.success:
            p.status = "failed"
            p.updated_at = _now()
            db.commit()
            await _safe_edit(q, f"ایجاد پرداخت ناموفق بود:\n{esc(response.message)}", reply_markup=back_kb(back_target))
            return
        p.authority = response.authority
        p.card_number = (response.extra or {}).get("card_number")
        p.extra = {**(p.extra or {}), **(response.extra or {})}
        p.updated_at = _now()
        db.commit()
    finally:
        db.close()

    if gateway_name in MANUAL_GATEWAYS:
        await _show_manual_payment_instructions(q, payment_id, amount, gateway_name, response)
    elif gateway_name == "nowpayments":
        ex = response.extra or {}
        rows = [
            [InlineKeyboardButton("✅ بررسی پرداخت", callback_data=f"pay:check:{payment_id}")],
            [InlineKeyboardButton("❌ انصراف", callback_data=f"pay:cancel:{payment_id}")],
            [InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu:main")],
        ]
        await _safe_edit(
            q,
            f"₮ <b>پرداخت NowPayments</b> — سفارش <code>#{payment_id}</code>\n\n"
            f"مبلغ دقیق واریز: <code>{esc(ex.get('pay_amount'))}</code> <b>{esc(str(ex.get('pay_currency', 'usdttrc20')).upper())}</b>\n"
            f"شبکه: <b>{esc(ex.get('network', 'TRC20'))}</b>\n"
            f"آدرس مقصد:\n<code>{esc(response.payment_url)}</code>\n\n"
            "⚠️ فقط روی شبکه TRC20 واریز کنید. پس از واریز، دکمهٔ «بررسی پرداخت» را بزنید.",
            reply_markup=InlineKeyboardMarkup(rows),
        )
    else:
        rows = []
        if response.payment_url:
            rows.append([InlineKeyboardButton("💳 رفتن به درگاه پرداخت", url=response.payment_url)])
        rows.append([InlineKeyboardButton("✅ بررسی وضعیت پرداخت", callback_data=f"pay:check:{payment_id}")])
        if gateway_name == "payping" and not build_callback_url("payping"):
            rows.append([InlineKeyboardButton("🔢 ثبت کد پیگیری پی‌پینگ", callback_data=f"pay:refid:{payment_id}")])
        rows.append([InlineKeyboardButton("❌ انصراف", callback_data=f"pay:cancel:{payment_id}")])
        await _safe_edit(
            q,
            f"💳 <b>پرداخت آنلاین</b>\n\n"
            f"📝 {esc(description)}\n"
            f"💰 مبلغ: <b>{format_toman(amount)}</b>\n"
            f"🔖 شمارهٔ سفارش: <code>{payment_id}</code>\n\n"
            "پس از پرداخت، روی «بررسی وضعیت پرداخت» بزنید."
            + ("" if build_callback_url(gateway_name) else "\n(تأیید خودکار پس از بازگشت با دکمه بررسی انجام می‌شود.)"),
            reply_markup=InlineKeyboardMarkup(rows),
        )


async def _show_manual_payment_instructions(q, payment_id: int, amount: int, gateway_name: str, response):
    ex = response.extra or {}
    if gateway_name == "crypto_manual":
        detail = (
            f"₮ <b>پرداخت تتر (USDT - TRC20)</b>\n\n"
            f"مبلغ معادل: <b>{esc(ex.get('usdt_amount'))} USDT</b> (معادل {format_toman(amount)})\n"
            f"نرخ محاسبه: {format_toman(to_int(ex.get('usdt_rate'), 0))}\n"
            f"شبکه: <b>TRON (TRC20)</b>\n"
            f"آدرس کیف پول مقصد:\n<code>{esc(response.payment_url)}</code>"
        )
        hint = "پس از واریز، <b>TXID (هش ۶۴ رقمی تراکنش)</b> یا تصویر رسید را ارسال کنید."
    else:
        card_disp = ex.get("card_display") or response.payment_url
        detail = (
            f"🏦 <b>پرداخت کارت‌به‌کارت</b>\n\n"
            f"💰 مبلغ واریز: <b>{format_toman(amount)}</b>\n"
            f"💳 شماره کارت:\n<code>{esc(response.payment_url)}</code>\n"
            f"نمایش کارت: <code>{esc(card_disp)}</code>\n"
            + (f"👤 به نام: <b>{esc(ex.get('owner'))}</b>\n" if ex.get("owner") else "")
            + (f"🏛 بانک: {esc(ex.get('bank'))}\n" if ex.get("bank") else "")
        )
        hint = "پس از کارت‌به‌کارت، <b>تصویر رسید</b> و <b>شماره پیگیری</b> را همینجا ارسال کنید."
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 ارسال رسید / کد پیگیری", callback_data=f"pay:receipt:{payment_id}")],
        [InlineKeyboardButton("❌ انصراف از سفارش", callback_data=f"pay:cancel:{payment_id}")],
    ])
    await _safe_edit(
        q,
        f"{detail}\n\n🔖 شماره سفارش: <code>#{payment_id}</code>\n\n{hint}\n"
        "⏱ پس از ارسال رسید، وضعیت «در انتظار بررسی مدیر» می‌شود و نتیجه به شما اطلاع داده خواهد شد.",
        reply_markup=kb,
    )


def _mark_payment_failed(payment_id: int):
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if p and p.status == "pending":
            p.status = "failed"
            p.updated_at = _now()
            db.commit()
    finally:
        db.close()


async def notify_settled_payment(bot, payment_id: int, settle: SettleResult):
    """Shared post-settlement notification + Order provisioning for button checks, callbacks & admin approvals."""
    if not settle.changed:
        return
    if settle.referrer_id and settle.referral_bonus > 0:
        try:
            await bot.send_message(
                settle.referrer_id,
                f"🎁 پاداش زیرمجموعه‌گیری: مبلغ <b>{format_toman(settle.referral_bonus)}</b> "
                f"از خرید زیرمجموعه به کیف پول شما اضافه شد.",
                parse_mode="HTML",
            )
        except Exception:
            log.warning("Could not notify referrer %s", settle.referrer_id)

    if settle.order_id:
        res = await provision_order(settle.order_id)
        if res.ok:
            await deliver_order_if_needed(bot, settle.order_id)
        else:
            try:
                await bot.send_message(
                    settle.user_id,
                    f"✅ پرداخت سفارش #{payment_id} تأیید شد.\n{res.message}",
                )
            except Exception as exc:
                log.warning("payment %s confirmation DM to %s failed: %s", payment_id, settle.user_id, exc)
            if not res.ok:
                await _notify_admins_order_issue(bot, settle.order_id, payment_id, res.message)
    else:
        try:
            await bot.send_message(
                settle.user_id,
                f"✅ پرداخت شما با موفقیت تأیید شد و مبلغ <b>{format_toman(_payment_amount(payment_id))}</b> به کیف پول شما اضافه شد.",
                parse_mode="HTML",
            )
        except Exception as exc:
            log.warning("wallet top-up notice to %s failed: %s", settle.user_id, exc)


async def _notify_admins_order_issue(bot, order_id: int, payment_id: int, message: str):
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("📦 مدیریت سفارش", callback_data=f"adm:ordview:{order_id}")]])
    for aid in settings.admin_ids:
        try:
            await bot.send_message(
                aid,
                f"⚠️ پرداخت #{payment_id} تأیید شد اما تحویل سفارش #{order_id} نیازمند بررسی است:\n{esc(message[:300])}",
                parse_mode="HTML", reply_markup=kb,
            )
        except Exception as exc:
            log.warning("order-issue alert to admin %s failed: %s", aid, exc)


def _payment_amount(payment_id: int) -> float:
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        return p.amount if p else 0.0
    finally:
        db.close()


async def check_online_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, payment_id: int):
    q = update.callback_query
    outcome = await verify_online_payment(payment_id, expected_user_id=q.from_user.id)
    if not outcome.payment_found:
        await q.answer("پرداخت پیدا نشد یا متعلق به شما نیست.", show_alert=True)
        return
    if outcome.settle and outcome.settle.changed:
        await q.answer("پرداخت تأیید و ثبت شد ✅", show_alert=True)
        await _safe_edit(q, "✅ پرداخت تأیید شد! در حال آماده‌سازی...", reply_markup=back_kb())
        await notify_settled_payment(context.bot, payment_id, outcome.settle)
        return
    if outcome.already_paid:
        # Ensure provisioning/delivery is complete even if bot restarted mid-flight.
        db = SessionLocal()
        try:
            p = db.get(Payment, payment_id)
            oid = p.order.id if p and p.order else None
        finally:
            db.close()
        if oid:
            res = await provision_order(oid)
            if res.ok:
                sent = await deliver_order_if_needed(context.bot, oid)
                await q.answer("پرداخت قبلاً ثبت شده است ✅" + (" سرویس ارسال شد." if sent else ""), show_alert=True)
                return
        await q.answer("این پرداخت قبلاً ثبت شده است ✅", show_alert=True)
        return
    if outcome.settle and not outcome.settle.changed and outcome.settle.status in ("failed", "error", "expired"):
        await q.answer(outcome.settle.message[:180], show_alert=True)
        return
    msg = outcome.verify.message if outcome.verify else "پرداخت هنوز تأیید نشده است."
    await q.answer(msg[:190], show_alert=True)


# ═══════════════════════════════════════════════════════════
# Wallet & Service management & Renewal
# ═══════════════════════════════════════════════════════════

async def show_wallet(q, uid: int):
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == uid).first()
        balance = user.balance if user else 0
        total_spent = user.total_spent if user else 0
    finally:
        db.close()
    await _safe_edit(
        q,
        f"👛 <b>کیف پول</b>\n\n💵 موجودی فعلی: <b>{format_toman(balance)}</b>\n📊 مجموع خریدها: {format_toman(total_spent)}",
        reply_markup=wallet_kb(),
    )


async def show_wallet_transactions(q, uid: int, page: int = 0):
    page = max(0, page)
    db = SessionLocal()
    try:
        rows = (
            db.query(Transaction)
            .filter(Transaction.user_id == uid)
            .order_by(Transaction.id.desc())
            .offset(page * 8).limit(9).all()
        )
    finally:
        db.close()
    if not rows:
        await _safe_edit(q, "هنوز تراکنشی ثبت نشده است.", reply_markup=back_kb("wallet:main"))
        return
    has_next = len(rows) > 8
    rows = rows[:8]
    labels = {
        "charge": "شارژ", "purchase": "خرید از کیف پول", "purchase_external": "خرید آنلاین",
        "refund": "عودت وجه", "bonus": "هدیه", "referral": "پاداش دعوت", "admin_adjust": "تغییر مدیر",
    }
    lines = ["📜 <b>تراکنش‌های کیف پول</b>", ""]
    for t in rows:
        sign = "+" if t.type in ("charge", "refund", "bonus", "referral") or t.amount > 0 else ""
        dt = t.created_at.strftime("%Y-%m-%d") if t.created_at else ""
        lines.append(f"• {labels.get(t.type, t.type)}: <b>{sign}{t.amount:,.0f}</b> ت ({dt})")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"wallet:tx:{page - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"wallet:tx:{page + 1}"))
    kb = [nav] if nav else []
    kb.append([InlineKeyboardButton("🔙 کیف پول", callback_data="wallet:main")])
    await _safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb))


async def show_configs(update: Update):
    q = update.callback_query
    db = SessionLocal()
    try:
        rows = db.query(UserConfig).filter(UserConfig.user_id == q.from_user.id).order_by(UserConfig.created_at.desc()).limit(30).all()
        db.expunge_all()
    finally:
        db.close()
    if not rows:
        await _safe_edit(q, "هنوز سرویسی ندارید. از بخش «خرید سرویس» اقدام کنید.", reply_markup=back_kb("buy:list", "🛒 خرید سرویس"))
        return
    await _safe_edit(q, "📂 <b>سرویس‌های من</b>\nبرای مشاهده مصرف، لینک و تمدید، سرویس را انتخاب کنید:", reply_markup=config_list_kb(rows))


async def config_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    uid = q.from_user.id
    parts = data.split(":")
    action = parts[1]
    cid = _cb_int(parts[2])
    db = SessionLocal()
    try:
        cfg = db.get(UserConfig, cid)
        if not cfg or cfg.user_id != uid:
            await _safe_edit(q, "سرویس یافت نشد.", reply_markup=back_kb("cfg:list"))
            return
        panel_id, username = cfg.panel_id, cfg.panel_username
    finally:
        db.close()

    if action in ("view", "sync"):
        if action == "view":
            db = SessionLocal()
            try:
                c = db.get(UserConfig, cid)
                last = _naive(c.last_synced)
                fresh = last is not None and (_now() - last) < timedelta(seconds=30)
            finally:
                db.close()
        else:
            fresh = False
        if not fresh:
            res = await PanelManager.operate_on_panel(panel_id, "get_user", username=username)
            if res.success and res.user:
                pu = res.user
                db = SessionLocal()
                try:
                    c = db.get(UserConfig, cid)
                    if c:
                        c.used_gb = (pu.used_traffic or 0) / GIB
                        if pu.data_limit and pu.data_limit > 0:
                            c.traffic_gb = pu.data_limit / GIB
                        if pu.expire_at:
                            c.expire_at = datetime.fromtimestamp(pu.expire_at, tz=timezone.utc).replace(tzinfo=None)
                        if pu.status:
                            c.status = pu.status
                        if pu.subscription_url:
                            c.subscription_url = pu.subscription_url
                        if pu.links:
                            c.config_links = pu.links
                        c.last_synced = _now()
                        db.commit()
                finally:
                    db.close()
            elif action == "sync":
                await q.answer(f"بروزرسانی از پنل ناموفق بود: {res.message[:100]}", show_alert=True)

        db = SessionLocal()
        try:
            c = db.get(UserConfig, cid)
            used = c.used_gb or 0.0
            limit = c.traffic_gb or 0.0
            remain = max(0.0, limit - used) if limit > 0 else None
            exp_str = c.expire_at.strftime("%Y-%m-%d %H:%M") if c.expire_at else "نامحدود"
            days_left = ""
            if c.expire_at:
                delta = (c.expire_at - _now()).total_seconds()
                days_left = f" ({max(0, int(delta // 86400))} روز باقی‌مانده)" if delta > 0 else " (منقضی شده)"
            status_fa = {"active": "🟢 فعال", "on_hold": "⏸ در انتظار اولین اتصال", "expired": "🔴 منقضی", "limited": "🟠 اتمام حجم", "disabled": "⚫️ غیرفعال"}.get(c.status, c.status)
            pct = min(100, int(used / limit * 100)) if limit > 0 else 0
            bar = ("▰" * (pct // 10)) + ("▱" * (10 - pct // 10)) if limit > 0 else ""
            text = (
                f"📦 <b>{esc(c.plan_name or 'سرویس')}</b>\n"
                f"وضعیت: {status_fa}\n"
                f"👤 نام کاربری: <code>{esc(c.panel_username)}</code>\n\n"
                f"📶 حجم کل: <b>{format_traffic(limit)}</b>\n"
                f"📊 مصرف‌شده: {used:.2f} گیگابایت\n"
                + (f"⏳ باقی‌مانده: <b>{remain:.2f}</b> گیگابایت\n{bar} {pct}%\n" if remain is not None else "")
                + f"\n⏰ انقضا: {exp_str}{days_left}"
            )
            auto = bool(c.auto_renew)
        finally:
            db.close()
        await _safe_edit(q, text, reply_markup=config_manage_kb(cid, auto, can_renew=True))

    elif action == "sub":
        db = SessionLocal()
        try:
            c = db.get(UserConfig, cid)
            sub = c.subscription_url
            name = c.plan_name
        finally:
            db.close()
        if not sub:
            await q.answer("لینک سابسکریپشن برای این سرویس موجود نیست.", show_alert=True)
            return
        qr_buf = await asyncio.to_thread(make_qr, sub)
        text = f"🔗 <b>لینک سابسکریپشن {esc(name or '')}</b>\n\n<code>{esc(sub)}</code>\n\nدر اپلیکیشن Hiddify / v2rayNG / Streisand از گزینه Add from Clipboard یا اسکن QR استفاده کنید."
        if qr_buf:
            qr_buf.name = "sub_qr.png"
            await context.bot.send_photo(uid, photo=qr_buf, caption=text[:1024], parse_mode="HTML")
        else:
            await context.bot.send_message(uid, text, parse_mode="HTML")

    elif action == "links":
        db = SessionLocal()
        try:
            c = db.get(UserConfig, cid)
            links = list(c.config_links or [])
            sub = c.subscription_url
        finally:
            db.close()
        chunks: list[str] = []
        cur: list[str] = []
        cur_len = 0
        if sub:
            cur.append(f"<code>{esc(sub)}</code>")
        for link in links:
            line = f"<code>{esc(link)}</code>"
            if cur_len + len(line) > 3500 and cur:
                chunks.append("\n\n".join(cur))
                cur, cur_len = [], 0
            cur.append(line)
            cur_len += len(line)
        if cur:
            chunks.append("\n\n".join(cur))
        if not chunks:
            await q.answer("لینکی برای این سرویس ثبت نشده است.", show_alert=True)
            return
        for chunk in chunks:
            await context.bot.send_message(uid, chunk, parse_mode="HTML")

    elif action == "autorenew":
        if get_edition() != Edition.VIP:
            from app.licensing import require_vip
            await q.answer(require_vip("تمدید خودکار"), show_alert=True)
            return
        db = SessionLocal()
        try:
            c = db.get(UserConfig, cid)
            c.auto_renew = not bool(c.auto_renew)
            val = c.auto_renew
            db.commit()
        finally:
            db.close()
        await q.answer("تمدید خودکار فعال شد ✅" if val else "تمدید خودکار خاموش شد")
        await config_callback(update, context, f"cfg:view:{cid}")

    elif action == "revoke":
        if get_edition() != Edition.VIP:
            from app.licensing import require_vip
            await q.answer(require_vip("ابطال لینک سابسکریپشن"), show_alert=True)
            return
        res = await PanelManager.operate_on_panel(panel_id, "revoke_subscription", username=username)
        if res.success and res.user:
            db = SessionLocal()
            try:
                c = db.get(UserConfig, cid)
                if c:
                    if res.user.subscription_url:
                        c.subscription_url = res.user.subscription_url
                    if res.user.links:
                        c.config_links = res.user.links
                    db.commit()
            finally:
                db.close()
            await q.answer("لینک قبلی ابطال و لینک جدید صادر شد ✅", show_alert=True)
            await config_callback(update, context, f"cfg:sub:{cid}")
        else:
            await q.answer(res.message[:180], show_alert=True)

    elif action == "renew":
        plans = active_plans()
        if not plans:
            await _safe_edit(q, "پلنی برای تمدید تعریف نشده است.", reply_markup=back_kb(f"cfg:view:{cid}"))
            return
        await _safe_edit(
            q,
            "♻️ <b>تمدید سرویس</b>\nپلن تمدید را انتخاب کنید:\n"
            "<i>اگر سرویس منقضی شده باشد، مدت از امروز محاسبه می‌شود؛ در غیر این صورت به تاریخ فعلی اضافه می‌گردد.</i>",
            reply_markup=plans_kb(plans, prefix=f"ren:plan:{cid}", back=f"cfg:view:{cid}"),
        )


async def renewal_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    uid = q.from_user.id
    parts = data.split(":")
    action = parts[1]
    cid = _cb_int(parts[2])
    db = SessionLocal()
    try:
        cfg = db.get(UserConfig, cid)
        if not cfg or cfg.user_id != uid:
            await _safe_edit(q, "سرویس یافت نشد.", reply_markup=back_kb("cfg:list"))
            return
    finally:
        db.close()

    if action == "plan":
        plan_id = _cb_int(parts[3])
        quote = quote_price(plan_id, uid)
        if quote.error:
            await _safe_edit(q, esc(quote.error), reply_markup=back_kb(f"cfg:renew:{cid}"))
            return
        plan = get_plan(plan_id)
        methods = methods_for_user()
        await _safe_edit(
            q,
            f"♻️ تمدید با پلن <b>{esc(plan.name)}</b>\n"
            f"➕ {format_days(plan.days)} — {format_traffic(plan.traffic_gb)}\n"
            f"💰 مبلغ: <b>{format_toman(quote.final_price)}</b>\n\nروش پرداخت را انتخاب کنید:",
            reply_markup=pay_methods_kb(methods, lambda m: f"ren:gw:{cid}:{plan_id}:{m}", f"cfg:renew:{cid}"),
        )
    elif action == "gw":
        plan_id = _cb_int(parts[3])
        gw = parts[4]
        quote = quote_price(plan_id, uid)
        if quote.error:
            await _safe_edit(q, esc(quote.error), reply_markup=back_kb(f"cfg:renew:{cid}"))
            return
        extra = {"plan_id": plan_id, "renew_config_id": cid}
        await _execute_gateway_payment(
            q, context, uid, gw, quote.final_price, extra,
            description=f"تمدید سرویس با {get_plan(plan_id).name}", back_target=f"ren:plan:{cid}:{plan_id}",
        )


# ═══════════════════════════════════════════════════════════
# Text & Media input handlers
# ═══════════════════════════════════════════════════════════

async def user_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle photo/document uploads: receipts or ticket attachments. Returns True if consumed."""
    msg = update.message
    if not msg:
        return False
    uid = update.effective_user.id
    if is_banned_user(uid):
        return True
    photo = msg.photo[-1] if msg.photo else None
    doc = msg.document
    if not photo and not doc:
        return False
    file_id = photo.file_id if photo else doc.file_id
    unique_id = photo.file_unique_id if photo else doc.file_unique_id
    ftype = "photo" if photo else "document"
    caption = (msg.caption or "").strip()

    pid = context.user_data.get("awaiting_receipt")
    if not pid:
        # Auto-attach if user has exactly one recent unpaid manual payment awaiting receipt.
        db = SessionLocal()
        try:
            cutoff = _now() - timedelta(hours=24)
            candidates = (
                db.query(Payment)
                .filter(
                    Payment.user_id == uid,
                    Payment.gateway.in_(tuple(MANUAL_GATEWAYS)),
                    Payment.status.in_(("pending", "awaiting_review")),
                    Payment.created_at >= cutoff,
                )
                .order_by(Payment.id.desc()).all()
            )
            if len(candidates) == 1:
                pid = candidates[0].id
        finally:
            db.close()

    if pid:
        ref = None
        note = caption or None
        if caption:
            m_trx = re.search(r"[0-9a-fA-F]{64}", caption)
            m_bank = re.search(r"\b\d{6,24}\b", caption)
            ref = m_trx.group(0) if m_trx else (m_bank.group(0) if m_bank else None)
        res = submit_receipt(pid, uid, file_id=file_id, unique_id=unique_id, receipt_type=ftype, reference=ref, note=note)
        if res.ok:
            context.user_data.pop("awaiting_receipt", None)
            await msg.reply_text(
                f"{res.message}\n⏳ معمولاً در کمترین زمان بررسی می‌شود؛ نتیجه همینجا اعلام می‌گردد."
                + ("\n🔢 برای ثبت شماره پیگیری، آن را همینجا ارسال کنید." if not ref and _is_card_payment(pid) else "")
            )
            context.application.create_task(notify_admins_of_receipt(context.bot, pid))
        else:
            await msg.reply_text(res.message)
        return True

    tmode = context.user_data.get("ticket_mode")
    if tmode is not None:
        if get_edition() != Edition.VIP:
            await msg.reply_text("تیکتینگ فقط در نسخه VIP فعال است.")
            return True
        body = caption or "[پیوست تصویر/فایل]"
        if tmode.get("ticket_id"):
            ok, text, _ = add_ticket_message(tmode["ticket_id"], uid, body, file_id=file_id, file_type=ftype)
            if ok:
                context.application.create_task(notify_admins_new_ticket(context.bot, tmode["ticket_id"]))
            await msg.reply_text(text)
        else:
            tid = create_ticket(uid, "پیوست کاربر", body, file_id=file_id, file_type=ftype)
            context.user_data.pop("ticket_mode", None)
            await msg.reply_text(f"✅ تیکت #{tid} ثبت شد. پاسخ پشتیبانی همینجا ارسال می‌شود.")
            context.application.create_task(notify_admins_new_ticket(context.bot, tid))
        return True

    return False


def _is_card_payment(pid: int) -> bool:
    db = SessionLocal()
    try:
        p = db.get(Payment, pid)
        return bool(p and p.gateway in ("card_simple", "card_rotating"))
    finally:
        db.close()


async def user_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle user text state inputs. Returns True if consumed."""
    msg = update.message
    if not msg or not msg.text:
        return False
    uid = update.effective_user.id
    text = msg.text.strip()
    if text.startswith("/cancel"):
        clear_user_state(context)
        await msg.reply_text("عملیات جاری لغو شد.", reply_markup=main_menu_kb(is_admin(uid)))
        return True
    if is_banned_user(uid):
        return True

    # 1) PayPing manual refId
    pid = context.user_data.get("awaiting_payping_ref")
    if pid:
        if not re.fullmatch(r"\d{4,32}", text):
            await msg.reply_text("کد پیگیری پی‌پینگ باید عددی باشد. دوباره وارد کنید یا /cancel بفرستید.")
            return True
        db = SessionLocal()
        try:
            p = db.get(Payment, pid)
            if not p or p.user_id != uid:
                context.user_data.pop("awaiting_payping_ref", None)
                return True
            extra = dict(p.extra or {})
            extra["refid"] = text
            p.extra = extra
            db.commit()
        finally:
            db.close()
        context.user_data.pop("awaiting_payping_ref", None)
        await msg.reply_text("🔢 کد پیگیری ثبت شد؛ در حال استعلام از پی‌پینگ...")
        outcome = await verify_online_payment(pid, expected_user_id=uid, force=True)
        if outcome.settle and outcome.settle.changed:
            await notify_settled_payment(context.bot, pid, outcome.settle)
            await msg.reply_text("✅ پرداخت تأیید شد.")
        else:
            await msg.reply_text((outcome.verify.message if outcome.verify else (outcome.settle.message if outcome.settle else "تأیید نشد.")))
        return True

    # 2) Manual payment tracking ID / TXID (either in receipt state or matching last manual payment)
    rpid = context.user_data.get("awaiting_receipt")
    if rpid:
        db = SessionLocal()
        try:
            p = db.get(Payment, rpid)
            existing_file = p.receipt_file_id if p else None
            existing_unique = p.receipt_unique_id if p else None
            existing_type = p.receipt_type if p else None
        finally:
            db.close()
        res = submit_receipt(
            rpid, uid, file_id=existing_file, unique_id=existing_unique,
            receipt_type=existing_type or "text", reference=text, note=text if not existing_file else None,
        )
        if res.ok:
            context.user_data.pop("awaiting_receipt", None)
            await msg.reply_text(res.message)
            context.application.create_task(notify_admins_of_receipt(context.bot, rpid))
        else:
            await msg.reply_text(res.message)
        return True

    # 3) Discount code
    disc = context.user_data.get("awaiting_discount")
    if disc:
        context.user_data.pop("awaiting_discount", None)
        plan_id = disc["plan_id"]
        quote = quote_price(plan_id, uid, text)
        if quote.error:
            await msg.reply_text(f"⚠️ {quote.error}", reply_markup=back_kb(f"buy:detail:{plan_id}"))
            return True
        plan = get_plan(plan_id)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 پرداخت و خرید", callback_data=f"buy:pay:{plan_id}:{quote.code}")],
            [InlineKeyboardButton("🔙 جزئیات پلن", callback_data=f"buy:detail:{plan_id}:{quote.code}")],
        ])
        await msg.reply_text(
            f"✅ کد تخفیف <b>{esc(quote.code)}</b> ({quote.code_pct:g}٪) اعمال شد.\n"
            f"{plan_card(plan)}\n💵 مبلغ نهایی: <b>{format_toman(quote.final_price)}</b>",
            reply_markup=kb, parse_mode="HTML",
        )
        return True

    # 4) Custom wallet top-up amount
    if context.user_data.pop("awaiting_wallet_amount", False):
        val = to_int(text, -1)
        min_c = to_int(get_setting("wallet_min_charge", "10000"), 10000)
        max_c = to_int(get_setting("wallet_max_charge", "10000000"), 10000000)
        if val < min_c or val > max_c:
            await msg.reply_text(f"مبلغ باید بین {format_toman(min_c)} تا {format_toman(max_c)} باشد.", reply_markup=back_kb("wallet:charge"))
            return True
        methods = [m for m in methods_for_user() if m != "balance"]
        if not methods:
            await msg.reply_text("در حال حاضر درگاه پرداختی فعال نیست.", reply_markup=back_kb("wallet:main"))
            return True
        await msg.reply_text(
            f"💰 شارژ کیف پول <b>{format_toman(val)}</b>\nروش پرداخت را انتخاب کنید:",
            reply_markup=pay_methods_kb(methods, lambda m: f"wallet:gw:{val}:{m}", "wallet:charge"),
            parse_mode="HTML",
        )
        return True

    # 5) Support ticket message
    tmode = context.user_data.get("ticket_mode")
    if tmode is not None:
        if get_edition() != Edition.VIP:
            context.user_data.pop("ticket_mode", None)
            return False
        if tmode.get("ticket_id"):
            tid = tmode["ticket_id"]
            ok, text_res, _ = add_ticket_message(tid, uid, text[:2000])
            if ok:
                context.user_data.pop("ticket_mode", None)
                context.application.create_task(notify_admins_new_ticket(context.bot, tid))
            await msg.reply_text("✅ پیام شما برای پشتیبانی ارسال شد." if ok else text_res, reply_markup=back_kb(f"sup:view:{tid}"))
        else:
            tid = create_ticket(uid, text[:60], text[:2000])
            context.user_data.pop("ticket_mode", None)
            await msg.reply_text(f"✅ تیکت #{tid} ثبت شد. پاسخ پشتیبانی همینجا ارسال می‌شود.", reply_markup=back_kb("sup:main"))
            context.application.create_task(notify_admins_new_ticket(context.bot, tid))
        return True

    # 6) Bare tracking number / TXID without tapping button: match single open manual payment
    if re.fullmatch(r"(\d{6,24}|[0-9a-fA-F]{64})", text):
        db = SessionLocal()
        try:
            cutoff = _now() - timedelta(hours=24)
            candidates = (
                db.query(Payment)
                .filter(
                    Payment.user_id == uid, Payment.gateway.in_(tuple(MANUAL_GATEWAYS)),
                    Payment.status == "pending", Payment.created_at >= cutoff,
                )
                .order_by(Payment.id.desc()).all()
            )
            if len(candidates) == 1:
                cand = candidates[0]
                res = submit_receipt(
                    cand.id, uid, file_id=cand.receipt_file_id, unique_id=cand.receipt_unique_id,
                    receipt_type=cand.receipt_type or "text", reference=text,
                )
                await msg.reply_text(res.message)
                if res.ok:
                    context.application.create_task(notify_admins_of_receipt(context.bot, cand.id))
                return True
        finally:
            db.close()

    await msg.reply_text(welcome_text(), reply_markup=main_menu_kb(is_admin(uid)), parse_mode="HTML")
    return True
