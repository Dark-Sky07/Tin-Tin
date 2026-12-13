"""Full admin console: receipts, orders, panels, plans, gateways, discounts, users, broadcast, tickets."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import ContextTypes

from app.config import settings
from app.database import (
    Card, DiscountCode, Order, Panel, Payment, Plan, PlanPanel, SessionLocal,
    Ticket, Transaction, User, UserConfig, get_setting, set_setting,
)
from app.licensing import Edition, activate_license, deactivate_license, get_edition, get_license_info
from app.payments.manager import gateway_config_issues, is_gateway_enabled, list_available_gateways
from app.services.orders import compensate_order, deliver_order_if_needed, provision_order, retry_order
from app.services.receipts import MANUAL_GATEWAYS, build_admin_review_summary, reject_payment
from app.services.sales import confirm_payment
from app.services.tickets import add_ticket_message, get_ticket, list_open_tickets, set_ticket_status
from app.utils.helpers import is_admin, to_int
from app.utils.keyboards import GATEWAY_LABELS, admin_kb, back_kb
from app.utils.security import redact
from app.utils.texts import esc, format_toman

log = logging.getLogger(__name__)

GATEWAY_SECRET_FIELD = {
    "zarinpal": "zarinpal_merchant",
    "payir": "payir_api",
    "nextpay": "nextpay_api",
    "idpay": "idpay_api",
    "zibal": "zibal_api",
    "payping": "payping_api",
    "nowpayments": "nowpayments_api",
    "plisio": "plisio_api",
    "crypto_manual": "usdt_address",
}

SETTINGS_ITEMS = [
    ("support_username", "آیدی پشتیبانی (بدون @)", False),
    ("welcome_text", "متن خوش‌آمدگویی", False),
    ("usdt_rate", "نرخ دلار/تتر به تومان", False),
    ("wallet_min_charge", "حداقل شارژ کیف پول (تومان)", False),
    ("wallet_max_charge", "حداکثر شارژ کیف پول (تومان)", False),
    ("referral_percent", "درصد پاداش زیرمجموعه‌گیری", False),
    ("referral_min_amount", "حداقل خرید برای پاداش معرف (تومان)", False),
    ("terms_of_service", "متن قوانین استفاده", False),
    ("privacy_policy", "متن حریم خصوصی", False),
    ("refund_policy", "متن سیاست بازپرداخت", False),
    ("nowpayments_ipn_secret", "کلید IPN سرویس NowPayments", True),
]

ADMIN_STATE_KEYS = (
    "awaiting_license", "wizard", "rejecting_payment", "setting_edit",
    "ticket_reply", "user_balance_adjust", "broadcast_draft",
)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def clear_admin_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    for k in ADMIN_STATE_KEYS:
        context.user_data.pop(k, None)


async def _safe_delete_message(message) -> bool:
    try:
        await message.delete()
        return True
    except Exception:
        return False


async def _edit(q, text: str, reply_markup=None, parse_mode: str | None = "HTML"):
    try:
        if q.message and (q.message.photo or q.message.document):
            await q.message.delete()
            await q.message.chat.send_message(text[:4000], reply_markup=reply_markup, parse_mode=parse_mode)
        else:
            await q.edit_message_text(text[:4000], reply_markup=reply_markup, parse_mode=parse_mode)
    except BadRequest as exc:
        if "Message is not modified" in str(exc):
            return
        raise


def _admin_badges(db) -> tuple[int, int, int]:
    receipts = db.query(Payment).filter(Payment.status == "awaiting_review").count()
    tickets = db.query(Ticket).filter(Ticket.status != "closed").count()
    bad_orders = db.query(Order).filter(Order.status.in_(("failed", "provisioned_unsynced"))).count()
    return receipts, tickets, bad_orders


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await _admin_callback_inner(update, context)
    except (ValueError, IndexError) as exc:
        # Admin console callbacks embed ids; a malformed one is a no-op, not a crash.
        log.warning("admin_callback: malformed callback_data (%s)", type(exc).__name__)
        try:
            await update.callback_query.answer("این گزینه معتبر نیست.", show_alert=True)
        except Exception:
            pass


async def _admin_callback_inner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        await q.answer("دسترسی ندارید", show_alert=True)
        return
    await q.answer()
    data = q.data or ""
    admin_id = q.from_user.id
    if data in ("adm:main", "adm:stats", "adm:plans", "adm:panels", "adm:gateways", "adm:discounts",
                "adm:tickets", "adm:license", "adm:settings", "adm:orders", "adm:payments", "adm:cards", "adm:health") or data.startswith("adm:users"):
        clear_admin_state(context)

    try:
        if data == "adm:main":
            db = SessionLocal()
            try:
                r, t, o = _admin_badges(db)
            finally:
                db.close()
            await _edit(q, "⚙️ <b>پنل مدیریت TinTin</b>\nیک بخش را انتخاب کنید:", reply_markup=admin_kb(get_edition().value, r, t, o))
        elif data == "adm:stats":
            await _show_stats(q)
        elif data in ("adm:payments", "adm:payments:all"):
            await _show_payments(q, include_pending=data.endswith(":all"))
        elif data.startswith("adm:payview:") or data.startswith("adm:payment:"):
            pid = int(data.split(":")[-1])
            await _show_payment_detail(q, pid)
        elif data.startswith("adm:approve:"):
            pid = int(data.split(":")[-1])
            settle = confirm_payment(pid, reviewed_by=admin_id)
            if settle.changed:
                from app.handlers.user import notify_settled_payment
                context.application.create_task(notify_settled_payment(context.bot, pid, settle))
                await _edit(q, f"✅ پرداخت #{pid} تأیید شد؛ تسویه و تحویل در حال انجام است.", reply_markup=back_kb("adm:payments"))
            else:
                await _edit(q, f"⚠️ تأیید انجام نشد: {esc(settle.message)}", reply_markup=back_kb("adm:payments"))
        elif data.startswith("adm:rejnow:"):
            pid = int(data.split(":")[-1])
            await _do_reject(q, context, admin_id, pid, "رسید یا اطلاعات تراکنش پس از بررسی تأیید نشد.")
        elif data.startswith("adm:reject:"):
            pid = int(data.split(":")[-1])
            context.user_data["rejecting_payment"] = pid
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ رد با دلیل پیش‌فرض", callback_data=f"adm:rejnow:{pid}")],
                [InlineKeyboardButton("🔙 بازگشت", callback_data=f"adm:payview:{pid}")],
            ])
            await _edit(
                q,
                f"❌ رد پرداخت <b>#{pid}</b>\n\nدلیل رد را تایپ و ارسال کنید تا برای کاربر فرستاده و در ممیزی ثبت شود، یا رد با دلیل پیش‌فرض را بزنید.\n(/cancel برای انصراف)",
                reply_markup=kb,
            )
        elif data == "adm:orders":
            await _show_orders(q)
        elif data.startswith("adm:ordview:"):
            await _show_order_detail(q, int(data.split(":")[-1]))
        elif data.startswith("adm:ordretry:"):
            oid = int(data.split(":")[-1])
            if not retry_order(oid):
                await q.answer("فقط سفارش‌های failed (عودت‌نشده) قابل تلاش مجدد هستند.", show_alert=True)
            else:
                res = await provision_order(oid, allow_compensation=False)
                if res.ok:
                    await deliver_order_if_needed(context.bot, oid)
                await q.answer(res.message[:180], show_alert=True)
            await _show_order_detail(q, oid)
        elif data.startswith("adm:ordrefund:"):
            oid = int(data.split(":")[-1])
            ok = compensate_order(oid, "عودت دستی توسط مدیر")
            await q.answer("وجه به کیف پول کاربر بازگردانده شد." if ok else "عودت انجام نشد (قبلاً انجام شده یا وضعیت مجاز نیست).", show_alert=True)
            await _show_order_detail(q, oid)
        elif data == "adm:panels":
            await _show_panels(q)
        elif data.startswith("adm:panelview:"):
            await _show_panel(q, int(data.split(":")[-1]))
        elif data.startswith("adm:paneltoggle:"):
            pid = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                p = db.get(Panel, pid)
                if p:
                    p.is_active = not p.is_active
                    db.commit()
            finally:
                db.close()
            await _show_panel(q, pid)
        elif data.startswith("adm:paneltest:"):
            pid = int(data.split(":")[-1])
            from app.panels.manager import get_adapter
            db = SessionLocal()
            try:
                p = db.get(Panel, pid)
                if p:
                    db.expunge(p)
            finally:
                db.close()
            if not p:
                await q.answer("پنل یافت نشد", show_alert=True)
                return
            adapter = get_adapter(p)
            try:
                res = await adapter.test_connection()
            finally:
                await adapter.close()
            db = SessionLocal()
            try:
                row = db.get(Panel, pid)
                if row:
                    row.status = "online" if res.success else "offline"
                    row.last_check = _now()
                    db.commit()
            finally:
                db.close()
            await q.answer(res.message[:190], show_alert=True)
            await _show_panel(q, pid)
        elif data.startswith("adm:paneldel:"):
            pid = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                used = db.query(UserConfig).filter(UserConfig.panel_id == pid).count()
                if used:
                    await q.answer("این پنل سرویس فعال/ثبت‌شده دارد و قابل حذف نیست؛ آن را غیرفعال کنید.", show_alert=True)
                else:
                    db.query(PlanPanel).filter(PlanPanel.panel_id == pid).delete()
                    p = db.get(Panel, pid)
                    if p:
                        db.delete(p)
                    db.commit()
                    await _show_panels(q)
                    return
            finally:
                db.close()
            await _show_panel(q, pid)
        elif data.startswith("adm:paneladd:"):
            _, _, field, pid_s = data.split(":")
            labels = {"prio": "اولویت عددی (کمتر = مهم‌تر)", "max": "حداکثر تعداد کاربر (0 = نامحدود)", "sub": "آدرس عمومی سابسکریپشن (مثلاً https://sub.example.com یا - برای پیش‌فرض)"}
            if field not in labels:
                return
            context.user_data["wizard"] = {"kind": "panel_field", "panel_id": int(pid_s), "field": field}
            await _edit(q, f"✏️ {labels[field]} را ارسال کنید:", reply_markup=back_kb(f"adm:panelview:{pid_s}"))
        elif data == "adm:paneladd":
            if update.effective_chat.type != "private":
                await q.answer("ثبت پنل فقط در پیوی ربات مجاز است.", show_alert=True)
                return
            context.user_data["wizard"] = {"kind": "panel", "step": 0, "data": {}}
            await _edit(q, "🖥 <b>ثبت پنل جدید (۱/۶)</b>\nنام نمایشی پنل را ارسال کنید:\n(/cancel لغو)", reply_markup=back_kb("adm:panels"))
        elif data.startswith("adm:ptype:"):
            w = context.user_data.get("wizard")
            if w and w.get("kind") == "panel":
                w["data"]["panel_type"] = data.split(":")[-1]
                w["step"] = 2
                await _edit(q, "🖥 <b>ثبت پنل (۳/۶)</b>\nآدرس کامل پنل (همراه https:// و مسیر پایه در صورت وجود) را ارسال کنید:\nمثال: <code>https://example.com:2053/dashboard</code>", reply_markup=back_kb("adm:panels"))
        elif data.startswith("adm:pmap:"):
            await _show_panel_mapping(q, int(data.split(":")[-1]))
        elif data.startswith("adm:pmaptoggle:"):
            _, _, panel_id_s, plan_id_s = data.split(":")
            panel_id, plan_id = int(panel_id_s), int(plan_id_s)
            db = SessionLocal()
            try:
                row = db.query(PlanPanel).filter(PlanPanel.plan_id == plan_id, PlanPanel.panel_id == panel_id).first()
                if row:
                    db.delete(row)
                else:
                    db.add(PlanPanel(plan_id=plan_id, panel_id=panel_id, inbound_ids=None, priority=1))
                db.commit()
            finally:
                db.close()
            await _show_panel_mapping(q, panel_id)
        elif data == "adm:plans":
            await _show_plans(q)
        elif data.startswith("adm:planview:"):
            await _show_plan(q, int(data.split(":")[-1]))
        elif data.startswith("adm:plantoggle:"):
            plan_id = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                p = db.get(Plan, plan_id)
                if p:
                    p.is_active = not p.is_active
                    db.commit()
            finally:
                db.close()
            await _show_plan(q, plan_id)
        elif data.startswith("adm:plandel:"):
            plan_id = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                used = db.query(UserConfig).filter(UserConfig.plan_id == plan_id).count()
                if used:
                    await q.answer("این پلن در سرویس‌های کاربران استفاده شده است؛ غیرفعالش کنید.", show_alert=True)
                else:
                    p = db.get(Plan, plan_id)
                    if p:
                        db.delete(p)
                        db.commit()
                    await _show_plans(q)
                    return
            finally:
                db.close()
            await _show_plan(q, plan_id)
        elif data == "adm:planadd":
            if get_edition() != Edition.VIP:
                db = SessionLocal()
                try:
                    cnt = db.query(Plan).count()
                finally:
                    db.close()
                if cnt >= 5:
                    await q.answer("نسخه رایگان حداکثر ۵ پلن دارد.", show_alert=True)
                    return
            context.user_data["wizard"] = {"kind": "plan", "step": 0, "data": {}}
            await _edit(q, "📦 <b>افزودن پلن</b>\nبه ترتیب با <code>|</code> جدا کنید و ارسال کنید:\n<code>نام|قیمت_تومان|روز|حجم_GB|پروتکل|تخفیف_درصد</code>\nمثال: <code>برنز ماهانه|100000|30|50|vless|0</code>\n(۰ حجم یا روز = نامحدود)", reply_markup=back_kb("adm:plans"))
        elif data.startswith("adm:planfield:"):
            _, _, plan_id_s, field = data.split(":")
            context.user_data["wizard"] = {"kind": "plan_edit", "plan_id": int(plan_id_s), "field": field}
            await _edit(q, f"مقدار جدید <b>{esc(field)}</b> را ارسال کنید:", reply_markup=back_kb(f"adm:planview:{plan_id_s}"))
        elif data == "adm:gateways":
            await _show_gateways(q)
        elif data.startswith("adm:gwview:"):
            await _show_gateway(q, data.split(":")[-1])
        elif data.startswith("adm:gwtoggle:"):
            name = data.split(":")[-1]
            cur = is_gateway_enabled(name)
            set_setting(f"gw_enabled_{name}", "0" if cur else "1")
            await _show_gateway(q, name)
        elif data.startswith("adm:gwset:"):
            _, _, name, field = data.split(":")
            if update.effective_chat.type != "private":
                await q.answer("تنظیم کلید/آدرس فقط در پیوی مجاز است.", show_alert=True)
                return
            context.user_data["wizard"] = {"kind": "gw_setting", "key": field, "back": f"adm:gwview:{name}"}
            sensitive = field in GATEWAY_SECRET_FIELD.values() and field != "usdt_address"
            note = "\n🔐 پیام شما پس از ثبت بلافاصله حذف و مقدار رمزنگاری‌شده ذخیره می‌شود." if sensitive else ""
            await _edit(q, f"مقدار <code>{esc(field)}</code> را ارسال کنید:{note}", reply_markup=back_kb(f"adm:gwview:{name}"))
        elif data == "adm:cards":
            await _show_cards(q)
        elif data == "adm:cardadd":
            context.user_data["wizard"] = {"kind": "card_add"}
            await _edit(q, "💳 کارت جدید را به صورت زیر ارسال کنید:\n<code>شماره_کارت_۱۶رقمی|نام_دارنده|نام_بانک</code>", reply_markup=back_kb("adm:cards"))
        elif data.startswith("adm:cardtoggle:"):
            cid = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                c = db.get(Card, cid)
                if c:
                    c.is_active = not c.is_active
                    db.commit()
            finally:
                db.close()
            await _show_cards(q)
        elif data.startswith("adm:carddel:"):
            cid = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                c = db.get(Card, cid)
                if c:
                    db.delete(c)
                    db.commit()
            finally:
                db.close()
            await _show_cards(q)
        elif data == "adm:discounts":
            await _show_discounts(q)
        elif data == "adm:discadd":
            if get_edition() != Edition.VIP:
                from app.licensing import require_vip
                await _edit(q, require_vip("کدهای تخفیف"), reply_markup=back_kb("adm:main"))
                return
            context.user_data["wizard"] = {"kind": "discount_add"}
            await _edit(q, "🎟 کد تخفیف جدید:\n<code>CODE|درصد|حداکثر_استفاده(0=نامحدود)|اعتبار_روز(0=نامحدود)</code>\nمثال: <code>YALDA20|20|100|7</code>", reply_markup=back_kb("adm:discounts"))
        elif data.startswith("adm:disctoggle:"):
            did = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                d = db.get(DiscountCode, did)
                if d:
                    d.is_active = not d.is_active
                    db.commit()
            finally:
                db.close()
            await _show_discounts(q)
        elif data.startswith("adm:discdel:"):
            did = int(data.split(":")[-1])
            db = SessionLocal()
            try:
                d = db.get(DiscountCode, did)
                if d:
                    db.delete(d)
                    db.commit()
            finally:
                db.close()
            await _show_discounts(q)
        elif data.startswith("adm:users"):
            parts = data.split(":")
            page = int(parts[2]) if len(parts) > 2 else 0
            query_str = parts[3] if len(parts) > 3 else ""
            await _show_users(q, page, query_str)
        elif data == "adm:usersearch":
            context.user_data["wizard"] = {"kind": "user_search"}
            await _edit(q, "🔍 شناسه عددی تلگرام، یوزرنیم یا نام کاربر را ارسال کنید:", reply_markup=back_kb("adm:users:0"))
        elif data.startswith("adm:uview:"):
            await _show_user(q, int(data.split(":")[-1]))
        elif data.startswith("adm:uban:"):
            uid = int(data.split(":")[-1])
            if uid in settings.admin_ids:
                await q.answer("نمی‌توان مدیر اصلی را مسدود کرد.", show_alert=True)
            else:
                db = SessionLocal()
                try:
                    u = db.query(User).filter(User.telegram_id == uid).first()
                    if u:
                        u.is_banned = not u.is_banned
                        db.commit()
                finally:
                    db.close()
            await _show_user(q, uid)
        elif data.startswith("adm:ubal:"):
            uid = int(data.split(":")[-1])
            context.user_data["user_balance_adjust"] = uid
            await _edit(q, f"💰 تغییر موجودی کاربر <code>{uid}</code>\nمبلغ را با علامت وارد کنید (مثلاً <code>+50000</code> یا <code>-20000</code>):", reply_markup=back_kb(f"adm:uview:{uid}"))
        elif data == "adm:broadcast":
            if get_edition() != Edition.VIP:
                from app.licensing import require_vip
                await _edit(q, require_vip("ارسال همگانی"), reply_markup=back_kb("adm:main"))
                return
            context.user_data["broadcast_draft"] = {"step": "input"}
            await _edit(q, "📣 <b>ارسال همگانی</b>\nمتن یا عکس (با کپشن) پیام همگانی را ارسال کنید. پیش‌نمایش و تعداد گیرندگان نمایش داده می‌شود.\n(/cancel لغو)", reply_markup=back_kb("adm:main"))
        elif data == "adm:bc:cancel":
            context.user_data.pop("broadcast_draft", None)
            await _edit(q, "ارسال همگانی لغو شد.", reply_markup=back_kb("adm:main"))
        elif data == "adm:bc:send":
            draft = context.user_data.pop("broadcast_draft", None)
            if not draft or draft.get("step") != "confirm":
                await q.answer("پیش‌نمایش یافت نشد.", show_alert=True)
                return
            await _edit(q, "📣 ارسال همگانی در پس‌زمینه آغاز شد؛ گزارش نهایی همینجا ارسال می‌شود.", reply_markup=back_kb("adm:main"))
            context.application.create_task(_run_broadcast(context.bot, admin_id, draft))
        elif data == "adm:tickets":
            await _show_tickets(q)
        elif data.startswith("adm:tview:"):
            await _show_ticket(q, int(data.split(":")[-1]))
        elif data.startswith("adm:treply:"):
            tid = int(data.split(":")[-1])
            context.user_data["ticket_reply"] = tid
            await _edit(q, f"✏️ پاسخ خود به تیکت #{tid} را ارسال کنید:", reply_markup=back_kb(f"adm:tview:{tid}"))
        elif data.startswith("adm:tclose:"):
            tid = int(data.split(":")[-1])
            ok, uid = set_ticket_status(tid, "closed", admin_id, is_admin=True)
            if ok and uid:
                try:
                    await context.bot.send_message(uid, f"✅ تیکت #{tid} توسط پشتیبانی بسته شد.")
                except Exception as exc:      # user blocked the bot / chat gone
                    log.info("ticket-close DM to %s failed: %s", uid, exc)
            await _show_tickets(q)
        elif data == "adm:license":
            await _show_license(q, update.effective_chat.type == "private")
        elif data == "adm:license:enter":
            if update.effective_chat.type != "private":
                await q.answer("فعال‌سازی لایسنس فقط در پیوی ربات انجام می‌شود.", show_alert=True)
                return
            context.user_data["awaiting_license"] = True
            await _edit(
                q,
                "کلید لایسنس را ارسال کنید.\n🔐 پیام حاوی کلید بلافاصله پس از پردازش حذف می‌شود.\nبرای انصراف /cancel را بفرستید.",
                reply_markup=back_kb("adm:license"),
            )
        elif data == "adm:license:off":
            deactivate_license()
            await _edit(q, "لایسنس غیرفعال شد؛ ربات به نسخهٔ FREE بازگشت.", reply_markup=back_kb("adm:main"))
        elif data in ("adm:health", "adm:health:refresh"):
            from app.services.health import build_report
            report = await asyncio.to_thread(build_report)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 اجرای مجدد بررسی", callback_data="adm:health:refresh")],
                [InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")],
            ])
            await _edit(q, report.render()[:4000], reply_markup=kb)
        elif data == "adm:settings":
            await _show_settings(q)
        elif data.startswith("adm:settoggle:"):
            key = data.split(":")[-1]
            allowed = {"referral_enabled", "referral_first_only", "card_to_card_enabled", "crypto_enabled"}
            if key in allowed:
                cur = get_setting(key, "1") == "1"
                set_setting(key, "0" if cur else "1")
            elif key == "compensation_mode":
                cur = get_setting(key, "wallet")
                set_setting(key, "manual" if cur == "wallet" else "wallet")
            await _show_settings(q)
        elif data == "adm:webtoggle":
            cur = get_setting("web_panel_enabled", "0") == "1"
            set_setting("web_panel_enabled", "0" if cur else "1")
            state = "روشن" if not cur else "خاموش"
            await q.answer(f"پنل وب {state} شد", show_alert=True)
            await _show_settings(q)
        elif data == "adm:webcred":
            from app.web import auth as web_auth

            _, existing = web_auth.load_credentials()
            if existing:
                context.user_data["awaiting_web_cred"] = "reset"
                prompt = ("🔑 <b>تعیین رمز جدید پنل وب</b>\n\n"
                          "نام کاربری و رمز جدید را در یک پیام با این قالب بفرستید:\n"
                          "<code>username رمزفویا</code>\n\n"
                          "حداقل ۱۰ کاراکتر برای رمز. پیام پس از پردازش حذف می‌شود.")
            else:
                context.user_data["awaiting_web_cred"] = "init"
                prompt = ("🔑 <b>ساخت حساب پنل وب</b>\n\n"
                          "یک نام کاربری و رمز قوی بفرستید (با فاصله جدا شوند):\n"
                          "<code>admin YourStrongPass123</code>\n\n"
                          "پیام پس از پردازش حذف می‌شود.")
            await q.message.reply_text(prompt, parse_mode="HTML")
        elif data.startswith("adm:setedit:"):
            key = data.split(":")[-1]
            if key not in {k for k, _, _ in SETTINGS_ITEMS}:
                return
            if update.effective_chat.type != "private":
                await q.answer("ویرایش تنظیمات فقط در پیوی مجاز است.", show_alert=True)
                return
            context.user_data["setting_edit"] = key
            sensitive = next(s for k, _, s in SETTINGS_ITEMS if k == key)
            note = "\n🔐 مقدار محرمانه است؛ پیام شما حذف و مقدار رمزنگاری‌شده ذخیره می‌شود." if sensitive else ""
            await _edit(q, f"مقدار جدید <code>{esc(key)}</code> را ارسال کنید:{note}", reply_markup=back_kb("adm:settings"))
        elif data == "adm:backup":
            await _send_backup(q, update.effective_chat.type == "private")
        else:
            await _edit(q, "دستور مدیریتی ناشناخته است.", reply_markup=back_kb("adm:main"))
    except Exception:
        log.exception("Admin callback failed: %s", data)
        await context.bot.send_message(admin_id, "❌ خطا در اجرای عملیات مدیریتی. جزئیات در لاگ ثبت شد.", reply_markup=back_kb("adm:main"))


# ═══════════════════════════════════════════════════════════
# Admin screens
# ═══════════════════════════════════════════════════════════

async def _show_stats(q):
    db = SessionLocal()
    try:
        now = _now()
        paid = db.query(Payment).filter(Payment.status == "paid").all()
        rev_total = sum(p.amount for p in paid if p.gateway != "admin_grant")
        rev_today = sum(p.amount for p in paid if p.gateway != "admin_grant" and p.paid_at and p.paid_at >= now - timedelta(days=1))
        rev_7d = sum(p.amount for p in paid if p.gateway != "admin_grant" and p.paid_at and p.paid_at >= now - timedelta(days=7))
        rev_30d = sum(p.amount for p in paid if p.gateway != "admin_grant" and p.paid_at and p.paid_at >= now - timedelta(days=30))
        users_total = db.query(User).count()
        users_new_7d = db.query(User).filter(User.created_at >= now - timedelta(days=7)).count()
        cfgs_active = db.query(UserConfig).filter(UserConfig.status.in_(("active", "on_hold"))).count()
        cfgs_total = db.query(UserConfig).count()
        panels_online = db.query(Panel).filter(Panel.is_active.is_(True)).count()
        receipts, tickets, bad_orders = _admin_badges(db)
        by_gw: dict[str, float] = {}
        for p in paid:
            if p.gateway != "admin_grant":
                by_gw[p.gateway] = by_gw.get(p.gateway, 0) + p.amount
        gw_lines = "\n".join(f"  • {esc(g)}: {format_toman(v)}" for g, v in sorted(by_gw.items(), key=lambda x: -x[1]))
        text = (
            "📊 <b>گزارش عملکرد</b>\n\n"
            f"💰 درآمد ۲۴ ساعت: <b>{format_toman(rev_today)}</b>\n"
            f"💰 درآمد ۷ روز: <b>{format_toman(rev_7d)}</b>\n"
            f"💰 درآمد ۳۰ روز: <b>{format_toman(rev_30d)}</b>\n"
            f"💰 درآمد کل: <b>{format_toman(rev_total)}</b> ({len(paid)} پرداخت)\n\n"
            f"👥 کاربران: <b>{users_total}</b> (+{users_new_7d} در ۷ روز)\n"
            f"📦 سرویس‌ها: {cfgs_active} فعال از {cfgs_total}\n"
            f"🖥 پنل‌های فعال: {panels_online}\n"
            f"🧾 رسید در انتظار بررسی: {receipts}\n"
            f"⚠️ سفارش نیازمند بررسی: {bad_orders}\n"
            f"🎟 تیکت باز: {tickets}\n\n"
            f"🏦 تفکیک درگاه‌ها:\n{gw_lines or '  —'}"
        )
    finally:
        db.close()
    await _edit(q, text, reply_markup=back_kb("adm:main"))


async def _show_payments(q, include_pending: bool = False):
    db = SessionLocal()
    try:
        statuses = ("awaiting_review", "pending") if include_pending else ("awaiting_review",)
        rows = (
            db.query(Payment)
            .filter(Payment.status.in_(statuses))
            .order_by(Payment.submitted_at.desc().nullslast(), Payment.created_at.desc())
            .limit(25).all()
        )
    finally:
        db.close()
    kb = []
    for p in rows:
        em = "🧾" if p.status == "awaiting_review" else "⏳"
        kb.append([InlineKeyboardButton(f"{em} #{p.id} | {p.gateway} | {p.amount:,.0f} ت", callback_data=f"adm:payview:{p.id}")])
    kb.append([InlineKeyboardButton(
        "نمایش همه pending" if not include_pending else "فقط رسیدهای ارسال‌شده",
        callback_data="adm:payments" if include_pending else "adm:payments:all",
    )])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    msg = "🧾 <b>پرداخت‌های در انتظار بررسی</b>\nموردی را انتخاب کنید:" if rows else "هیچ پرداختی در صف بررسی نیست."
    await _edit(q, msg, reply_markup=InlineKeyboardMarkup(kb))


async def _show_payment_detail(q, pid: int):
    info = build_admin_review_summary(pid)
    if not info:
        await _edit(q, "پرداخت یافت نشد.", reply_markup=back_kb("adm:payments"))
        return
    warn = ("\n🚨 " + "\n🚨 ".join(esc(w) for w in info["warnings"])) if info["warnings"] else ""
    text = (
        f"🧾 <b>پرداخت #{info['id']}</b>\n"
        f"وضعیت: <code>{esc(info['status'])}</code>\n"
        f"👤 کاربر: <code>{info['user_id']}</code> (@{esc(info['username'] or '-')})\n"
        f"📦 موضوع: {esc(info['plan_name'])}\n"
        f"💰 مبلغ: <b>{format_toman(info['amount'])}</b>\n"
        f"🏦 درگاه: {esc(info['gateway'])}\n"
        f"🔖 پیگیری: <code>{esc(info['ref'] or '-')}</code>\n"
        f"📝 یادداشت: {esc(info['note'] or '-')}{warn}"
    )
    rows = []
    if info["status"] in ("pending", "awaiting_review") and info["gateway"] in MANUAL_GATEWAYS:
        rows.append([
            InlineKeyboardButton("✅ تأیید و تحویل", callback_data=f"adm:approve:{pid}"),
            InlineKeyboardButton("❌ رد پرداخت", callback_data=f"adm:reject:{pid}"),
        ])
    rows.append([InlineKeyboardButton("👤 پروفایل کاربر", callback_data=f"adm:uview:{info['user_id']}")])
    rows.append([InlineKeyboardButton("🔙 لیست پرداخت‌ها", callback_data="adm:payments")])
    kb = InlineKeyboardMarkup(rows)
    if info["file_id"]:
        try:
            if info["file_type"] == "photo":
                await q.message.delete()
                await q.message.chat.send_photo(info["file_id"], caption=text[:1024], parse_mode="HTML", reply_markup=kb)
            else:
                await q.message.delete()
                await q.message.chat.send_document(info["file_id"], caption=text[:1024], parse_mode="HTML", reply_markup=kb)
            return
        except Exception as exc:      # file_id expired or unreadable: fall back to text
            log.warning("sending receipt as document failed, using text: %s", exc)
    await _edit(q, text, reply_markup=kb)


async def _do_reject(q, context, admin_id: int, pid: int, reason: str):
    context.user_data.pop("rejecting_payment", None)
    ok, msg, uid = reject_payment(pid, admin_id, reason)
    if ok and uid:
        try:
            await context.bot.send_message(
                uid,
                f"❌ <b>پرداخت #{pid} تأیید نشد</b>\n\nدلیل: {esc(reason)}\n\n"
                "اگر وجهی واریز کرده‌اید، از بخش پشتیبانی پیام دهید تا بررسی و عودت شود.",
                parse_mode="HTML",
            )
        except Exception as exc:      # notification is best effort, the verdict still shows
            log.info("payment %s verdict DM to user failed: %s", pid, exc)
    out = f"{'✅' if ok else '⚠️'} {esc(msg)}"
    if q is not None and q.message:
        await q.message.reply_text(out, parse_mode="HTML", reply_markup=back_kb("adm:payments"))
    else:
        await context.bot.send_message(admin_id, out, parse_mode="HTML", reply_markup=back_kb("adm:payments"))


async def _show_orders(q):
    db = SessionLocal()
    try:
        rows = (
            db.query(Order)
            .filter(Order.status.in_(("failed", "provisioned_unsynced", "refunded")))
            .order_by(Order.updated_at.desc()).limit(20).all()
        )
    finally:
        db.close()
    em = {"failed": "🔴", "provisioned_unsynced": "🟡", "refunded": "↩️"}
    kb = [[InlineKeyboardButton(f"{em.get(o.status, '')} #{o.id} | user {o.user_id} | {o.status}", callback_data=f"adm:ordview:{o.id}")] for o in rows]
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, "📦 <b>سفارش‌های نیازمند بررسی / بازیابی</b>" if rows else "هیچ سفارش خطاداری وجود ندارد ✅", reply_markup=InlineKeyboardMarkup(kb))


async def _show_order_detail(q, oid: int):
    db = SessionLocal()
    try:
        o = db.get(Order, oid)
        if not o:
            await _edit(q, "سفارش یافت نشد.", reply_markup=back_kb("adm:orders"))
            return
        p = db.get(Payment, o.payment_id)
        text = (
            f"📦 <b>سفارش #{o.id}</b>\n"
            f"پرداخت: #{o.payment_id} ({p.status if p else '-'} / {p.gateway if p else '-'} / {format_toman(p.amount) if p else ''})\n"
            f"👤 کاربر: <code>{o.user_id}</code>\n"
            f"وضعیت: <code>{esc(o.status)}</code>\n"
            f"نام پنل: <code>{esc(o.panel_username or '-')}</code>\n"
            f"پنل: {o.panel_id or '-'} | کانفیگ: {o.config_id or '-'} | تلاش: {o.attempts}\n"
            f"تحویل پیام: {'بله' if o.delivered else 'خیر'}\n"
            f"خطا: {esc(o.last_error or '-')}\n"
            f"کلید یکتا: <code>{esc(o.idempotency_key)}</code>"
        )
        status = o.status
        uid = o.user_id
    finally:
        db.close()
    rows = []
    if status == "failed":
        rows.append([
            InlineKeyboardButton("🔄 تلاش مجدد ساخت", callback_data=f"adm:ordretry:{oid}"),
            InlineKeyboardButton("↩️ عودت به کیف پول", callback_data=f"adm:ordrefund:{oid}"),
        ])
    rows.append([InlineKeyboardButton("👤 کاربر", callback_data=f"adm:uview:{uid}")])
    rows.append([InlineKeyboardButton("🔙 سفارش‌ها", callback_data="adm:orders")])
    await _edit(q, text, reply_markup=InlineKeyboardMarkup(rows))


async def _show_panels(q):
    db = SessionLocal()
    try:
        panels = db.query(Panel).order_by(Panel.priority, Panel.id).all()
    finally:
        db.close()
    kb = []
    for p in panels:
        em = "🟢" if p.is_active else "⚫️"
        kb.append([InlineKeyboardButton(f"{em} #{p.id} {p.name} ({p.panel_type}) — {p.status}", callback_data=f"adm:panelview:{p.id}")])
    kb.append([InlineKeyboardButton("➕ افزودن پنل", callback_data="adm:paneladd")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    note = "" if get_edition() == Edition.VIP else "\n\n<i>نسخه FREE فقط از اولین پنل فعال استفاده می‌کند.</i>"
    await _edit(q, f"🖥 <b>مدیریت پنل‌ها</b>{note}", reply_markup=InlineKeyboardMarkup(kb))


async def _show_panel(q, pid: int):
    db = SessionLocal()
    try:
        p = db.get(Panel, pid)
        if not p:
            await _edit(q, "پنل یافت نشد.", reply_markup=back_kb("adm:panels"))
            return
        cfgs = db.query(UserConfig).filter(UserConfig.panel_id == pid).count()
        mapped = db.query(PlanPanel).filter(PlanPanel.panel_id == pid).count()
        text = (
            f"🖥 <b>پنل #{p.id}: {esc(p.name)}</b>\n"
            f"نوع: <code>{esc(p.panel_type)}</code>\n"
            f"آدرس: <code>{esc(p.base_url)}</code>\n"
            f"سابسکریپشن: <code>{esc(p.subscription_base_url or 'پیش‌فرض پنل')}</code>\n"
            f"وضعیت: {'فعال ✅' if p.is_active else 'غیرفعال ❌'} | آخرین تست: {esc(p.status)}\n"
            f"اولویت: {p.priority} | سقف کاربر: {p.max_users or 'نامحدود'} | سرویس ثبت‌شده: {cfgs}\n"
            f"پلن‌های نگاشت‌شده: {mapped}"
        )
        active = p.is_active
    finally:
        db.close()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔌 تست اتصال", callback_data=f"adm:paneltest:{pid}"),
         InlineKeyboardButton("غیرفعال‌سازی" if active else "فعال‌سازی", callback_data=f"adm:paneltoggle:{pid}")],
        [InlineKeyboardButton("🔗 نگاشت پلن‌ها", callback_data=f"adm:pmap:{pid}")],
        [InlineKeyboardButton("✏️ اولویت", callback_data=f"adm:paneladd:prio:{pid}"),
         InlineKeyboardButton("✏️ سقف کاربر", callback_data=f"adm:paneladd:max:{pid}")],
        [InlineKeyboardButton("✏️ آدرس سابسکریپشن", callback_data=f"adm:paneladd:sub:{pid}")],
        [InlineKeyboardButton("🗑 حذف پنل", callback_data=f"adm:paneldel:{pid}")],
        [InlineKeyboardButton("🔙 پنل‌ها", callback_data="adm:panels")],
    ])
    await _edit(q, text, reply_markup=kb)


async def _show_panel_mapping(q, panel_id: int):
    db = SessionLocal()
    try:
        plans = db.query(Plan).order_by(Plan.id).all()
        mapped = {r.plan_id for r in db.query(PlanPanel).filter(PlanPanel.panel_id == panel_id).all()}
    finally:
        db.close()
    kb = [[InlineKeyboardButton(
        f"{'✅' if p.id in mapped else '⬜️'} {p.name}",
        callback_data=f"adm:pmaptoggle:{panel_id}:{p.id}",
    )] for p in plans]
    kb.append([InlineKeyboardButton("🔙 بازگشت به پنل", callback_data=f"adm:panelview:{panel_id}")])
    await _edit(
        q,
        "🔗 <b>نگاشت پلن به پنل</b>\nاگر هیچ پلنی تیک نداشته باشد، این پنل برای همه پلن‌ها (طبق اولویت) در نظر گرفته می‌شود.\n"
        "<i>برای تعیین اینباند خاص از /mapplan استفاده کنید.</i>",
        reply_markup=InlineKeyboardMarkup(kb),
    )


async def _show_plans(q):
    db = SessionLocal()
    try:
        plans = db.query(Plan).order_by(Plan.sort_order, Plan.id).all()
    finally:
        db.close()
    kb = [[InlineKeyboardButton(
        f"{'🟢' if p.is_active else '⚫️'} #{p.id} {p.name} | {p.price:,.0f} ت",
        callback_data=f"adm:planview:{p.id}",
    )] for p in plans]
    kb.append([InlineKeyboardButton("➕ افزودن پلن", callback_data="adm:planadd")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, "📦 <b>مدیریت پلن‌ها</b>", reply_markup=InlineKeyboardMarkup(kb))


async def _show_plan(q, plan_id: int):
    db = SessionLocal()
    try:
        p = db.get(Plan, plan_id)
        if not p:
            await _edit(q, "پلن یافت نشد.", reply_markup=back_kb("adm:plans"))
            return
        text = (
            f"📦 <b>پلن #{p.id}: {esc(p.name)}</b>\n"
            f"وضعیت: {'فعال ✅' if p.is_active else 'غیرفعال ❌'}\n"
            f"💰 قیمت: <b>{format_toman(p.price)}</b>\n"
            f"⏳ مدت: {p.days} روز (0=نامحدود)\n"
            f"📶 حجم: {p.traffic_gb:g} GB (0=نامحدود)\n"
            f"🔌 پروتکل: <code>{esc(p.protocol)}</code>\n"
            f"🎁 تخفیف پلن: {p.discount_percent or 0:g}%\n"
            f"ترتیب نمایش: {p.sort_order or 0}"
        )
        active = p.is_active
    finally:
        db.close()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("غیرفعال‌سازی" if active else "فعال‌سازی", callback_data=f"adm:plantoggle:{plan_id}")],
        [InlineKeyboardButton("✏️ نام", callback_data=f"adm:planfield:{plan_id}:name"),
         InlineKeyboardButton("✏️ قیمت", callback_data=f"adm:planfield:{plan_id}:price")],
        [InlineKeyboardButton("✏️ روز", callback_data=f"adm:planfield:{plan_id}:days"),
         InlineKeyboardButton("✏️ حجم GB", callback_data=f"adm:planfield:{plan_id}:traffic_gb")],
        [InlineKeyboardButton("✏️ تخفیف %", callback_data=f"adm:planfield:{plan_id}:discount_percent"),
         InlineKeyboardButton("✏️ ترتیب", callback_data=f"adm:planfield:{plan_id}:sort_order")],
        [InlineKeyboardButton("🗑 حذف پلن", callback_data=f"adm:plandel:{plan_id}")],
        [InlineKeyboardButton("🔙 پلن‌ها", callback_data="adm:plans")],
    ])
    await _edit(q, text, reply_markup=kb)


async def _show_gateways(q):
    gws = list_available_gateways()
    kb = []
    for g in gws:
        if not g["enabled"]:
            em = "⚫️"
        elif g["configured"]:
            em = "🟢"
        else:
            em = "🟠"
        kb.append([InlineKeyboardButton(f"{em} {GATEWAY_LABELS.get(g['name'], g['display'])}", callback_data=f"adm:gwview:{g['name']}")])
    kb.append([InlineKeyboardButton("💳 کارت‌های بانکی", callback_data="adm:cards")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(
        q,
        "💳 <b>درگاه‌های پرداخت</b>\n🟢 فعال و آماده | 🟠 ناقص | ⚫️ خاموش\nمبلغ داخلی همه درگاه‌ها <b>تومان</b> است.",
        reply_markup=InlineKeyboardMarkup(kb),
    )


async def _show_gateway(q, name: str):
    enabled = is_gateway_enabled(name)
    issues = gateway_config_issues(name)
    cb = "—"
    from app.payments.manager import build_callback_url
    cb = build_callback_url(name) or "—"
    issue_txt = "\n".join(f"• {esc(i)}" for i in issues) or "بدون مشکل ✅"
    text = (
        f"💳 <b>{esc(GATEWAY_LABELS.get(name, name))}</b>\n"
        f"وضعیت: {'فعال ✅' if enabled else 'غیرفعال ❌'}\n"
        f"بررسی تنظیمات:\n{issue_txt}\n\n"
        f"🔗 Callback: <code>{esc(cb)}</code>"
    )
    rows = [[InlineKeyboardButton("خاموش کردن" if enabled else "روشن کردن", callback_data=f"adm:gwtoggle:{name}")]]
    field = GATEWAY_SECRET_FIELD.get(name)
    if field:
        rows.append([InlineKeyboardButton("🔑 تنظیم کلید / آدرس", callback_data=f"adm:gwset:{name}:{field}")])
    if name in ("nowpayments", "plisio", "crypto_manual"):
        rows.append([InlineKeyboardButton("💵 تنظیم نرخ USDT (تومان)", callback_data="adm:setedit:usdt_rate")])
    if name == "nowpayments":
        rows.append([InlineKeyboardButton("🔐 تنظیم IPN Secret", callback_data="adm:setedit:nowpayments_ipn_secret")])
    if name not in ("card_simple", "card_rotating", "crypto_manual"):
        rows.append([InlineKeyboardButton("🔗 آدرس بازگشت اختصاصی", callback_data=f"adm:gwset:{name}:{name}_callback")])
    if name in ("card_simple", "card_rotating"):
        rows.append([InlineKeyboardButton("💳 مدیریت کارت‌ها", callback_data="adm:cards")])
    rows.append([InlineKeyboardButton("🔙 درگاه‌ها", callback_data="adm:gateways")])
    await _edit(q, text, reply_markup=InlineKeyboardMarkup(rows))


async def _show_cards(q):
    from app.payments.card import format_card_number
    db = SessionLocal()
    try:
        cards = db.query(Card).order_by(Card.id).all()
    finally:
        db.close()
    kb = []
    lines = ["💳 <b>کارت‌های بانکی</b>", ""]
    for c in cards:
        em = "✅" if c.is_active else "❌"
        lines.append(f"{em} #{c.id} <code>{format_card_number(c.card_number)}</code> — {esc(c.owner_name or '')} ({esc(c.bank_name or '')}) | استفاده: {c.usage_count or 0}")
        kb.append([
            InlineKeyboardButton(f"{'غیرفعال' if c.is_active else 'فعال'} #{c.id}", callback_data=f"adm:cardtoggle:{c.id}"),
            InlineKeyboardButton(f"🗑 حذف #{c.id}", callback_data=f"adm:carddel:{c.id}"),
        ])
    kb.append([InlineKeyboardButton("➕ افزودن کارت", callback_data="adm:cardadd")])
    kb.append([InlineKeyboardButton("🔙 درگاه‌ها", callback_data="adm:gateways")])
    await _edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb))


async def _show_discounts(q):
    db = SessionLocal()
    try:
        rows = db.query(DiscountCode).order_by(DiscountCode.id.desc()).limit(20).all()
    finally:
        db.close()
    lines = ["🎟 <b>کدهای تخفیف</b>", ""]
    kb = []
    for d in rows:
        em = "✅" if d.is_active else "❌"
        exp = d.expire_at.strftime("%Y-%m-%d") if d.expire_at else "نامحدود"
        lines.append(f"{em} <code>{esc(d.code)}</code> — {d.percent:g}% | {d.used_count}/{d.max_uses or '∞'} | تا {exp}")
        kb.append([
            InlineKeyboardButton(f"تغییر وضعیت {d.code}", callback_data=f"adm:disctoggle:{d.id}"),
            InlineKeyboardButton(f"🗑 {d.code}", callback_data=f"adm:discdel:{d.id}"),
        ])
    kb.append([InlineKeyboardButton("➕ کد جدید", callback_data="adm:discadd")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb))


async def _show_users(q, page: int, query_str: str = ""):
    page = max(0, page)
    db = SessionLocal()
    try:
        query = db.query(User)
        if query_str:
            num = to_int(query_str, -1)
            if num > 0:
                query = query.filter(User.telegram_id == num)
            else:
                like = f"%{query_str}%"
                query = query.filter((User.username.ilike(like)) | (User.first_name.ilike(like)))
        total = query.count()
        rows = query.order_by(User.id.desc()).offset(page * 8).limit(8).all()
    finally:
        db.close()
    kb = []
    for u in rows:
        em = "⛔️" if u.is_banned else "👤"
        kb.append([InlineKeyboardButton(
            f"{em} {u.first_name or ''} (@{u.username or u.telegram_id}) | {u.balance:,.0f} ت",
            callback_data=f"adm:uview:{u.telegram_id}",
        )])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"adm:users:{page - 1}:{query_str}"))
    if (page + 1) * 8 < total:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"adm:users:{page + 1}:{query_str}"))
    if nav:
        kb.append(nav)
    kb.append([InlineKeyboardButton("🔍 جستجوی کاربر", callback_data="adm:usersearch")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, f"👥 <b>کاربران</b> ({total} نفر)", reply_markup=InlineKeyboardMarkup(kb))


async def _show_user(q, uid: int):
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.telegram_id == uid).first()
        if not u:
            await _edit(q, "کاربر یافت نشد.", reply_markup=back_kb("adm:users:0"))
            return
        cfgs = db.query(UserConfig).filter(UserConfig.user_id == uid).count()
        pays = db.query(Payment).filter(Payment.user_id == uid, Payment.status == "paid").count()
        text = (
            f"👤 <b>{esc(u.first_name or '-')}</b>\n"
            f"🆔 <code>{u.telegram_id}</code> | @{esc(u.username or '-')}\n"
            f"وضعیت: {'⛔️ مسدود' if u.is_banned else 'فعال'}\n"
            f"💰 موجودی: <b>{format_toman(u.balance)}</b>\n"
            f"📊 مجموع خرید: {format_toman(u.total_spent or 0)} ({pays} پرداخت)\n"
            f"📦 سرویس‌ها: {cfgs}\n"
            f"👥 معرف: <code>{u.referred_by or '-'}</code>\n"
            f"عضویت: {u.created_at.strftime('%Y-%m-%d') if u.created_at else '-'}"
        )
        banned = u.is_banned
    finally:
        db.close()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 تنظیم موجودی (+/-)", callback_data=f"adm:ubal:{uid}")],
        [InlineKeyboardButton("رفع مسدودی" if banned else "⛔️ مسدودسازی", callback_data=f"adm:uban:{uid}")],
        [InlineKeyboardButton("🔙 کاربران", callback_data="adm:users:0")],
    ])
    await _edit(q, text, reply_markup=kb)


async def _show_tickets(q):
    rows = list_open_tickets(25)
    em = {"open": "🟡", "answered": "🟢"}
    kb = [[InlineKeyboardButton(
        f"{em.get(t.status, '')} #{t.id} | {t.user_id} | {(t.subject or '')[:24]}",
        callback_data=f"adm:tview:{t.id}",
    )] for t in rows]
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, "🎟 <b>تیکت‌های باز پشتیبانی</b>" if rows else "تیکت بازی وجود ندارد ✅", reply_markup=InlineKeyboardMarkup(kb))


async def _show_ticket(q, tid: int):
    t, msgs = get_ticket(tid)
    if not t:
        await _edit(q, "تیکت یافت نشد.", reply_markup=back_kb("adm:tickets"))
        return
    lines = [f"🎟 <b>تیکت #{t.id}</b> — کاربر <code>{t.user_id}</code> — {esc(t.status)}", f"📌 {esc(t.subject or '')}", ""]
    for m in msgs[-8:]:
        who = "👨‍💼 مدیر" if m.is_admin else "👤 کاربر"
        lines.append(f"{who}: {esc(m.body[:350])}")
    rows = []
    if t.status != "closed":
        rows.append([
            InlineKeyboardButton("✏️ پاسخ", callback_data=f"adm:treply:{tid}"),
            InlineKeyboardButton("✅ بستن", callback_data=f"adm:tclose:{tid}"),
        ])
    rows.append([InlineKeyboardButton("👤 کاربر", callback_data=f"adm:uview:{t.user_id}")])
    rows.append([InlineKeyboardButton("🔙 تیکت‌ها", callback_data="adm:tickets")])
    await _edit(q, "\n\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


async def _show_license(q, is_private: bool):
    info = get_license_info()
    exp = info["expire_at"].strftime("%Y-%m-%d %H:%M") if info.get("expire_at") else "—"
    err = f"\n⚠️ {esc(info['error'])}" if info.get("error") else ""
    kb = InlineKeyboardMarkup([
        *([[InlineKeyboardButton("🔑 فعال‌سازی لایسنس جدید", callback_data="adm:license:enter")]] if is_private else []),
        *([[InlineKeyboardButton("🗑 غیرفعال‌سازی لایسنس", callback_data="adm:license:off")]] if info["edition"] == "VIP" else []),
        [InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")],
    ])
    await _edit(
        q,
        f"🔑 <b>مدیریت لایسنس</b>\n\n"
        f"نسخهٔ فعلی: <b>{esc(info['edition'])}</b>\n"
        f"شناسهٔ لایسنس: <code>{esc(str(info.get('license_id') or '—'))}</code>\n"
        f"انقضا: {exp}\n"
        f"شناسهٔ نصب (HWID):\n<code>{esc(info['hwid'])}</code>{err}",
        reply_markup=kb,
    )


async def _show_settings(q):
    toggles = [
        ("card_to_card_enabled", "کارت‌به‌کارت"),
        ("crypto_enabled", "پرداخت ارزی (USDT)"),
        ("referral_enabled", "زیرمجموعه‌گیری"),
        ("referral_first_only", "پاداش فقط اولین خرید"),
    ]
    lines = ["⚙️ <b>تنظیمات ربات</b>", ""]
    kb = []
    for key, label in toggles:
        default = "1" if key in ("card_to_card_enabled", "crypto_enabled") else "1"
        on = get_setting(key, default) == "1"
        kb.append([InlineKeyboardButton(f"{'✅' if on else '❌'} {label}", callback_data=f"adm:settoggle:{key}")])
    comp = get_setting("compensation_mode", "wallet")
    lines.append(f"سیاست خطای ساخت سرویس: <b>{'عودت خودکار به کیف پول' if comp == 'wallet' else 'بررسی دستی مدیر'}</b>")
    kb.append([InlineKeyboardButton("🔄 تغییر سیاست خطای ساخت سرویس", callback_data="adm:settoggle:compensation_mode")])
    for key, label, sensitive in SETTINGS_ITEMS:
        val = get_setting(key, "")
        if sensitive:
            shown = "●●●●●●" if val else "—"
        elif key in ("terms_of_service", "privacy_policy", "refund_policy"):
            shown = f"{len(val)} کاراکتر" if val else "تنظیم نشده"
        else:
            shown = val[:40] if val else "—"
        lines.append(f"• <b>{esc(label)}</b>: <code>{esc(shown)}</code>")
        kb.append([InlineKeyboardButton(f"✏️ {label}", callback_data=f"adm:setedit:{key}")])
    web_on = get_setting("web_panel_enabled", "0") == "1"
    web_url = ""
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    if base:
        web_url = f"{base}/admin"
    web_label = f"{'✅' if web_on else '❌'} پنل وب مدیریت"
    if web_on:
        lines.append(f"🌐 پنل وب: <b>{'فعال' if web_url else 'فعال (PUBLIC_BASE_URL خالی است)'}</b>")
        if web_url:
            lines.append(f"   آدرس: <code>{esc(web_url)}</code>")
    elif not get_setting("web_password_hash", ""):
        lines.append("🌐 پنل وب: <b>غیرفعال</b> — با روشن‌کردن، اولین ورود صفحهٔ ساخت رمز را نشان می‌دهد.")
    kb.append([InlineKeyboardButton(web_label, callback_data="adm:webtoggle")])
    if web_on and web_url:
        kb.append([InlineKeyboardButton("🔗 بازکردن پنل وب", url=web_url)])
    kb.append([InlineKeyboardButton("🔑 تغییر نام کاربری/رمز پنل وب", callback_data="adm:webcred")])
    kb.append([InlineKeyboardButton("📣 ارسال همگانی", callback_data="adm:broadcast")])
    kb.append([InlineKeyboardButton("💾 دریافت بکاپ رمزنگاری‌شده دیتابیس", callback_data="adm:backup")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
    await _edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb))


async def _send_backup(q, is_private: bool):
    if not is_private:
        await q.answer("ارسال بکاپ فقط در پیوی ربات مجاز است.", show_alert=True)
        return
    from app.services.backup import create_encrypted_backup
    try:
        buf, filename = await asyncio.to_thread(create_encrypted_backup)
        await q.message.chat.send_document(buf, filename=filename, caption="💾 بکاپ رمزنگاری‌شده دیتابیس (ENC::Fernet). این فایل را در جای امن نگه دارید.")
    except Exception as exc:
        log.exception("Backup creation failed")
        await q.answer(f"خطا در ساخت بکاپ: {type(exc).__name__}", show_alert=True)


# ═══════════════════════════════════════════════════════════
# Commands & Wizard text/media handlers
# ═══════════════════════════════════════════════════════════

SENSITIVE_COMMANDS = {"/addpanel", "/setgateway", "/addcard"}


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    text = update.message.text or ""
    command = text.split(maxsplit=1)[0].split("@")[0] if text else ""
    _, _, raw = text.partition(" ")

    if command == "/cancel":
        clear_admin_state(context)
        await update.message.reply_text("عملیات لغو شد.")
        return

    if command in SENSITIVE_COMMANDS:
        await _safe_delete_message(update.message)
        if update.effective_chat.type != "private":
            await update.effective_user.send_message(
                "⚠️ پیام حاوی اطلاعات حساس حذف شد. دستورهای رمز/توکن پنل و درگاه فقط باید در پیوی ربات ارسال شوند."
            )
            return
    try:
        if command in ("/diagnose", "/health"):
            from app.services.health import build_report
            report = await asyncio.to_thread(build_report)
            await update.message.reply_text(report.render()[:4000], parse_mode="HTML")
            return
        if command == "/adminhelp":
            await update.message.reply_text(
                "دستورهای مدیریت (یا از منوی «پنل مدیریت» استفاده کنید):\n"
                "/addplan نام|قیمت_تومان|روز|حجم_GB|پروتکل\n"
                "/addpanel نام|نوع(marzban/pasarguard/phoenix/alireza/xui)|URL|یوزر|پسورد|توکن\n"
                "/mapplan شناسه_پلن|شناسه_پنل|inboundها_با_کاما_یا_-\n"
                "/addcard شماره|نام_دارنده|بانک\n"
                "/testpanel شناسه_پنل\n"
                "/diagnose — بررسی سلامت کل سیستم\n"
                "/setgateway setting_key|value"
            )
            return
        if command in ("/addplan", "/addpanel", "/mapplan", "/addcard", "/testpanel", "/setgateway"):
            await _handle_legacy_admin_command(update, command, raw)
            return
        await update.message.reply_text("دستور ناشناخته است. /adminhelp")
    except ValueError as exc:
        await update.message.reply_text(f"خطای فرمت: {redact(exc)}. راهنما: /adminhelp")
    except Exception:
        log.exception("Admin command %s failed", command)
        await update.message.reply_text("❌ خطا در پردازش دستور مدیریتی. جزئیات در لاگ سرور ثبت شد. راهنما: /adminhelp")


async def _handle_legacy_admin_command(update: Update, command: str, raw: str):
    db = SessionLocal()
    try:
        if command == "/addplan":
            if get_edition() != Edition.VIP and db.query(Plan).count() >= 5:
                await update.message.reply_text("نسخه رایگان حداکثر ۵ پلن دارد.")
                return
            p = raw.split("|")
            if len(p) != 5:
                raise ValueError("فرمت نادرست")
            obj = Plan(name=p[0].strip(), price=float(p[1]), days=int(p[2]), traffic_gb=float(p[3]), protocol=p[4].strip().lower(), is_active=True)
            db.add(obj)
            db.commit()
            await update.message.reply_text(f"پلن ساخته شد. شناسه: {obj.id}")
        elif command == "/addpanel":
            p = raw.split("|")
            if len(p) != 6:
                raise ValueError("فرمت نادرست")
            obj = Panel(
                name=p[0].strip(), panel_type=p[1].strip().lower(), base_url=p[2].strip(),
                username=p[3].strip() or None, password=p[4].strip() or None, api_token=p[5].strip() or None, is_active=True,
            )
            db.add(obj)
            db.commit()
            await update.message.reply_text(f"پنل ثبت شد. شناسه: {obj.id}. اتصال را از منوی پنل‌ها تست کنید.")
        elif command == "/testpanel":
            from app.panels.manager import get_adapter
            panel = db.get(Panel, int(raw.strip()))
            if not panel:
                await update.message.reply_text("پنل پیدا نشد.")
                return
            db.expunge(panel)
            adapter = get_adapter(panel)
            try:
                result = await adapter.test_connection()
            finally:
                await adapter.close()
            await update.message.reply_text(result.message)
        elif command == "/mapplan":
            p = raw.split("|")
            if len(p) != 3:
                raise ValueError("فرمت نادرست")
            inbound = None if p[2].strip() == "-" else [x.strip() for x in p[2].split(",") if x.strip()]
            existing = db.query(PlanPanel).filter(PlanPanel.plan_id == int(p[0]), PlanPanel.panel_id == int(p[1])).first()
            if existing:
                existing.inbound_ids = inbound
            else:
                db.add(PlanPanel(plan_id=int(p[0]), panel_id=int(p[1]), inbound_ids=inbound))
            db.commit()
            await update.message.reply_text("نگاشت پلن به پنل ذخیره شد.")
        elif command == "/addcard":
            from app.payments.card import is_valid_card_number, normalize_card_number
            p = raw.split("|")
            if len(p) != 3 or not is_valid_card_number(p[0]):
                raise ValueError("فرمت نادرست یا شماره کارت نامعتبر")
            db.add(Card(card_number=normalize_card_number(p[0]), owner_name=p[1].strip(), bank_name=p[2].strip(), is_active=True))
            db.commit()
            await update.message.reply_text("کارت پرداخت ثبت شد.")
        elif command == "/setgateway":
            p = raw.split("|", 1)
            if len(p) != 2:
                raise ValueError("فرمت نادرست (کلید|مقدار)")
            set_setting(p[0].strip(), p[1].strip())
            await update.message.reply_text(f"تنظیم `{p[0].strip()}` ذخیره شد. (پیام حاوی مقدار حذف شد)", parse_mode="Markdown")
    finally:
        db.close()


async def admin_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle admin media for broadcast drafts or ticket attachments."""
    if not is_admin(update.effective_user.id):
        return False
    msg = update.message
    draft = context.user_data.get("broadcast_draft")
    if draft and draft.get("step") == "input":
        photo = msg.photo[-1] if msg.photo else None
        doc = msg.document
        draft.update({
            "step": "confirm",
            "text": msg.caption or "",
            "photo": photo.file_id if photo else None,
            "doc": doc.file_id if doc else None,
            "has_doc": bool(doc and not photo),
        })
        db = SessionLocal()
        try:
            cnt = db.query(User).filter(User.is_banned.is_(False)).count()
        finally:
            db.close()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"🚀 ارسال به {cnt} کاربر", callback_data="adm:bc:send")],
            [InlineKeyboardButton("❌ لغو", callback_data="adm:bc:cancel")],
        ])
        await msg.reply_text("📣 پیش‌نمایش ذخیره شد. تأیید می‌کنید؟", reply_markup=kb)
        return True
    return False


