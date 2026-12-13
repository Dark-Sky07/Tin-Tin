<!--
  ┌──────────────────────────────────────────────────────────────────┐
  │  جایگاه لوگو — وقتی فایل لوگو را فرستادید:                        │
  │  1) فایل را در docs/branding/logo.png (یا .svg) ذخیره کنید       │
  │  2) خط <img> زیر را از حالت کامنت خارج کنید و کامنت را پاک کنید  │
  └──────────────────────────────────────────────────────────────────┘
-->
<!-- <p align="center"><img src="docs/branding/logo.png" alt="TinTin VPN Bot" width="150"></p> -->

<h1 align="center">TinTin VPN Bot</h1>

<p align="center"><sub>v1.4.1</sub></p>

<p align="center">
  <b>فروشگاه VPN تلگرامیِ خودمیزبان — پرداخت، ساخت سرویس و تحویل، همه خودکار.</b><br>
  <sub>Self-hosted Telegram VPN store with verified payments, idempotent provisioning and one-tap delivery.</sub><br>
  <sub>🆕 <b>پنل مدیریت وب</b> — مدیریت کامل از مرورگر، امن و راست‌به‌چپ</sub>
</p>

<p align="center">
  <a href="https://github.com/Dark-Sky07/Tin-Tin/releases/latest"><img alt="release" src="https://img.shields.io/github/v/release/Dark-Sky07/Tin-Tin?style=for-the-badge&color=2ea44f&label=release"></a>
  <a href="https://github.com/Dark-Sky07/Tin-Tin/actions/workflows/ci.yml"><img alt="ci" src="https://img.shields.io/github/actions/workflow/status/Dark-Sky07/Tin-Tin/ci.yml?branch=main&style=for-the-badge&label=tests&color=brightgreen"></a>
  <a href="https://github.com/Dark-Sky07/Tin-Tin/actions/workflows/security.yml"><img alt="security" src="https://img.shields.io/github/actions/workflow/status/Dark-Sky07/Tin-Tin/security.yml?branch=main&style=for-the-badge&label=security&color=blue"></a>
  <img alt="python" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img alt="tests" src="https://img.shields.io/badge/tests-207%20passing-brightgreen?style=for-the-badge">
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/badge/license-proprietary-red?style=for-the-badge"></a>
</p>

<p align="center">
  <a href="#quickstart">🚀 شروع سریع</a> ·
  <a href="#features">✨ امکانات</a> ·
  <a href="#webpanel">🌐 پنل وب</a> ·
  <a href="#admin">🛠 کنسول تلگرام</a> ·
  <a href="#panels">🖥 پنل‌ها</a> ·
  <a href="#gateways">💳 درگاه‌ها</a> ·
  <a href="#security">🔐 امنیت</a> ·
  <a href="#ops">🧰 استقرار و پایش</a> ·
  <a href="#faq">❓ پرسش‌ها</a>
</p>

---

<a id="why"></a>

## 💡 چرا TinTin؟

بیشتر ربات‌های فروش VPN روی «حالت خوش‌بینانه» ساخته می‌شوند: کاربر کلیک می‌کند، پنل جواب می‌دهد، سرویس ساخته می‌شود. TinTin برای **حالت‌های بد** ساخته شده است:

| سناریوی واقعی | رفتار TinTin |
|---|---|
| کاربر دو بار روی «پرداخت کردم» می‌زند یا درگاه وب‌هوک را تکرار می‌کند | تسویهٔ **اتمی** با گذار `pending → settling → paid` و ایندکس یکتای `(gateway, provider_ref)` — کیف پول یک‌بار شارژ می‌شود |
| پنل در لحظهٔ ساخت سرویس timeout می‌دهد | وضعیت «نامشخص» تلقی می‌شود، failover **متوقف** و در تلاش بعدی با `get_user` بازیابی می‌شود — سرویس تکراری ساخته نمی‌شود |
| ربات وسط ساخت سرویس کرش می‌کند | نه ساخت کاربر ذخیره شده بود نه سفارش → `provisioned_unsynced` + `panel_snapshot` و **زمان‌بند** آن را کامل می‌کند |
| کاربر رسید جعلی/تکراری می‌فرستد | تشخیص رسید تکراری با `file_unique_id` + هش مرجع؛ تأیید/رد فقط توسط مدیر و **با ثبت ممیزی** |
| لینک سابسکریپشن لو می‌رود | ابطال و صدور لینک جدید (VIP) بدون تغییر پلن |
| سرور عوض می‌شود | بکاپ رمزنگاری‌شدهٔ روزانه با `integrity_check` و بازیابی اتمی |
| نمی‌دانید چرا فروش کار نمی‌کند | `/diagnose` و `python -m app.tools.doctor` دقیقاً می‌گویند چه چیزی ناقص است |

---

<a id="features"></a>

## ✨ امکانات

