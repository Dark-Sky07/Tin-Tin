"""Customer Telegram flows: menu, plan browsing, checkout, wallet, configs."""
import logging
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from app.database import Payment, Plan, SessionLocal, User, UserConfig, get_or_create_user
from app.licensing import Edition, get_edition
from app.payments.manager import get_gateway
from app.payments.base import PaymentRequest
from app.services.sales import active_plans, confirm_payment, create_pending_payment, get_plan, methods_for_user, purchase_plan
from app.utils.helpers import is_admin
from app.utils.keyboards import main_menu_kb, plans_kb, plan_detail_kb, pay_methods_kb, wallet_kb, back_kb
from app.utils.texts import welcome_text, plan_card, format_toman, delivery_text

log = logging.getLogger(__name__)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    get_or_create_user(tg.id, tg.username, tg.first_name)
    if context.args and context.args[0].startswith("ref_"):
        _set_referral(tg.id, context.args[0][4:])
    await update.message.reply_text(welcome_text(), reply_markup=main_menu_kb(is_admin(tg.id)), parse_mode="HTML")


def _set_referral(user_id: int, code: str):
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.telegram_id == user_id).first()
        ref = db.query(User).filter(User.referral_code == code).first()
        if user and ref and user.telegram_id != ref.telegram_id and not user.referred_by:
            user.referred_by = ref.telegram_id
            db.commit()
    finally:
        db.close()

async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    uid = q.from_user.id
    if data == "menu:main":
        await q.edit_message_text(welcome_text(), reply_markup=main_menu_kb(is_admin(uid)), parse_mode="HTML")
    elif data == "buy:list":
        plans = active_plans()
        if not plans:
            await q.edit_message_text("فعلاً پلنی برای فروش تعریف نشده است.", reply_markup=back_kb())
        else:
            await q.edit_message_text("🛒 پلن موردنظر را انتخاب کنید:", reply_markup=plans_kb(plans))
    elif data.startswith("buy:detail:"):
        plan = get_plan(int(data.rsplit(":", 1)[1]))
        if not plan:
            await q.edit_message_text("پلن پیدا نشد.", reply_markup=back_kb("buy:list"))
        else:
            await q.edit_message_text(plan_card(plan), reply_markup=plan_detail_kb(plan.id), parse_mode="HTML")
    elif data.startswith("buy:pay:"):
        plan_id = int(data.rsplit(":", 1)[1])
        await q.edit_message_text("روش پرداخت را انتخاب کنید:", reply_markup=pay_methods_kb(plan_id, methods_for_user(get_edition() == Edition.VIP)))
    elif data.startswith("buy:gw:"):
        await checkout(update, context, data)
    elif data.startswith("pay:check:"):
        await check_online_payment(update, context, int(data.split(":")[-1]))
    elif data == "cfg:list":
        await show_configs(update)
    elif data == "wallet:main":
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == uid).first()
            balance = user.balance if user else 0
        finally:
            db.close()
        await q.edit_message_text(f"👛 موجودی کیف پول: <b>{format_toman(balance)}</b>", reply_markup=wallet_kb(), parse_mode="HTML")
    elif data == "wallet:charge":
        await q.edit_message_text("برای شارژ کیف پول، خرید یک پلن را انتخاب کنید یا با پشتیبانی تماس بگیرید.", reply_markup=back_kb("wallet:main"))
    elif data == "ref:main":
        if get_edition() != Edition.VIP:
            from app.licensing import require_vip
            await q.edit_message_text(require_vip("زیرمجموعه‌گیری"), reply_markup=back_kb())
            return
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == uid).first()
            code = user.referral_code if user else ""
        finally:
            db.close()
        me = await context.bot.get_me()
        await q.edit_message_text(f"👥 لینک دعوت شما:\nhttps://t.me/{me.username}?start=ref_{code}", reply_markup=back_kb())
    elif data == "sup:main":
        from app.database import get_setting
        support = get_setting("support_username", "support").lstrip("@")
        await q.edit_message_text(f"🎧 برای پشتیبانی پیام دهید: @{support}", reply_markup=back_kb())
    else:
        await q.answer("این بخش هنوز آماده نشده است.", show_alert=True)

