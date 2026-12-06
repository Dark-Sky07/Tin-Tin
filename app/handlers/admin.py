"""Minimal admin console for status, plans, panel registration and receipt review."""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from app.database import SessionLocal, Plan, Panel, Payment, User, UserConfig
from app.licensing import get_edition, activate_license, get_license_info
from app.utils.helpers import is_admin
from app.utils.keyboards import admin_kb, back_kb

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
            info = get_license_info()
            await q.edit_message_text(f"نسخه فعلی: {info['edition']}\nانقضا: {info.get('expire_at') or '—'}\n\nبرای فعال‌سازی کلید را به صورت پیام برای بات ارسال کنید.", reply_markup=back_kb("adm:main"))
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
            p = db.get(Payment, int(data.split(":")[-1]))
            if p and p.status == "pending": p.status = "failed"; db.commit()
            await q.edit_message_text("پرداخت رد شد.", reply_markup=back_kb("adm:payments"))
        elif data.startswith("adm:approve:"):
            pid = int(data.split(":")[-1]); p = db.get(Payment, pid)
            if not p or p.status != "pending": await q.edit_message_text("پرداخت معتبر/درانتظار نیست.", reply_markup=back_kb("adm:payments")); return
            p.status = "paid"; p.paid_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc); extra = p.extra or {}; uid = p.user_id; plan_id = extra.get("plan_id"); db.commit()
            context.application.create_task(_deliver(context, uid, plan_id))
            await q.edit_message_text("پرداخت تایید شد و ساخت سرویس آغاز شد ✅", reply_markup=back_kb("adm:payments"))
        else:
            await q.edit_message_text("این بخش هنوز آماده نشده است.", reply_markup=back_kb("adm:main"))
    finally:
        db.close()

async def _deliver(context, uid, plan_id):
    from app.handlers.user import _deliver as deliver
    await deliver(context, uid, plan_id)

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
        await update.message.reply_text("دسترسی ندارید.")
        return
    text = update.message.text or ""
    command, _, raw = text.partition(" ")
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
                if len(p) != 2: raise ValueError("فرمت نادرست")
                set_setting(p[0].strip(), p[1].strip())
                await update.message.reply_text("تنظیم ذخیره شد.")
            else:
                await update.message.reply_text("دستور ناشناخته است. /adminhelp")
        finally:
            db.close()
    except Exception as exc:
        await update.message.reply_text(f"خطا: {exc}. راهنما: /adminhelp")


async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id): return
    text = (update.message.text or "").strip()
    if text.startswith("TNT-"):
        ok, msg = activate_license(text)
        await update.message.reply_text(msg)