<table>
<tr>
<td width="50%" valign="top">

**🛒 برای مشتری**
- خرید پلن با کیف پول، درگاه آنلاین یا رسید دستی
- کد تخفیف، لینک معرف، کیف پول با تاریخچه
- تحویل خودکار: لینک سابسکریپشن + **QR Code**
- مصرف/انقضا، لینک‌های اتصال، تمدید و **تمدید خودکار**
- تیکتینگ پشتیبانی، قوانین/حریم خصوصی/بازپرداخت

</td>
<td width="50%" valign="top">

**🛠 برای مدیر**
- کنسول کامل با آمار درآمد ۲۴ساعت/۷/۳۰ روز
- صف بررسی رسید با نمایش فایل و تأیید/رد مستند
- سفارش‌های خطا: تلاش مجدد یا عودت به کیف پول
- ویزارد افزودن پنل، نگاشت اینباند به پلن، تست اتصال
- کد تخفیف، کاربران، ارسال همگانی، تنظیمات، بکاپ، لایسنس
- **🩺 سلامت و عیب‌یابی سیستم**
- **🌐 پنل مدیریت وب** — همین کارها از مرورگر، با ورود امن و CSRF

</td>
</tr>
<tr>
<td valign="top">

**🧩 برای اپراتور**
- Docker Compose و systemd آماده
- Alembic: مهاجرت خودکار در استارت
- بکاپ رمزنگاری‌شدهٔ روزانه (نگهداری ۷ نسخه)
- Callback server داخلی + `/healthz`
- `doctor --json` برای مانیتورینگ و CI

</td>
<td valign="top">

**🔐 امنیت**
- لایسنس **fail-closed** با امضای Ed25519
- رمزنگاری Fernet برای اعتبارنامه‌ها در حالت سکون
- پاک‌سازی خودکار secretها از لاگ‌ها
- محدودسازی نرخ: ۶ درخواست / ۲ ثانیه برای هر کاربر
- گردش‌کار امنیتی: اسکن secret + `pip-audit` + CodeQL
- پنل وب: `scrypt` + سشن امضاشده + CSRF + قفل ضد حدس رمز

</td>
</tr>
</table>

---

<a id="how"></a>

## ⚙️ چرخهٔ یک خرید (چطور کار می‌کند)

```mermaid
flowchart LR
    U([👤 کاربر]) -->|پلن و درگاه| B[🤖 ربات]
    B --> G[💳 درگاه پرداخت]
    G -->|callback / IPN| W[🌐 Callback server]
    W -->|استعلام مستقیم از API| G
    W --> O{🧠 موتور سفارش}
    O -->|create user| P[🖥 پنل]
    P -->|config + sub link| O
    O -->|یک‌بار، اتمی| D([📦 تحویل: ساب + QR])
    S([⏱ زمان‌بند]) -.->|بازیابی سفارش‌های گیرکرده| O
    A([🛠 مدیر]) -.->|رسید دستی / تلاش مجدد| O
    A -.->|از پنل وب: تأیید / رد / عودت| O
```

- **بازگشت مرورگر هرگز مدرک پرداخت نیست.** تأیید فقط با استعلام مستقیم از API درگاه یا تأیید دستی مدیر انجام می‌شود.
- هر پرداخت یک `Order` با کلید idempotency `pay:<payment_id>` می‌سازد.
- تحویل یک `claim` اتمی است: حتی اگر چند مسیر هم‌زمان تلاش کنند، **فقط یک پیام** ارسال می‌شود.

<details>
<summary><b>ماشین حالت سفارش (برای توسعه‌دهنده‌ها)</b></summary>

```
pending_payment → provisioning → active
                      │
                      ├─ timeout پنل (وضعیت نامشخص) → همان پنل، تلاش بعدی
                      ├─ DB sync ناتمام               → provisioned_unsynced ─(زمان‌بند)→ active
                      ├─ شکست قطعی + compensation=wallet → refunded (عودت یک‌بار)
                      └─ شکست قطعی + compensation=manual → failed → (مدیر) retry | refund
```

</details>

---

<a id="quickstart"></a>

## 🚀 شروع سریع

### نصب خودکار با یک دستور (توصیه‌شده)

```bash
curl -fsSL https://raw.githubusercontent.com/Dark-Sky07/Tin-Tin/main/scripts/install.sh -o install.sh
sudo bash install.sh
```

نصب‌کننده خودش **همهٔ پیش‌نیازها را نصب می‌کند** (پایتون در صورت نیاز، venv، pip، بیلدتولز، sqlite، timezone)،
کاربر سرویس می‌سازد، کلید رمزنگاری و رمز بکاپ تولید می‌کند، `.env` را ویزاردی می‌پرسد، مهاجرت‌ها را اجرا می‌کند،
گزارش `doctor` می‌دهد و سرویس systemd را فعال می‌کند. توزیع‌های Debian/Ubuntu، RHEL/Fedora/Rocky/Alma، Arch و Alpine
شناسایی می‌شوند و در صورت قدیمی‌بودن پایتون، مخزن deadsnakes اضافه می‌شود.

