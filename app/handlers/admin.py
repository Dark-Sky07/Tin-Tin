"""Minimal admin console for status, plans, panel registration and receipt review."""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from app.database import SessionLocal, Plan, Panel, Payment, User, UserConfig
from app.licensing import get_edition, activate_license, get_license_info
from app.utils.helpers import is_admin
from app.utils.keyboards import admin_kb, back_kb
from app.utils.security import redact

async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        await q.answer("دسترسی ندارید", show_alert=True); return
    await q.answer()
    data = q.data
    db = SessionLocal()
    try:
        if data == "adm:main":
            await q.edit_message_text("⚙️ پنل مدیریت", reply_markup=admin_kb(get_edition().value))
        elif data == "adm:stats":
            counts = [db.query(User).count(), db.query(Plan).count(), db.query(Panel).count(), db.query(UserConfig).count()]
            await q.edit_message_text(f"📊 آمار\nکاربران: {counts[0]}\nپلن‌ها: {counts[1]}\nپنل‌ها: {counts[2]}\nسرویس‌های فروخته‌شده: {counts[3]}", reply_markup=back_kb("adm:main"))
        elif data == "adm:plans":
            plans = db.query(Plan).order_by(Plan.id).all()
            text = "📦 پلن‌ها\n" + ("\n".join(f"#{p.id} {p.name} — {p.price:,.0f} تومان | {p.traffic_gb:g}GB / {p.days} روز" for p in plans) if plans else "هنوز پلنی ثبت نشده.")
            await q.edit_message_text(text + "\n\nبرای افزودن/ویرایش از دیتابیس یا رابط مدیریتی استفاده کنید.", reply_markup=back_kb("adm:main"))
        elif data == "adm:panels":
            panels = db.query(Panel).order_by(Panel.id).all()
            text = "🖥 پنل‌ها\n" + ("\n".join(f"#{p.id} {p.name} ({p.panel_type}) — {'فعال' if p.is_active else 'غیرفعال'}" for p in panels) if panels else "هنوز پنلی ثبت نشده.")
            await q.edit_message_text(text + "\n\nبرای ثبت پنل، رکورد را در دیتابیس بسازید؛ فرم تعاملی در نسخه بعدی اضافه می‌شود.", reply_markup=back_kb("adm:main"))
        elif data == "adm:license":
            from html import escape
            info = get_license_info()
            exp = info["expire_at"].strftime("%Y-%m-%d %H:%M") if info.get("expire_at") else "—"
            err = f"\n⚠️ {escape(info['error'])}" if info.get("error") else ""
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔑 فعال‌سازی لایسنس جدید", callback_data="adm:license:enter")],
                *([ [InlineKeyboardButton("🗑 غیرفعال‌سازی لایسنس", callback_data="adm:license:off")] ] if info["edition"] == "VIP" else []),
                [InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")],
            ])
            await q.edit_message_text(
                f"🔑 <b>مدیریت لایسنس</b>\n\n"
                f"نسخهٔ فعلی: <b>{info['edition']}</b>\n"
                f"شناسهٔ لایسنس: <code>{escape(str(info.get('license_id') or '—'))}</code>\n"
                f"انقضا: {exp}\n"
                f"شناسهٔ نصب (HWID):\n<code>{escape(info['hwid'])}</code>{err}",
                reply_markup=kb, parse_mode="HTML",
            )
        elif data == "adm:license:enter":
            if update.effective_chat.type != "private":
                await q.answer("فعال‌سازی لایسنس فقط در پیوی ربات انجام می‌شود.", show_alert=True)
                return
            context.user_data["awaiting_license"] = True
            await q.edit_message_text(
                "کلید لایسنس را ارسال کنید.\n"
                "🔐 پیام حاوی کلید بلافاصله پس از پردازش از چت حذف می‌شود.\n"
                "برای انصراف /cancel را بفرستید.",
                reply_markup=back_kb("adm:license"),
            )
        elif data == "adm:license:off":
            from app.licensing import deactivate_license
            deactivate_license()
            await q.edit_message_text("لایسنس غیرفعال شد؛ ربات به نسخهٔ FREE بازگشت.", reply_markup=back_kb("adm:main"))
        elif data == "adm:payments":
            rows = db.query(Payment).filter(Payment.status == "pending").order_by(Payment.created_at.desc()).limit(10).all()
            kb = [[InlineKeyboardButton(f"#{p.id} {p.gateway} {p.amount:,.0f}", callback_data=f"adm:payment:{p.id}")] for p in rows]
            kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="adm:main")])
            await q.edit_message_text("پرداخت‌های در انتظار (کارت‌به‌کارت را انتخاب کنید):", reply_markup=InlineKeyboardMarkup(kb))
        elif data.startswith("adm:payment:"):
            pid = int(data.split(":")[-1])
            p = db.get(Payment, pid)
            if not p: await q.edit_message_text("پرداخت پیدا نشد", reply_markup=back_kb("adm:payments")); return
            context.user_data["review_payment_id"] = pid
            await q.edit_message_text(f"پرداخت #{p.id}\nکاربر: {p.user_id}\nمبلغ: {p.amount:,.0f}\nروش: {p.gateway}\n\nبرای تایید/رد از دکمه‌ها استفاده کنید.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ تایید و ساخت سرویس", callback_data=f"adm:approve:{pid}"), InlineKeyboardButton("❌ رد", callback_data=f"adm:reject:{pid}")],[InlineKeyboardButton("🔙", callback_data="adm:payments")]]))
        elif data.startswith("adm:reject:"):
            from datetime import datetime, timezone
            p = db.get(Payment, int(data.split(":")[-1]))
            if p and p.status in ("pending", "awaiting_review"):
                p.status = "failed"
                extra = dict(p.extra or {})
                extra["reviewed_by"] = q.from_user.id
                extra["reviewed_at"] = datetime.now(timezone.utc).isoformat()
                p.extra = extra
                uid = p.user_id
                db.commit()
                try:
                    await context.bot.send_message(uid, f"❌ پرداخت #{p.id} شما پس از بررسی تأیید نشد. در صورت واریز وجه، رسید را برای پشتیبانی ارسال کنید.")
                except Exception:
                    pass
            await q.edit_message_text("پرداخت رد شد و به کاربر اطلاع داده شد.", reply_markup=back_kb("adm:payments"))
        elif data.startswith("adm:approve:"):
            from app.services.sales import confirm_payment
            from app.handlers.user import notify_settled_payment
            pid = int(data.split(":")[-1])
            settle = confirm_payment(pid, reviewed_by=q.from_user.id)
            if settle.changed:
                context.application.create_task(notify_settled_payment(context.bot, pid, settle))
                await q.edit_message_text("پرداخت تأیید شد و فرآیند تحویل آغاز شد ✅", reply_markup=back_kb("adm:payments"))
            else:
                await q.edit_message_text(f"تأیید انجام نشد: {settle.message}", reply_markup=back_kb("adm:payments"))
        else:
            await q.edit_message_text("این بخش هنوز آماده نشده است.", reply_markup=back_kb("adm:main"))
    finally:
        db.close()