async def _handle_web_credentials(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume the 'username password' message that sets web panel credentials."""
    state = context.user_data.get("awaiting_web_cred")
    if not state or not update.message:
        return False
    if update.effective_chat.type != "private":
        return False
    raw = (update.message.text or "").strip()
    context.user_data.pop("awaiting_web_cred", None)
    await _safe_delete_message(update.message)
    from app.web import auth as web_auth

    parts = raw.split(None, 1)
    if len(parts) != 2:
        await update.effective_chat.send_message(
            "قالب درست نیست. مثال:\n<code>admin YourStrongPass123</code>", parse_mode="HTML")
        return True
    username, password = parts[0][:64], parts[1]
    try:
        web_auth.save_credentials(username, password)
        web_auth.set_panel_enabled(True)
    except web_auth.AuthError as exc:
        await update.effective_chat.send_message(f"❌ {exc}")
        return True
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    where = f"{base}/admin" if base else "http://<server-ip>:8080/admin"
    await update.effective_chat.send_message(
        f"✅ حساب پنل وب ساخته شد.\n👤 کاربر: <b>{esc(username)}</b>\n"
        f"🌐 آدرس: <code>{where}</code>\n\nبرای امنیت، از این پس رمز را فقط از پنل تغییر دهید.",
        parse_mode="HTML",
    )
    return True


async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle admin text input. Returns True if consumed."""
    if not is_admin(update.effective_user.id):
        return False
    if await _handle_web_credentials(update, context):
        return True
    msg = update.message
    admin_id = update.effective_user.id
    text = (msg.text or "").strip()

    if context.user_data.get("awaiting_license") or text.startswith(("TNT1.", "TNT-")):
        context.user_data.pop("awaiting_license", None)
        if update.effective_chat.type != "private":
            await _safe_delete_message(msg)
            await update.effective_user.send_message("⚠️ کلید لایسنس را فقط در پیوی ربات ارسال کنید. پیام گروه حذف شد.")
            return True
        await _safe_delete_message(msg)
        ok, out = activate_license(text)
        await context.bot.send_message(update.effective_chat.id, out, parse_mode="HTML" if "<code>" in out else None)
        return True

    rpid = context.user_data.get("rejecting_payment")
    if rpid:
        await _do_reject(None, context, admin_id, rpid, text[:300])
        return True

    tid = context.user_data.pop("ticket_reply", None)
    if tid:
        ok, msg_out, uid = add_ticket_message(tid, admin_id, text[:2000], is_admin=True)
        if ok and uid:
            try:
                await context.bot.send_message(uid, f"💬 <b>پاسخ پشتیبانی به تیکت #{tid}:</b>\n\n{esc(text[:2000])}", parse_mode="HTML")
            except Exception as exc:
                log.info("ticket-reply DM to %s failed: %s", uid, exc)
        await msg.reply_text("✅ پاسخ ارسال شد." if ok else msg_out, reply_markup=back_kb(f"adm:tview:{tid}"))
        return True

    uid_adj = context.user_data.pop("user_balance_adjust", None)
    if uid_adj:
        cleaned = text.replace(" ", "").replace(",", "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
        try:
            delta = float(cleaned)
        except ValueError:
            await msg.reply_text("مبلغ نامعتبر است. مثال: +50000 یا -20000")
            return True
        if abs(delta) > 1_000_000_000:
            await msg.reply_text("مبلغ بیش از حد مجاز است.")
            return True
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.telegram_id == uid_adj).first()
            if not u:
                await msg.reply_text("کاربر یافت نشد.")
                return True
            before = u.balance or 0.0
            from sqlalchemy import func as _func
            from sqlalchemy import update as _update
            # Clamp inside the statement so a concurrent credit is neither lost nor negated.
            db.execute(
                _update(User)
                .where(User.telegram_id == uid_adj)
                .values(balance=_func.max(0.0, User.balance + delta))
            )
            db.commit()
            db.refresh(u)
            actual = u.balance - before
            db.add(Transaction(
                user_id=uid_adj, amount=actual, type="admin_adjust",
                description=f"تغییر موجودی توسط مدیر {admin_id}", created_at=_now(),
            ))
            db.commit()
        finally:
            db.close()
        await msg.reply_text(f"✅ موجودی کاربر {uid_adj} به مقدار {actual:,.0f} تومان تغییر کرد.", reply_markup=back_kb(f"adm:uview:{uid_adj}"))
        return True

    skey = context.user_data.pop("setting_edit", None)
    if skey:
        sensitive = next((s for k, _, s in SETTINGS_ITEMS if k == skey), False)
        is_policy = skey in ("terms_of_service", "privacy_policy", "refund_policy")
        if sensitive:
            await _safe_delete_message(msg)
        if is_policy and text == "-":
            set_setting(skey, "")
            await context.bot.send_message(admin_id, f"🗑 متن <code>{esc(skey)}</code> پاک شد.", parse_mode="HTML", reply_markup=back_kb("adm:settings"))
            return True
        if is_policy:
            set_setting(skey, text[:3500])
            await context.bot.send_message(
                admin_id,
                f"✅ متن <code>{esc(skey)}</code> ذخیره شد ({len(text)} کاراکتر).\nمشتریان آن را از «پشتیبانی ← قوانین» می‌بینند.",
                parse_mode="HTML", reply_markup=back_kb("adm:settings"),
            )
            return True
        if skey in ("usdt_rate", "wallet_min_charge", "wallet_max_charge", "referral_percent", "referral_min_amount"):
            val = to_int(text, -1)
            if val < 0 or (skey == "usdt_rate" and val <= 0) or (skey == "referral_percent" and val > 100):
                await context.bot.send_message(admin_id, "مقدار عددی نامعتبر است.")
                return True
            text = str(val)
        set_setting(skey, text)
        await context.bot.send_message(admin_id, f"✅ تنظیم <code>{esc(skey)}</code> ذخیره شد.", parse_mode="HTML", reply_markup=back_kb("adm:settings"))
        return True

    draft = context.user_data.get("broadcast_draft")
    if draft and draft.get("step") == "input":
        draft.update({"step": "confirm", "text": text, "photo": None})
        db = SessionLocal()
        try:
            cnt = db.query(User).filter(User.is_banned.is_(False)).count()
        finally:
            db.close()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"🚀 ارسال به {cnt} کاربر", callback_data="adm:bc:send")],
            [InlineKeyboardButton("❌ لغو", callback_data="adm:bc:cancel")],
        ])
        await msg.reply_text(
            f"📣 <b>پیش‌نمایش پیام همگانی</b>\n\n{esc(text[:500])}\n\nگیرندگان: <b>{cnt}</b> کاربر. ارسال شود؟",
            parse_mode="HTML", reply_markup=kb,
        )
        return True

    wizard = context.user_data.get("wizard")
    if wizard:
        consumed = await _handle_wizard(update, context, wizard)
        if consumed:
            return True

    return False