```bash
sudo bash install.sh --docker              # استقرار با Docker Compose (نصب خودکار Docker)
sudo BOT_TOKEN=123:abc ADMIN_ID=42 bash install.sh -y --public-url https://bot.example.com
sudo bash install.sh --uninstall           # حذف سرویس (داده‌ها می‌مانند)
sudo bash install.sh --uninstall --purge   # حذف کامل
```

📘 راهنمای کامل گزینه‌ها، عیب‌یابی نصب و نکات امنیتی: [`docs/INSTALL.md`](docs/INSTALL.md)

### با Docker (دستی)

```bash
git clone https://github.com/Dark-Sky07/Tin-Tin.git && cd Tin-Tin
cp .env.example .env && $EDITOR .env      # BOT_TOKEN و ADMIN_ID الزامی‌اند
docker compose up -d --build
docker compose logs -f bot
```

### به‌صورت مستقیم

```bash
git clone https://github.com/Dark-Sky07/Tin-Tin.git && cd Tin-Tin
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && $EDITOR .env
python -m app.main
```

### روی سرور با systemd

```bash
sudo useradd -r -m -d /opt/tintin tintin
sudo rsync -a --exclude .git --exclude .venv ./ /opt/tintin/
sudo -u tintin python3 -m venv /opt/tintin/.venv
sudo -u tintin /opt/tintin/.venv/bin/pip install -r /opt/tintin/requirements.txt
sudo cp deploy/tintin-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now tintin-bot
journalctl -u tintin-bot -f
```

> **بعد از استقرار** در تلگرام `/adm` → ⚙️ تنظیمات → **🌐 پنل وب مدیریت** را روشن کنید و آدرس `https://<دامنه>/admin` را باز کنید.
> (پنل پیش‌فرض خاموش است؛ اولین بازدید صفحهٔ ساخت رمز را نشان می‌دهد.)
>
> **بعد از هر استقرار:** `python -m app.tools.doctor` را اجرا کنید. اگر خطای بازدارنده‌ای باشد (پنل بدون اعتبارنامه، نبود درگاه آماده، دیتابیس خراب)، با کد خروج `1` برمی‌گردد.

**پیش‌فرض‌ها:** SQLite در `./tintin.db`، مهاجرت خودکار (`AUTO_MIGRATE=1`)، پورت `8080` فقط برای callback درگاه‌های آنلاین.

<details>
<summary><b>متغیرهای اصلی محیطی</b></summary>

| گروه | کلیدها |
|---|---|
| ربات | `BOT_TOKEN`, `ADMIN_ID` / `ADMIN_IDS`, `BOT_NAME`, `SUPPORT_USERNAME`, `CHANNEL_USERNAME`, `CHANNEL_ID` |
| پایگاه داده | `DATABASE_URL`, `AUTO_MIGRATE` |
| امنیت | `SECRET_ENCRYPTION_KEY`, `SECRETS_DIR`, `BACKUP_PASSWORD` / `BACKUP_KEY` |
| لایسنس | `LICENSE_KEY`, `LICENSE_PUBLIC_KEY`, `LICENSE_SERVER_URL`, `LICENSE_CACHE_TTL`, `LICENSE_OFFLINE_GRACE` |
| Callback / پنل وب | `PUBLIC_BASE_URL`, `CALLBACK_ENABLED`, `CALLBACK_HOST`, `CALLBACK_PORT`, `WEB_PANEL_EMBEDDABLE` — پنل روی همان پورت: `/admin` |
| درگاه‌ها | `ZARINPAL_MERCHANT_ID`, `PAYIR_API_KEY`, `NEXTPAY_API_KEY`, `IDPAY_API_KEY`, `ZIBAL_API_KEY`, `PAYPING_API_KEY`, `NOWPAYMENTS_API_KEY`, `PLISIO_API_KEY`, `USDT_TRC20`, `USDT_RATE` |
| زمان‌بندی | `RECONCILE_MINUTES`, `EXPIRY_CHECK_MINUTES`, `PAYMENT_TIMEOUT`, `PANEL_TIMEOUT` |

فهرست کامل و توضیح هر کدام در [`.env.example`](.env.example).

</details>

---

<a id="panels"></a>

## 🖥 پنل‌های پشتیبانی‌شده

آداپتورها بر اساس **کد منبع رسمی** هر پروژه نوشته شده‌اند، نه حدس.

