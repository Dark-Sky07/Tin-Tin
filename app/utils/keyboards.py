"""
TinTin VPN Bot - Inline Keyboards
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.utils.texts import format_toman


def main_menu_kb(is_admin: bool = False) -> InlineKeyboardMarkup:
    kb = [
        [InlineKeyboardButton("🛒 خرید سرویس", callback_data="buy:list")],
        [InlineKeyboardButton("📂 سرویس‌های من", callback_data="cfg:list")],
        [InlineKeyboardButton("👛 کیف پول", callback_data="wallet:main")],
        [InlineKeyboardButton("👥 زیرمجموعه‌گیری", callback_data="ref:main")],
        [InlineKeyboardButton("🎧 پشتیبانی", callback_data="sup:main")],
    ]
    if is_admin:
        kb.append([InlineKeyboardButton("⚙️ پنل مدیریت", callback_data="adm:main")])
    return InlineKeyboardMarkup(kb)


def plans_kb(plans: list) -> InlineKeyboardMarkup:
    kb = []
    for p in plans:
        label = f"{p.name} — {format_toman(p.price)}"
        kb.append([InlineKeyboardButton(label, callback_data=f"buy:detail:{p.id}")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="menu:main")])
    return InlineKeyboardMarkup(kb)


def plan_detail_kb(plan_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 پرداخت و خرید", callback_data=f"buy:pay:{plan_id}")],
        [InlineKeyboardButton("🔙 لیست پلن‌ها", callback_data="buy:list")],
    ])


def pay_methods_kb(plan_id: int, methods: list[str]) -> InlineKeyboardMarkup:
    """methods: list of gateway names"""
    labels = {
        "zarinpal": "💳 زرین‌پال",
        "payir": "💳 پی‌یر",
        "nextpay": "💳 نکست‌پی",
        "idpay": "💳 آیدی‌پی",
        "zibal": "💳 زیبال",
        "payping": "💳 پی‌پینگ",
        "card_simple": "🏦 کارت‌به‌کارت",
        "card_rotating": "🏦 کارت‌به‌کارت چرخشی",
        "crypto_manual": "₮ USDT دستی",
        "nowpayments": "₮ NowPayments",
        "plisio": "₮ Plisio",
        "balance": "👛 کیف پول",
    }
    kb = []
    for m in methods:
        kb.append([InlineKeyboardButton(labels.get(m, m), callback_data=f"buy:gw:{plan_id}:{m}")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data=f"buy:detail:{plan_id}")])
    return InlineKeyboardMarkup(kb)


def wallet_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 شارژ کیف پول", callback_data="wallet:charge")],
        [InlineKeyboardButton("📜 تراکنش‌ها", callback_data="wallet:tx")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="menu:main")],
    ])


def charge_amounts_kb() -> InlineKeyboardMarkup:
    amounts = [10000, 20000, 50000, 100000, 200000, 500000]
    kb = []
    row = []
    for a in amounts:
        row.append(InlineKeyboardButton(f"{a:,}", callback_data=f"wallet:amt:{a}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton("✏️ مبلغ دلخواه", callback_data="wallet:custom")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="wallet:main")])
    return InlineKeyboardMarkup(kb)


def admin_kb(edition: str = "FREE") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار", callback_data="adm:stats")],
        [InlineKeyboardButton("🖥 پنل‌ها", callback_data="adm:panels")],
        [InlineKeyboardButton("📦 پلن‌ها", callback_data="adm:plans")],
        [InlineKeyboardButton("💳 درگاه‌ها و کارت‌ها", callback_data="adm:payments")],
        [InlineKeyboardButton("👥 کاربران", callback_data="adm:users")],
        [InlineKeyboardButton("📣 برادکست", callback_data="adm:broadcast")],
        [InlineKeyboardButton("🎟 تیکت‌ها", callback_data="adm:tickets")],
        [InlineKeyboardButton("🔑 لایسنس", callback_data="adm:license")],
        [InlineKeyboardButton("⚙️ تنظیمات", callback_data="adm:settings")],
        [InlineKeyboardButton(f"نسخه: {edition}", callback_data="adm:license")],
        [InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu:main")],
    ])


def back_kb(target: str = "menu:main", label: str = "🔙 بازگشت") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=target)]])