async def _handle_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE, w: dict) -> bool:
    msg = update.message
    admin_id = update.effective_user.id
    text = (msg.text or "").strip()
    kind = w.get("kind")

    if kind == "user_search":
        context.user_data.pop("wizard", None)
        db = SessionLocal()
        try:
            num = to_int(text.lstrip("@"), -1)
            q = db.query(User)
            if num > 0:
                u = q.filter(User.telegram_id == num).first()
                users = [u] if u else []
            else:
                like = f"%{text.lstrip('@')}%"
                users = q.filter((User.username.ilike(like)) | (User.first_name.ilike(like))).limit(10).all()
        finally:
            db.close()
        if not users:
            await msg.reply_text("کاربری یافت نشد.", reply_markup=back_kb("adm:users:0"))
        elif len(users) == 1:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("👤 مشاهده پروفایل", callback_data=f"adm:uview:{users[0].telegram_id}")]])
            await msg.reply_text(f"کاربر یافت شد: {esc(users[0].first_name or '')} (<code>{users[0].telegram_id}</code>)", parse_mode="HTML", reply_markup=kb)
        else:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"{u.first_name or ''} (@{u.username or u.telegram_id})", callback_data=f"adm:uview:{u.telegram_id}")] for u in users])
            await msg.reply_text("نتایج جستجو:", reply_markup=kb)
        return True

    if kind == "gw_setting":
        context.user_data.pop("wizard", None)
        key = w["key"]
        sensitive = key in GATEWAY_SECRET_FIELD.values() and key != "usdt_address"
        if sensitive:
            await _safe_delete_message(msg)
        if key == "usdt_address":
            from app.payments.crypto import is_valid_trc20_address
            if not is_valid_trc20_address(text):
                await msg.reply_text("❌ آدرس TRC20 نامعتبر است (checksum اشتباه است).")
                return True
        set_setting(key, text)
        await context.bot.send_message(admin_id, f"✅ <code>{esc(key)}</code> ذخیره شد.", parse_mode="HTML", reply_markup=back_kb(w["back"]))
        return True

    if kind == "plan":
        parts = [x.strip() for x in text.split("|")]
        if len(parts) not in (5, 6):
            await msg.reply_text("فرمت نادرست. مثال: نام|100000|30|50|vless|0")
            return True
        try:
            price = float(to_int(parts[1], -1))
            days = int(parts[2])
            gb = float(parts[3])
            disc = float(parts[4 + 1]) if len(parts) == 6 else 0.0
            if price < 0 or days < 0 or gb < 0 or not (0 <= disc <= 100):
                raise ValueError
        except ValueError:
            await msg.reply_text("اعداد نامعتبر هستند.")
            return True
        db = SessionLocal()
        try:
            p = Plan(name=parts[0][:120], price=price, days=days, traffic_gb=gb, protocol=(parts[4] or "vless").lower(), discount_percent=disc, is_active=True)
            db.add(p)
            db.commit()
            pid = p.id
        finally:
            db.close()
        context.user_data.pop("wizard", None)
        await msg.reply_text(f"✅ پلن #{pid} ایجاد شد.", reply_markup=back_kb(f"adm:planview:{pid}"))
        return True

    if kind == "plan_edit":
        context.user_data.pop("wizard", None)
        plan_id, field = w["plan_id"], w["field"]
        db = SessionLocal()
        try:
            p = db.get(Plan, plan_id)
            if not p:
                return True
            try:
                if field == "name":
                    if not text:
                        raise ValueError
                    p.name = text[:120]
                elif field == "price":
                    val = to_int(text, -1)
                    if val < 0:
                        raise ValueError
                    p.price = float(val)
                elif field in ("days", "sort_order"):
                    p.__setattr__(field, to_int(text, 0))
                elif field in ("traffic_gb", "discount_percent"):
                    val = float(text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))
                    if val < 0 or (field == "discount_percent" and val > 100):
                        raise ValueError
                    p.__setattr__(field, val)
                db.commit()
            except ValueError:
                await msg.reply_text("مقدار نامعتبر است.")
                return True
        finally:
            db.close()
        await msg.reply_text("✅ پلن بروزرسانی شد.", reply_markup=back_kb(f"adm:planview:{plan_id}"))
        return True

    if kind == "card_add":
        from app.payments.card import is_valid_card_number, normalize_card_number
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 3 or not is_valid_card_number(parts[0]):
            await msg.reply_text("فرمت یا شماره کارت نامعتبر است. مثال: 6037991234567890|نام|ملی")
            return True
        db = SessionLocal()
        try:
            db.add(Card(card_number=normalize_card_number(parts[0]), owner_name=parts[1], bank_name=parts[2], is_active=True))
            db.commit()
        finally:
            db.close()
        context.user_data.pop("wizard", None)
        await msg.reply_text("✅ کارت ثبت شد.", reply_markup=back_kb("adm:cards"))
        return True

    if kind == "discount_add":
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 4:
            await msg.reply_text("فرمت نادرست. مثال: YALDA20|20|100|7")
            return True
        try:
            pct = float(parts[1])
            max_uses = int(parts[2])
            days = int(parts[3])
            if not (0 < pct <= 100) or max_uses < 0 or days < 0:
                raise ValueError
        except ValueError:
            await msg.reply_text("اعداد نامعتبر هستند.")
            return True
        db = SessionLocal()
        try:
            code = parts[0].upper()
            if db.query(DiscountCode).filter(DiscountCode.code == code).first():
                await msg.reply_text("این کد قبلاً وجود دارد.")
                return True
            exp = _now() + timedelta(days=days) if days > 0 else None
            db.add(DiscountCode(code=code, percent=pct, max_uses=max_uses, expire_at=exp, is_active=True))
            db.commit()
        finally:
            db.close()
        context.user_data.pop("wizard", None)
        await msg.reply_text(f"✅ کد تخفیف {code} ایجاد شد.", reply_markup=back_kb("adm:discounts"))
        return True

    if kind == "panel_field":
        context.user_data.pop("wizard", None)
        panel_id, field = w["panel_id"], w["field"]
        db = SessionLocal()
        try:
            p = db.get(Panel, panel_id)
            if p:
                if field == "prio":
                    p.priority = max(1, to_int(text, 1))
                elif field == "max":
                    p.max_users = max(0, to_int(text, 0))
                elif field == "sub":
                    if text != "-" and not text.startswith(("https://", "http://")):
                        await msg.reply_text("آدرس نامعتبر است؛ با https:// شروع کنید یا - بفرستید.")
                        return True
                    p.subscription_base_url = None if text == "-" else text.rstrip("/")
                db.commit()
        finally:
            db.close()
        await msg.reply_text("✅ پنل بروزرسانی شد.", reply_markup=back_kb(f"adm:panelview:{panel_id}"))
        return True

    if kind == "panel":
        if update.effective_chat.type != "private":
            context.user_data.pop("wizard", None)
            return True
        step = w["step"]
        d = w["data"]
        if step == 0:
            d["name"] = text[:120]
            w["step"] = 1
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("Marzban", callback_data="adm:ptype:marzban"),
                 InlineKeyboardButton("Pasarguard", callback_data="adm:ptype:pasarguard")],
                [InlineKeyboardButton("Phoenix", callback_data="adm:ptype:phoenix"),
                 InlineKeyboardButton("Alireza", callback_data="adm:ptype:alireza")],
                [InlineKeyboardButton("3x-ui", callback_data="adm:ptype:xui")],
            ])
            await msg.reply_text("🖥 <b>ثبت پنل (۲/۶)</b>\nنوع پنل را انتخاب کنید:", parse_mode="HTML", reply_markup=kb)
        elif step == 2:
            if not text.startswith(("http://", "https://")):
                await msg.reply_text("آدرس باید با https:// یا http:// شروع شود.")
                return True
            d["base_url"] = text
            w["step"] = 3
            await msg.reply_text("🖥 <b>ثبت پنل (۴/۶)</b>\nنام کاربری ادمین پنل را ارسال کنید (یا <code>-</code> اگر فقط توکن دارید):", parse_mode="HTML")
        elif step == 3:
            d["username"] = None if text == "-" else text
            w["step"] = 4
            await msg.reply_text("🖥 <b>ثبت پنل (۵/۶)</b>\nرمز عبور را ارسال کنید (یا <code>-</code>):\n🔐 پیام شما بلافاصله حذف می‌شود.", parse_mode="HTML")
        elif step == 4:
            await _safe_delete_message(msg)
            d["password"] = None if text == "-" else text
            w["step"] = 5
            await context.bot.send_message(admin_id, "🖥 <b>ثبت پنل (۶/۶)</b>\nAPI Token (اختیاری) را ارسال کنید یا <code>-</code>:", parse_mode="HTML")
        elif step == 5:
            await _safe_delete_message(msg)
            d["api_token"] = None if text == "-" else text
            if not d.get("api_token") and not (d.get("username") and d.get("password")):
                await context.bot.send_message(admin_id, "حداقل یوزر/پسورد یا توکن لازم است. دوباره /adm پنل‌ها را باز کنید.")
                context.user_data.pop("wizard", None)
                return True
            db = SessionLocal()
            try:
                p = Panel(**d, is_active=True)
                db.add(p)
                db.commit()
                pid = p.id
            finally:
                db.close()
            context.user_data.pop("wizard", None)
            await context.bot.send_message(admin_id, f"✅ پنل #{pid} ثبت شد. ابتدا تست اتصال بزنید.", reply_markup=back_kb(f"adm:panelview:{pid}"))
        return True

    return False