| خانواده | نام‌ها | نکات کلیدی |
|---|---|---|
| **Marzban** | `marzban`, `phoenix`, `alireza` | OAuth2 (`/api/admin/token`) با تازه‌سازی خودکار در 401؛ `proxies/inbounds` فقط برای پروتکل‌های واقعاً موجود؛ ریست: `reset_data_usage` |
| **PasarGuard** | `pasarguard` | Bearer + fallback به `X-Api-Key`؛ ساخت با `group_ids` از `/api/groups`؛ `expire` به ISO-8601؛ ریست: `/reset` |
| **3x-ui (مدرن)** | `xui`, `3x-ui` | `POST /panel/api/clients/add` با بدنهٔ `{"client": {...}, "inboundIds": [...]}` و `get/update/del/resetTraffic/links` |
| **3x-ui (قدیمی)** | `alireza_xui` | fallback خودکار روی 404 → `inbounds/addClient` … با جبران نیمه‌کاره |
| **احراز هویت 3x-ui** | — | Bearer یا لاگین کوکی + `X-CSRF-Token` از `GET /csrf-token` |

<details>
<summary><b>جزئیاتی که معمولاً همه را زمین می‌زند (و اینجا حل شده)</b></summary>

- **مسیر پایهٔ پنل حفظ می‌شود** — آدرس‌هایی مثل `https://host:2053/secret` یا `.../dashboard` مسیرشان را گم نمی‌کنند.
- **`flow` فقط وقتی لازم است** — `xtls-rprx-vision` تنها برای VLESS با `security: xtls`؛ روی Reality باعث خطای پنل می‌شد.
- **جلوگیری از سرویس تکراری در timeout** — failover روی وضعیت «نامشخص» متوقف می‌شود.
- **`subURI` خودش شامل `subPath` است** — لینک ساب دقیقاً یک‌بار ساخته می‌شود؛ دامنه/CDN شما با `{token}` / `{sub_id}` قابل بازنویسی است.

</details>

