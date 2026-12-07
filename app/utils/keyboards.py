"""
TinTin VPN Bot - Inline Keyboards
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.utils.texts import format_toman

GATEWAY_LABELS = {
    "zarinpal": "💳 زرین‌پال",
    "payir": "💳 Pay.ir",
    "nextpay": "💳 نکست‌پی",
    "idpay": "💳 آیدی‌پی",
    "zibal": "💳 زیبال",
    "payping": "💳 پی‌پینگ",
    "card_simple": "🏦 کارت‌به‌کارت",
    "card_rotating": "🏦 کارت‌به‌کارت چرخشی",
    "crypto_manual": "₮ USDT دستی (TRC20)",
    "nowpayments": "₮ NowPayments",
    "plisio": "₮ Plisio",
    "balance": "👛 کیف پول",
}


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


def plans_kb(plans: list, prefix: str = "buy:detail", back: str = "menu:main") -> InlineKeyboardMarkup:
    kb = []
    for p in plans:
        price = float(p.price or 0)
        if getattr(p, "discount_percent", 0):
            price = price - int(round(price * float(p.discount_percent) / 100.0))
        label = f"{p.name} — {format_toman(price)}"
        kb.append([InlineKeyboardButton(label[:60], callback_data=f"{prefix}:{p.id}")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data=back)])
    return InlineKeyboardMarkup(kb)


def plan_detail_kb(plan_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 پرداخت و خرید", callback_data=f"buy:pay:{plan_id}")],
        [InlineKeyboardButton("🎟 کد تخفیف", callback_data=f"buy:disc:{plan_id}")],
        [InlineKeyboardButton("🔙 لیست پلن‌ها", callback_data="buy:list")],
    ])


def pay_methods_kb(
    methods: list[str],
    make_cb,
    back_cb: str,
    extra_rows: list[list[InlineKeyboardButton]] | None = None,
) -> InlineKeyboardMarkup:
    kb = []
    for m in methods:
        kb.append([InlineKeyboardButton(GATEWAY_LABELS.get(m, m), callback_data=make_cb(m))])
    if extra_rows:
        kb.extend(extra_rows)
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data=back_cb)])
    return InlineKeyboardMarkup(kb)


def wallet_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 شارژ کیف پول", callback_data="wallet:charge")],
        [InlineKeyboardButton("📜 تراکنش‌ها", callback_data="wallet:tx:0")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="menu:main")],
    ])


def charge_amounts_kb() -> InlineKeyboardMarkup:
    amounts = [20000, 50000, 100000, 200000, 500000, 1000000]
    kb = []
    row = []
    for a in amounts:
        row.append(InlineKeyboardButton(f"{a:,} تومان", callback_data=f"wallet:amt:{a}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton("✏️ مبلغ دلخواه", callback_data="wallet:custom")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="wallet:main")])
    return InlineKeyboardMarkup(kb)


def config_list_kb(configs: list) -> InlineKeyboardMarkup:
    kb = []
    status_emoji = {"active": "🟢", "on_hold": "⏸", "expired": "🔴", "limited": "🟠", "disabled": "⚫️"}
    for c in configs:
        em = status_emoji.get(c.status, "⚪️")
        kb.append([InlineKeyboardButton(f"{em} {c.plan_name or 'سرویس'} | {c.panel_username}", callback_data=f"cfg:view:{c.id}")])
    kb.append([InlineKeyboardButton("🔙 بازگشت", callback_data="menu:main")])
    return InlineKeyboardMarkup(kb)


def config_manage_kb(cfg_id: int, auto_renew: bool = False, can_renew: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🔗 لینک و QR سابسکریپشن", callback_data=f"cfg:sub:{cfg_id}")],
        [InlineKeyboardButton("📋 همه کانفیگ‌ها", callback_data=f"cfg:links:{cfg_id}")],
        [InlineKeyboardButton("🔄 بروزرسانی مصرف", callback_data=f"cfg:sync:{cfg_id}")],
    ]
    if can_renew:
        rows.append([InlineKeyboardButton("♻️ تمدید سرویس", callback_data=f"cfg:renew:{cfg_id}")])
        rows.append([InlineKeyboardButton(
            f"🤖 تمدید خودکار از کیف پول: {'روشن ✅' if auto_renew else 'خاموش ❌'}",
            callback_data=f"cfg:autorenew:{cfg_id}",
        )])
    rows.append([InlineKeyboardButton("🔐 صدور لینک جدید (ابطال لینک قبلی)", callback_data=f"cfg:revoke:{cfg_id}")])
    rows.append([InlineKeyboardButton("🔙 سرویس‌های من", callback_data="cfg:list")])
    return InlineKeyboardMarkup(rows)


def support_kb(tickets: list | None = None, vip: bool = True) -> InlineKeyboardMarkup:
    rows = []
    if vip:
        rows.append([InlineKeyboardButton("➕ ایجاد تیکت جدید", callback_data="sup:new")])
        for t in (tickets or [])[:8]:
            em = {"open": "🟡", "answered": "🟢", "closed": "⚫️"}.get(t.status, "⚪️")
            rows.append([InlineKeyboardButton(f"{em} #{t.id} {(t.subject or '')[:32]}", callback_data=f"sup:view:{t.id}")])
    rows.append([InlineKeyboardButton("📜 قوانین، حریم خصوصی و بازپرداخت", callback_data="page:policy")])
    rows.append([InlineKeyboardButton("🔙 بازگشت", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def admin_kb(edition: str = "FREE", pending_receipts: int = 0, open_tickets: int = 0, failed_orders: int = 0) -> InlineKeyboardMarkup:
    pay_badge = f" ({pending_receipts})" if pending_receipts else ""
    tkt_badge = f" ({open_tickets})" if open_tickets else ""
    ord_badge = f" ({failed_orders})" if failed_orders else ""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار و گزارش‌ها", callback_data="adm:stats")],
        [
            InlineKeyboardButton(f"🧾 پرداخت‌ها{pay_badge}", callback_data="adm:payments"),
            InlineKeyboardButton(f"📦 سفارش‌های خطا{ord_badge}", callback_data="adm:orders"),
        ],
        [
            InlineKeyboardButton("🖥 پنل‌ها", callback_data="adm:panels"),
            InlineKeyboardButton("📦 پلن‌ها", callback_data="adm:plans"),
        ],
        [InlineKeyboardButton("💳 درگاه‌ها و کارت‌ها", callback_data="adm:gateways")],
        [
            InlineKeyboardButton("🎟 کدهای تخفیف", callback_data="adm:discounts"),
            InlineKeyboardButton("👥 کاربران", callback_data="adm:users:0"),
        ],
        [
            InlineKeyboardButton("📣 برادکست", callback_data="adm:broadcast"),
            InlineKeyboardButton(f"🎟 تیکت‌ها{tkt_badge}", callback_data="adm:tickets"),
        ],
        [
            InlineKeyboardButton("🔑 لایسنس", callback_data="adm:license"),
            InlineKeyboardButton("⚙️ تنظیمات", callback_data="adm:settings"),
        ],
        [InlineKeyboardButton("🩺 سلامت و عیب‌یابی سیستم", callback_data="adm:health")],
        [InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu:main")],
    ])


def back_kb(target: str = "menu:main", label: str = "🔙 بازگشت") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=target)]])