async def checkout(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    _, _, plan_id_s, gateway_name = data.split(":", 3)
    plan_id = int(plan_id_s)
    plan = get_plan(plan_id)
    if not plan:
        await q.edit_message_text("پلن پیدا نشد.", reply_markup=back_kb("buy:list")); return
    gateway = get_gateway(gateway_name)
    if not gateway:
        await q.edit_message_text("این روش پرداخت در دسترس نیست.", reply_markup=back_kb(f"buy:pay:{plan_id}")); return
    amount = float(plan.price)
    if gateway_name == "balance":
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == q.from_user.id).first()
            if not user or user.balance < amount:
                await q.edit_message_text("موجودی کیف پول کافی نیست.", reply_markup=back_kb("wallet:main")); return
        finally:
            db.close()
    extra = {"plan_id": plan_id}
    payment_id = create_pending_payment(q.from_user.id, gateway_name, amount, extra)
    response = await gateway.create_payment(PaymentRequest(amount=int(amount), user_id=q.from_user.id, description=f"خرید {plan.name}", extra={"plan_id": plan_id}))
    if not response.success:
        await q.edit_message_text(f"ایجاد پرداخت ناموفق بود: {response.message}", reply_markup=back_kb(f"buy:pay:{plan_id}")); return
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        p.authority = response.authority
        p.card_number = (response.extra or {}).get("card_number")
        p.extra = {**extra, **(response.extra or {})}
        db.commit()
    finally:
        db.close()
    if gateway_name in ("card_simple", "card_rotating", "crypto_manual"):
        extra_text = response.extra or {}
        crypto_amount = f"\nمبلغ دقیق: <b>{extra_text.get('usdt_amount')} USDT (شبکه TRC20)</b>" if gateway_name == "crypto_manual" else ""
        msg = (f"مبلغ: <b>{format_toman(amount)}</b>{crypto_amount}\n"
               f"شماره کارت/آدرس: <code>{response.payment_url}</code>\n"
               f"به نام: {extra_text.get('owner', '')}\n\n"
               "پس از پرداخت، رسید را برای پشتیبانی ارسال کنید.")
        await q.edit_message_text(msg, reply_markup=back_kb(), parse_mode="HTML")
    elif gateway_name == "balance":
        changed, user_id, paid_plan = confirm_payment(payment_id)
        if not changed:
            await q.edit_message_text("پرداخت کیف پول انجام نشد.", reply_markup=back_kb()); return
        await _deliver(context, user_id, paid_plan)
        await q.edit_message_text("پرداخت از کیف پول ثبت شد ✅")
    else:
        await q.edit_message_text(
            f"برای پرداخت روی دکمه زیر بزنید.\nمبلغ: {format_toman(amount)}\nپس از پرداخت وضعیت را بررسی کنید.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("پرداخت آنلاین", url=response.payment_url)],
                [InlineKeyboardButton("✅ بررسی پرداخت", callback_data=f"pay:check:{payment_id}")],
                [InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu:main")],
            ]),
        )

async def check_online_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, payment_id: int):
    q = update.callback_query
    db = SessionLocal()
    try:
        payment = db.get(Payment, payment_id)
        if not payment or payment.user_id != q.from_user.id:
            await q.answer("پرداخت پیدا نشد", show_alert=True)
            return
        if payment.status == "paid":
            await q.answer("این پرداخت قبلاً ثبت شده است", show_alert=True)
            return
        if payment.gateway in ("card_simple", "card_rotating", "crypto_manual"):
            await q.answer("رسید در انتظار بررسی مدیر است", show_alert=True)
            return
        gateway_name, authority, amount = payment.gateway, payment.authority, int(payment.amount)
    finally:
        db.close()
    gateway = get_gateway(gateway_name)
    if not gateway or not authority:
        await q.answer("اطلاعات پرداخت ناقص است", show_alert=True)
        return
    verified = await gateway.verify_payment(authority, amount, order_id=str(payment_id))
    if not verified.success:
        await q.answer("پرداخت هنوز تایید نشده است: " + verified.message[:150], show_alert=True)
        return
    changed, user_id, plan_id = confirm_payment(payment_id, verified.ref_number or "")
    if changed and plan_id:
        await _deliver(context, user_id, plan_id)
    elif changed:
        await q.message.reply_text("پرداخت کیف پول با موفقیت ثبت شد.")
    await q.answer("پرداخت تایید و ثبت شد ✅" if changed else "این پرداخت قبلاً پردازش شده است", show_alert=True)

async def _deliver(context, user_id: int, plan_id: int):
    if not user_id or not plan_id: return
    ok, message, config = await purchase_plan(user_id, plan_id)
    if ok and config:
        await context.bot.send_message(user_id, delivery_text(config), parse_mode="HTML")
    elif not ok:
        await context.bot.send_message(user_id, f"پرداخت ثبت شد، اما ساخت سرویس با خطا مواجه شد: {message}\nلطفاً با پشتیبانی تماس بگیرید.")

async def show_configs(update: Update):
    q = update.callback_query
    db = SessionLocal()
    try:
        rows = db.query(UserConfig).filter(UserConfig.user_id == q.from_user.id).order_by(UserConfig.created_at.desc()).limit(20).all()
        if not rows:
            text = "هنوز سرویسی ندارید."
        else:
            blocks = []
            for c in rows:
                state = "فعال" if c.status == "active" else c.status
                blocks.append(f"📦 <b>{c.plan_name or 'سرویس'}</b> — {state}\n👤 <code>{c.panel_username}</code>" + (f"\n🔗 <code>{c.subscription_url}</code>" if c.subscription_url else ""))
            text = "\n\n".join(blocks)
    finally:
        db.close()
    await q.edit_message_text(text, reply_markup=back_kb(), parse_mode="HTML")