> مرجع: [Marzban](https://github.com/Gozargah/Marzban) · [PasarGuard](https://github.com/PasarGuard/panel) · [3x-ui API](https://github.com/MHSanaei/3x-ui/tree/main/docs/content/docs/en/reference/api)

---

<a id="gateways"></a>

## 💳 درگاه‌های پرداخت

**قانون واحد:** همهٔ قیمت‌ها در کل سیستم **تومان (عدد صحیح)** هستند. تبدیل ریالی فقط در لایهٔ درگاه انجام می‌شود.

| درگاه | واحد ارسالی | تأیید |
|---|---|---|
| زرین‌پال / ZarinPal (v4) | تومان با `currency="IRT"` | `verify` + بررسی مبلغ |
| پی‌یر / Pay.ir | ریال (تبدیل خودکار) | `verify` + بررسی مبلغ |
| نکست‌پی / NextPay | تومان | کد موفقیت `-1` / تأیید `0` |
| آیدی‌پی / IDPay (v1.1) | ریال | `verify` + تطبیق مبلغ |
| زیبال / Zibal (v1) | ریال | `verify` + تطبیق دقیق مبلغ |
| پی‌پینگ / PayPing (v2) | تومان | `verify` + بررسی مبلغ |
| NowPayments (USDT) | رمزارز با نرخ `USDT_RATE` | IPN + اعتبارسنجی امضا |
| Plisio (USDT) | رمزارز | callback با HMAC |
| USDT دستی TRC20 | — | اعتبارسنجی کامل **Base58Check** آدرس + رسید TXID |
| کارت‌به‌کارت | ساده / کارت‌به‌کارت چرخشی | رسید با تأیید مدیر |

<details>
<summary><b>چرا بعضی درگاه‌ها «آماده نیستند»؟</b></summary>

هر درگاه خودش علت را می‌گوید: کلید نداشتن، `PUBLIC_BASE_URL` خالی (callback)، نبود کارت فعال، یا آدرس TRC20 نامعتبر. هم در «پنل مدیریت ← درگاه‌ها» و هم در خروجی `doctor` قابل مشاهده است.

</details>

---

<a id="admin"></a>

## 🛠 کنسول مدیریت

با `/adm` یا `/adminhelp` باز می‌شود:

| بخش | کارهایی که می‌کند |
|---|---|
| 📊 آمار | درآمد ۲۴ساعت/۷/۳۰ روز، تفکیک درگاه، تعداد کاربر/سرویس |
| 🧾 پرداخت‌ها | صف رسید با پیش‌نمایش فایل، تأیید/رد **با دلیل**، ثبت `reviewed_by/reviewed_at` |
| 📦 سفارش‌ها | سفارش‌های خطا، تلاش مجدد ساخت، عودت به کیف پول، نمایش `panel_snapshot` |
| 🖥 پنل‌ها | ویزارد افزودن، تست اتصال، فعال/غیرفعال، اولویت/سقف، نگاشت اینباند ↔ پلن |
| 📦 پلن‌ها | افزودن/ویرایش فیلدبه‌فیلد/تخفیف/غیرفعال‌سازی |
| 💳 درگاه‌ها | روشن/خاموش، تشخیص نقص پیکربندی، کارت‌به‌کارت چرخشی |
| 🎟👥📣 | کد تخفیف (VIP)، کاربران (جستجو/مسدودسازی/تعدیل موجودی)، ارسال همگانی با پیش‌نمایش |
| ⚙️💾🩺 | تنظیمات (شامل متن قوانین)، بکاپ، **سلامت و عیب‌یابی** |

---

<a id="webpanel"></a>

## 🌐 پنل مدیریت وب

پنل کاملِ وب روی **همان سرویس callback** — نه پورت جدید، نه دامنهٔ جدید، نه سرویس جدا: `https://<دامنه>/admin`.
پیش‌فرض **خاموش** است و فقط از کنسول تلگرام روشن می‌شود (`/adm` → ⚙️ تنظیمات → **🌐 پنل وب مدیریت**).

```mermaid
flowchart LR
    T[تلگرام /adm] -->|🌐 پنل وب را روشن کن| W[web_panel_enabled=1]
    W --> S[aiohttp callback server]
    S -->|/admin| P[داشبورد وب]
    P -->|تأیید پرداخت| C[confirm_payment اتمی]
    C --> N[اعلان تلگرام به کاربر]
```

### دسترسی و امنیت

| ویژگی | جزئیات |
|---|---|
| **ورود امن** | نام کاربری + رمز با `scrypt` (`N=2¹⁴`)، کوکی `HttpOnly`/`SameSite=Lax` با عمر ۱۲ ساعت، امضای HMAC-SHA256 |
| **ابتدای کار** | اگر رمزی تنظیم نشده باشد، هر مسیر پنل به `/admin/setup` می‌رود؛ اولین رمز همان‌جا ساخته می‌شود |
| **ساخت از تلگرام** | `🔑 تغییر نام کاربری/رمز پنل وب` — پیام حاوی رمز بلافاصله از چت حذف می‌شود |
| **CSRF** | توکن مخصوص هر سشن برای همهٔ POSTها (فرم یا هدر `X-CSRF-Token`)؛ بدون توکن → `403` |
| **ضد حملهٔ رمز** | قفل موقت بعد از ۸ تلاش ناموفق در ۱۵ دقیقه → `429` |
| **ابطال نشست** | تغییر رمز، همهٔ سشن‌های قبلی را باطل می‌کند (امضا به هش رمز گره خورده است) |
| **پنل خاموش = نامرئی** | وقتی خاموش است مسیرهای `/admin` حتی ثبت نمی‌شوند → `404` |
| **هدرها** | `Cache-Control: no-store`، `X-Frame-Options: DENY`، `Referrer-Policy: no-referrer`، `noindex` |
| **جاسازی در iframe** | پیش‌فرض مسدود (ضد clickjacking)؛ با `WEB_PANEL_EMBEDDABLE=1` کوکی به `SameSite=None; Secure` تغییر می‌کند (لازم برای قاب میان‌سایتی) — HTTPS الزامی |
| **بدون افشای راز** | اعتبارنامهٔ پنل‌ها ماسک می‌شود، کلید درگاه‌ها فقط «تنظیم شده / خالی» — تست خودکار تضمین می‌کند |

### صفحه‌ها

| صفحه | کارها |
|---|---|
| 📊 داشبورد | درآمد ۲۴ساعت/۷/۳۰ روز، نمودار میله‌ای ۷ روزه (فقط CSS، بدون CDN)، سرشماری کاربر/سرویس، آخرین پرداخت‌ها و سفارش‌ها |
| 🧾 پرداخت‌ها | فیلتر وضعیت + صفحه‌بندی ۲۵تایی، **تأیید/رد رسید از مرورگر** — همان `confirm_payment`/`reject_payment` اتمی ربات + اعلان تلگرام به کاربر |
| 📦 سفارش‌ها | مشاهدهٔ وضعیت، **تلاش مجدد ساخت**، **عودت به کیف پول** |
| 👥 کاربران | جستجو بر اساس شناسهٔ تلگرام / یوزرنیم / نام / کد معرف، موجودی، تعداد سرویس، وضعیت |
| 🖥 پنل‌ها | وضعیت هر پنل با اعتبارنامهٔ **ماسک‌شده** (رمز/توکن هرگز به مرورگر نمی‌رود) |
| 📋 پلن‌ها | ساخت/ویرایش نام، قیمت، حجم، مدت، پروتکل، تخفیف و فعال/غیرفعال‌سازی با اعتبارسنجی |
| ⚙️ تنظیمات | تنظیمات عمومی + سوئیچ‌ها (کارت‌به‌کارت، رمزارز، زیرمجموعه‌گیری)، کلید درگاه‌ها، روشن/خاموش‌کردن پنل و تغییر رمز |
| 🩺 سلامت | همان گزارش `doctor` با شمارش ✅/⚠️/❌ و خروجی ماشین‌خوان در `/admin/health.json` |

> **پشت پروکسی معکوس (Nginx/Caddy)** حتماً HTTPS بدهید و `/admin` و `/callback` را پاس کنید؛
> برای کوکی امن، `PUBLIC_BASE_URL` را با `https://` تنظیم کنید. نمونهٔ کامل Nginx در [`docs/INSTALL.md`](docs/INSTALL.md) بخش «۲) پنل مدیریت وب».

