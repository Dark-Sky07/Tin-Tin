"""
TinTin VPN Bot - Persian Texts (UI Strings)
"""
import html
import re

from app.database import get_setting


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


def welcome_text() -> str:
    custom = get_setting("welcome_text", "")
    if custom:
        return custom
    return (
        "👋 سلام! به ربات فروش فیلترشکن TinTin خوش آمدید\n\n"
        "اینجا می‌تونید سریع و خودکار سرویس بخرید و تحویل بگیرید.\n"
        "از منوی پایین انتخاب کنید 👇"
    )


def format_toman(amount: float) -> str:
    try:
        return f"{int(amount):,} تومان"
    except Exception:
        return f"{amount} تومان"


def format_traffic(gb: float) -> str:
    if not gb or gb <= 0:
        return "نامحدود"
    if gb >= 1024:
        return f"{gb/1024:.1f} ترابایت"
    return f"{gb:g} گیگابایت"


def format_days(days: int) -> str:
    if not days or days <= 0:
        return "نامحدود"
    if days >= 365:
        return f"{days//365} سال"
    if days >= 30:
        return f"{days//30} ماه ({days} روز)"
    return f"{days} روز"


def plan_card(plan) -> str:
    discount = ""
    if getattr(plan, "discount_percent", 0):
        discount = f"\n🎁 تخفیف: {plan.discount_percent:g}%"
    return (
        f"📦 <b>{esc(plan.name)}</b>\n"
        f"📶 حجم: {format_traffic(plan.traffic_gb)}\n"
        f"⏳ مدت: {format_days(plan.days)}\n"
        f"💰 قیمت: {format_toman(plan.price)}{discount}"
    )


def delivery_text(config) -> str:
    """Text sent to user after successful purchase (all dynamic values HTML-escaped)."""
    lines = [
        "🎉 <b>سرویس شما با موفقیت ساخته شد!</b>",
        "",
        f"📦 پلن: <b>{esc(config.plan_name or 'سرویس')}</b>",
        f"👤 نام کاربری: <code>{esc(config.panel_username)}</code>",
        f"📶 حجم: {format_traffic(config.traffic_gb)}",
        f"⏳ انقضا: {config.expire_at.strftime('%Y-%m-%d %H:%M') if config.expire_at else 'نامحدود'}",
        "",
    ]
    if config.subscription_url:
        lines += ["🔗 <b>لینک سابسکریپشن:</b>", f"<code>{esc(config.subscription_url)}</code>", ""]
    if config.config_links:
        lines.append("📋 <b>لینک‌های اتصال:</b>")
        for link in config.config_links[:5]:
            lines.append(f"<code>{esc(link)}</code>")
        lines.append("")
    lines += [
        "📱 لینک سابسکریپشن را در اپلیکیشن (Hiddify / v2rayNG / Streisand) وارد کنید.",
        "برای تمدید از بخش «سرویس‌های من» اقدام کنید.",
    ]
    return "\n".join(lines)


# Callback data prefixes
CB = {
    "main_menu": "menu:main",
    "buy": "buy:list",
    "my_configs": "cfg:list",
    "wallet": "wallet:main",
    "charge": "wallet:charge",
    "referral": "ref:main",
    "support": "sup:main",
    "admin": "adm:main",
}