async def _run_broadcast(bot, admin_id: int, draft: dict):
    db = SessionLocal()
    try:
        ids = [r[0] for r in db.query(User.telegram_id).filter(User.is_banned.is_(False)).all()]
    finally:
        db.close()
    sent, failed, blocked = 0, 0, 0
    sem = asyncio.Semaphore(15)

    async def send_one(uid: int):
        nonlocal sent, failed, blocked
        async with sem:
            try:
                if draft.get("photo"):
                    await bot.send_photo(uid, photo=draft["photo"], caption=draft.get("text") or None)
                elif draft.get("doc"):
                    await bot.send_document(uid, document=draft["doc"], caption=draft.get("text") or None)
                else:
                    await bot.send_message(uid, draft["text"])
                sent += 1
            except Forbidden:
                blocked += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)  # ~20 req/s max, safely under Telegram's 30 msg/s global limit

    for i in range(0, len(ids), 100):
        await asyncio.gather(*(send_one(u) for u in ids[i:i + 100]))
    try:
        await bot.send_message(
            admin_id,
            f"📣 <b>گزارش پایان ارسال همگانی</b>\n\n"
            f"✅ ارسال موفق: {sent}\n"
            f"🚫 بلاک کرده‌اند: {blocked}\n"
            f"⚠️ خطا: {failed}\n"
            f"کل: {len(ids)}",
            parse_mode="HTML",
        )
    except Exception as exc:      # summary chat may be gone
        log.info("broadcast summary message failed: %s", exc)