<a id="security"></a>

## 🔐 مدل امنیتی

| موضوع | رفتار |
|---|---|
| **لایسنس** | فقط با امضای **Ed25519** (`TNT1.<payload>.<sig>`) یا اعتبارسنجی سمت سرور فعال می‌شود؛ بدون کلید عمومی/سرور، همهٔ کلیدها رد می‌شوند (fail-closed) |
| **اطلاعات حساس در حالت سکون** | رمز/توکن پنل، کلید درگاه، رمز IPN → Fernet با کلید `SECRET_ENCRYPTION_KEY` یا فایل `0600` |
| **پیام حاوی رمز** | در گروه فوراً حذف می‌شود و فقط در پیوی ثبت می‌شود |
| **لاگ‌ها** | `install_log_redaction()` + غیرفعال‌سازی لاگ query string در `httpx` |
| **تسویهٔ پرداخت** | استعلام مستقیم از API + قفل اتمی + ایندکس یکتا + بررسی مبلغ |
| **موجودی کیف پول** | افزایش/کاهش فقط با `UPDATE ... SET balance = balance + :amt` در دیتابیس — بدون خواندن-نوشتن در پایتون |
| **یکپارچگی دیتابیس** | `PRAGMA foreign_keys=ON` + حالت WAL + `busy_timeout` روی هر اتصال؛ بازیابی بکاپ فایل‌های `-wal`/`-shm` قدیمی را پاک می‌کند |
| **نرخ درخواست** | ۶ درخواست/۲ثانیه برای هر کاربر؛ معافیت بررسی پرداخت و مدیران |
| **پنل وب** | پیش‌فرض خاموش، `scrypt` + کوکی امضاشده، CSRF اجباری، قفل پس از ۸ خطا، بدون نمایش هیچ راز |
| **پنل وب (احراز هویت)** | سشن بدون وضعیت در دیتابیس، اما **قابل ابطال**: امضای کوکی به هش رمز فعلی گره خورده و تغییر رمز همهچیز را باطل میکند |
| **پنل وب (اقدامها)** | تأیید/رد و ساخت/عودت از همان سرویسهای اتمی ربات رد میشوند؛ کنسول وب و تلگرام هرگز دو نتیجهٔ متفاوت نمیدهند |
| **زنجیرهٔ تأمین** | `pip-audit` روی هر push و هفتگی، CodeQL برای Python، اسکن «فایل حساس کامیت‌شده» |

### ساخت لایسنس (فروشنده)

```bash
python -m app.tools.license_cli gen-keys --out ./license_keys
python -m app.tools.license_cli issue \
  --private-key ./license_keys/ed25519_private.pem \
  --license-id LIC-CUSTOMER-001 --days 365 --features "*" [--hwid <شناسهٔ نصب>]
```

کلید **عمومی** را در `.env` مشتری روی `LICENSE_PUBLIC_KEY` بگذارید (هرگز کلید خصوصی). سپس در ربات: **پنل مدیریت ← لایسنس ← فعال‌سازی**.

گزارش آسیب‌پذیری طبق [`SECURITY.md`](SECURITY.md).

---

<a id="ops"></a>

## 🧰 استقرار، بکاپ و پایش

### بکاپ رمزنگاری‌شده

```bash
python -c "from app.services.backup import write_encrypted_backup; from pathlib import Path; print(write_encrypted_backup(Path('backups')))"
```

- قالب: `TNTBACKUP1::` + Fernet روی **اسنپ‌شات آنلاین SQLite** (سازگار با WAL)
- کلید: `BACKUP_PASSWORD` / `BACKUP_KEY` (توصیه‌شده) وگرنه از `SECRET_ENCRYPTION_KEY` — **بدون کلید، بازیابی ممکن نیست**
- بازیابی: `PRAGMA integrity_check` → نسخهٔ `before_restore` → جایگزینی اتمی
- خودکار: روزانه بعد از ساعت ۳، نگهداری ۷ نسخه
- در v1.2.0: کلید صریح (`passphrase`) بر متغیر محیطی **اولویت** دارد

### سلامت سیستم

```bash
python -m app.tools.doctor          # خوانا برای ادمین؛ exit 1 در خطای بازدارنده
python -m app.tools.doctor --json   # خروجی ماشین‌خوان برای مانیتورینگ
```