async def _deliver(context, uid, plan_id):
    from app.handlers.user import _deliver as deliver
    await deliver(context, uid, plan_id)

async def _safe_delete_message(message) -> bool:
    try:
        await message.delete()
        return True
    except Exception:
        return False


SENSITIVE_COMMANDS = {"/addpanel", "/setgateway", "/addcard"}


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin-only operational commands for configuring first release without DB shell access.

    /addplan <name>|<price_toman>|<days>|<traffic_gb>|<protocol>
    /addpanel <name>|<type>|<base_url>|<username>|<password>|<api_token>
    /mapplan <plan_id>|<panel_id>|<inbound_ids_csv_or_dash>
    /addcard <card_number>|<owner_name>|<bank_name>
    /testpanel <panel_id>
    /setgateway <setting_key>|<value>
    """
    if not is_admin(update.effective_user.id):
        return
    text = update.message.text or ""
    command = text.split(maxsplit=1)[0].split("@")[0] if text else ""
    _, _, raw = text.partition(" ")

    if command == "/cancel":
        context.user_data.clear()
        await update.message.reply_text("عملیات لغو شد.")
        return

    if command in SENSITIVE_COMMANDS:
        # Delete credentials from chat history immediately before doing anything else.
        await _safe_delete_message(update.message)
        if update.effective_chat.type != "private":
            await update.effective_user.send_message(
                "⚠️ پیام حاوی اطلاعات حساس حذف شد. دستورهای مربوط به رمز/توکن پنل و درگاه "
                "فقط باید در پیوی همین ربات ارسال شوند، نه در گروه."
            )
            return
    try:
        if command == "/adminhelp":
            await update.message.reply_text(
                "دستورهای مدیریت:\\n"
                "/addplan نام|قیمت_تومان|روز|حجم_GB|پروتکل\\n"
                "/addpanel نام|نوع(marzban/xui)|URL|یوزر|پسورد|توکن\\n"
                "/mapplan شناسه_پلن|شناسه_پنل|inboundها_با_کاما_یا_-\\n"
                "/addcard شماره|نام_دارنده|بانک\\n"
                "/testpanel شناسه_پنل\\n"
                "/setgateway setting_key|value"
            )
            return
        db = SessionLocal()
        try:
            if command == "/addplan":
                from app.licensing import get_edition, Edition
                if get_edition() != Edition.VIP and db.query(Plan).count() >= 5:
                    await update.message.reply_text("نسخه رایگان حداکثر ۵ پلن دارد؛ برای پلن‌های بیشتر VIP را فعال کنید.")
                    return
                p = raw.split("|")
                if len(p) != 5: raise ValueError("فرمت نادرست")
                obj = Plan(name=p[0].strip(), price=float(p[1]), days=int(p[2]), traffic_gb=float(p[3]), protocol=p[4].strip().lower(), is_active=True)
                db.add(obj); db.commit(); db.refresh(obj)
                await update.message.reply_text(f"پلن ساخته شد. شناسه: {obj.id}")
            elif command == "/addpanel":
                p = raw.split("|")
                if len(p) != 6: raise ValueError("فرمت نادرست")
                obj = Panel(name=p[0].strip(), panel_type=p[1].strip().lower(), base_url=p[2].strip(), username=p[3].strip() or None, password=p[4].strip() or None, api_token=p[5].strip() or None, is_active=True)
                db.add(obj); db.commit(); db.refresh(obj)
                await update.message.reply_text(f"پنل ثبت شد. شناسه: {obj.id}. ابتدا اتصال آن را تست کنید.")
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
                from app.database import PlanPanel
                p = raw.split("|")
                if len(p) != 3: raise ValueError("فرمت نادرست")
                inbound = None if p[2].strip() == "-" else [x.strip() for x in p[2].split(",") if x.strip()]
                row = PlanPanel(plan_id=int(p[0]), panel_id=int(p[1]), inbound_ids=inbound)
                db.add(row); db.commit()
                await update.message.reply_text("نگاشت پلن به پنل ذخیره شد.")
            elif command == "/addcard":
                from app.database import Card
                p = raw.split("|")
                if len(p) != 3: raise ValueError("فرمت نادرست")
                db.add(Card(card_number=p[0].strip(), owner_name=p[1].strip(), bank_name=p[2].strip(), is_active=True)); db.commit()
                await update.message.reply_text("کارت پرداخت ثبت شد.")
            elif command == "/setgateway":
                from app.database import set_setting
                p = raw.split("|", 1)
                if len(p) != 2: raise ValueError("فرمت نادرست (کلید|مقدار)")
                set_setting(p[0].strip(), p[1].strip())
                await update.message.reply_text(f"تنظیم `{p[0].strip()}` ذخیره شد. (پیام حاوی مقدار حذف شد)", parse_mode="Markdown")
            else:
                await update.message.reply_text("دستور ناشناخته است. /adminhelp")
        finally:
            db.close()
    except ValueError as exc:
        await update.message.reply_text(f"خطای فرمت: {redact(exc)}. راهنما: /adminhelp")
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("Admin command %s failed", command)
        await update.message.reply_text("❌ خطا در پردازش دستور مدیریتی. جزئیات در لاگ سرور ثبت شد. راهنما: /adminhelp")


async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle admin text input. Returns True if the message was consumed."""
    if not is_admin(update.effective_user.id):
        return False
    text = (update.message.text or "").strip()
    is_license_input = context.user_data.pop("awaiting_license", False) or text.startswith(("TNT1.", "TNT-"))
    if is_license_input:
        if update.effective_chat.type != "private":
            await _safe_delete_message(update.message)
            await update.effective_user.send_message("⚠️ کلید لایسنس را فقط در پیوی ربات ارسال کنید. پیام گروه حذف شد.")
            return True
        await _safe_delete_message(update.message)
        ok, msg = activate_license(text)
        await context.bot.send_message(update.effective_chat.id, msg, parse_mode="HTML" if "<code>" in msg else None)
        return True
    return False