یا در ربات: **🩺 سلامت و عیب‌یابی سیستم** / دستور `/diagnose`.
بررسی‌ها: توکن و مدیران، `PUBLIC_BASE_URL`، کلید رمزنگاری و بکاپ، لایسنس، `integrity_check` و حجم دیتابیس، تازگی بکاپ، پرداخت/سفارش گیرکرده، پنل‌ها (HTTPS/اعتبارنامه/آفلاین)، آمادگی درگاه‌ها، رسیدهای در انتظار.

### زمان‌بندها

| کار | پیش‌فرض |
|---|---|
| بازیابی سفارش‌های گیرکرده | هر `RECONCILE_MINUTES` |
| بررسی انقضا + تمدید خودکار | هر `EXPIRY_CHECK_MINUTES` |
| تازه‌سازی لایسنس | هر ۶ ساعت |
| بکاپ روزانه | هر ساعت بررسی، اجرا بعد از ۰۳:۰۰ |

### Callback server

`GET /healthz` برای liveness و `* /callback/{gateway}` برای بازگشت درگاه‌ها. برای درگاه‌های آنلاین `PUBLIC_BASE_URL` باید با **HTTPS** به این سرویس اشاره کند.

---

<a id="dev"></a>

## 🧑‍💻 توسعه و آزمون

```bash
python -m compileall -q app alembic tests
python -m pyflakes app
python -m unittest discover -s tests -t .     # 207 تست
python -m alembic current                     # انتظار: 0005_pay_status
```

```mermaid
flowchart LR
    A[app/handlers] --> B[app/services]
    B --> C[app/payments / app/panels]
    B --> D[app/database]
    E[app/webhook] --> B
    F[app/tools] --> B
    G[app/web admin panel] --> B
    G --> H[app/web/auth]
```

```
app/
├─ handlers/      کاربر و کنسول مدیریت
├─ services/      سفارش، تسویه، رسید، تمدید، تیکت، بکاپ، سلامت
├─ payments/      درگاه‌های ریالی/رمزارزی/کارت + مدیر درگاه
├─ panels/        Marzban · PasarGuard · 3x-ui
├─ web/           پنل مدیریت وب (auth · templates · admin)
├─ tools/         doctor · license_cli
├─ utils/         امنیت، QR، کیبورد، متن، نرخ
└─ webhook.py     Callback server
```

تست‌ها شامل: لایسنس fail-closed، رمزنگاری، مهاجرت‌ها، همهٔ درگاه‌ها با fixture، تسویهٔ اتمی/رقابتی، رسید تکراری، ماشین حالت سفارش + بازیابی timeout، تمدید، کد تخفیف، آداپتورهای پنل (مدرن و قدیمی)، بکاپ رمزنگاری‌شده، مسیرهای هندلر، **پنل وب** (هش/تأیید رمز، جعل و انقضای سشن، CSRF، قفل رمز، تأیید/رد واقعی پرداخت، CRUD پلن،
عدم افشای راز، همخوانی کلیدهای تنظیمات وب و تلگرام) و **پایداری انتشار** (هم‌خوانی نسخه/مستندات/CI).

---

<a id="releases"></a>

## 📦 نسخه‌ها

| نسخه | سرخط |
|---|---|
| **[v1.4.1](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.4.1)** ⭐ | **سخت‌سازی زیرساخت**: `.dockerignore` (رفع نشت راز در build context)، healthcheck واقعی، pool اتصال، CI داکر |
| [v1.4.0](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.4.0) | بازبینی کامل: رفع IDOR پرداخت، قفل setup، خاموش‌سازی آنی پنل، ارتقای وابستگی‌های آسیب‌پذیر، بکاپ اتمیک، تمدید بدون کوتای حجم، ایندکس‌های پرداخت | **بازبینی کامل**: رفع IDOR پرداخت، قفل setup، خاموش‌سازی آنی پنل، ارتقای وابستگی‌های آسیب‌پذیر، بکاپ اتمیک، تمدید بدون کوتای حجم، ایندکس‌های پرداخت |
| [v1.3.1](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.3.1) | بازبینی کامل امنیت/پایداری: رفع گم‌شدن موجودی در رقابت، کلیدهای خارجی و WAL برای SQLite، بازیابی امن بکاپ | **بازبینی کامل امنیت/پایداری**: رفع گم‌شدن موجودی در رقابت، کلیدهای خارجی و WAL برای SQLite، بازیابی امن بکاپ، خارج‌کردن SQL از حلقهٔ رویداد |
| [v1.3.0](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.3.0) | **پنل مدیریت وب کامل** (ورود امن، پرداخت/سفارش/کاربر/پلن، ویرایش تنظیمات، سلامت) با ۴۲ تست امنیتی |
| [v1.2.2](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.2.2) | نصب‌کنندهٔ یک‌دستوری (systemd/Docker)، آپگرید ایمن، راهنمای نصب و ۹ تست نصب |
| [v1.2.1](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.2.1) | صفحهٔ اصلی حرفه‌ای، تست‌های پایداری مستندات، رفع دو هشدار CodeQL |
| [v1.2.0](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.2.0) | سلامت و عیب‌یابی، CI چندنسخه‌ای، گردش‌کار امنیتی، الگوی رسمی ریلیز، مجوز اختصاصی |
| [v1.1.0](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.1.0) | تسویهٔ اتمی، ماشین حالت سفارش، رسید دستی با ممیزی، بازنویسی درگاه‌ها و پنل‌ها، کنسول کامل، بکاپ رمزنگاری‌شده |
| [v1.0.0](https://github.com/Dark-Sky07/Tin-Tin/releases/tag/v1.0.0) | نسخهٔ پایه |

- قواعد نسخه‌گذاری و متن ریلیز: [`docs/RELEASE_TEMPLATE.md`](docs/RELEASE_TEMPLATE.md)
- تاریخچهٔ کامل: [`CHANGELOG.md`](CHANGELOG.md)

---

<a id="faq"></a>

## ❓ پرسش‌های متداول

**آیا پنل وب امن است؟** پیش‌فرض خاموش است، رمز با `scrypt` ذخیره می‌شود، همهٔ POSTها CSRF دارند، بعد از ۸ خطا قفل می‌شود
و هیچ رازی (رمز پنل‌ها، کلید درگاه‌ها) به مرورگر نمی‌رود. توصیه: پشت HTTPS و در صورت امکان محدود به IP خودتان.

**پنل وب جایگزین ربات است؟** نه — هر دو روی یک لایهٔ سرویس کار می‌کنند. هر کاری از وب انجام دهید، همان اثر را در تلگرام دارد
و برعکس؛ هیچ داده‌ای دو نسخه نمی‌شود.


<details>
<summary><b>آیا بدون لایسنس VIP کار می‌کند؟</b></summary>

بله، در نسخهٔ FREE: خرید، کیف پول، سرویس‌ها، کارت‌به‌کارت ساده و یک پنل با حداکثر ۵ پلن. درگاه‌های آنلاین، چند پنل، تیکت، کد تخفیف، تمدید خودکار و ارسال همگانی نیازمند VIP هستند.
</details>

<details>
<summary><b>فروش کار نمی‌کند / درگاه‌ها خالی است.</b></summary>

`python -m app.tools.doctor` را اجرا کنید. شایع‌ترین علت‌ها: نبود کلید درگاه، خالی‌بودن `PUBLIC_BASE_URL` (بدون آن callback تأیید نمی‌شود) و نبود کارت فعال برای کارت‌به‌کارت.
</details>

<details>
<summary><b>می‌توانم پنل خودم را اضافه کنم؟</b></summary>

اگر API آن با یکی از سه خانوادهٔ Marzban/PasarGuard/3x-ui سازگار باشد بله؛ در آداپتورهای `app/panels/` یک کلاس جدید اضافه کنید. برای فورک‌های خیلی خاص، پیش از فروش واقعی روی sandbox آزمون بگیرید.
</details>

<details>
<summary><b>بکاپ را چطور بازیابی کنم؟</b></summary>

```python
from app.services.backup import restore_encrypted_backup
restore_encrypted_backup(open("backup.tntbak","rb").read())
```
کلید همان `BACKUP_PASSWORD` (یا `SECRET_ENCRYPTION_KEY`) زمان بکاپ است؛ نسخهٔ فعلی قبل از جایگزینی به‌صورت `*.before_restore` نگه داشته می‌شود.
</details>

<details>
<summary><b>هزینهٔ ترافیک/تعداد کاربر چقدر است؟</b></summary>

محدودیت‌ها روی همین ربات، نه پنل. یک instance برای چند صد کاربر معمولی کافی است؛ برای مقیاس بیشتر، پنل و دیتابیس را جدا و workerها را افقی کنید.
</details>

---

## ⚠️ نکتهٔ مهم پیش از فروش

این پروژه یک **اسکلت عملیاتی سخت‌شده** است، نه تضمین سازگاری با تمام نسخه‌ها و فورک‌های پنل/درگاه. آداپتورها با کد منبع رسمی و fixtureهای آزمون نوشته شده‌اند؛ اما پیش از فروش واقعی:

1. روی نسخهٔ دقیق پنل خودتان یک خرید آزمایشی بگیرید.
2. هر درگاه را در **sandbox** خودش یک‌بار انتها‌به‌انتها بیازمایید.
3. `python -m app.tools.doctor` را روی سرور واقعی سبز کنید.

---

<p align="center">
  <sub>ساخته‌شده با ❤️ برای فروشندگان VPN — <a href="https://t.me/DarkSky07">@DarkSky07</a></sub><br>
  <sub>© 2026 Dark-Sky07 · <a href="LICENSE">مجوز اختصاصی</a></sub>
</p>
