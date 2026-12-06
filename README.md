# TinTin VPN Sales Bot — v1.2.0

ربات فروش خودکار سرویس VPN روی Telegram، با پنل‌های Marzban-family و 3x-ui و درگاه‌های پرداخت ایرانی و رمزارزی.

> ⚠️ این نرم‌افزار «یک اسکلت عملیاتی سخت‌شده» است، نه تضمین سازگاری با تمام فورک‌ها/نسخه‌های پنل و درگاه. آداپتورها بر اساس **کد منبع رسمی** سه خانوادهٔ پنل نوشته شده‌اند (پیوندها پایین‌تر)، اما پیش از فروش واقعی باید روی نسخه و سرور خودتان با sandbox هر درگاه آزمون انتها‌به‌انتها بگیرید.
>
> 💡 **قیمت‌ها در کل سیستم به تومان (عدد صحیح) ذخیره می‌شوند.** درگاه‌های ریالی که مبلغ ریالی می‌خواهند (Pay.ir/IDPay/Zibal) خودکار تبدیل می‌شوند؛ درگاه‌های تومانی (زرین‌پال با `IRT`، NextPay، PayPing) مستقیم؛ رمزارز از نرخ `usdt_rate` استفاده می‌کند.

---

## ۱) راه‌اندازی سریع

```bash
git clone https://github.com/Dark-Sky07/Tin-Tin.git && cd Tin-Tin
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # BOT_TOKEN و ADMIN_ID الزامی هستند
python -m app.main
```

- همهٔ دستورها را از **ریشهٔ مخزن** اجرا کنید (`python -m app.main`).
- پیش‌فرض: SQLite در `./tintin.db` و مهاجرت‌های Alembic به‌صورت خودکار در استارت اجرا می‌شوند (`AUTO_MIGRATE=1`).
- برای استقرار روی سرور: Docker (`docker compose up -d --build`) یا systemd (`deploy/tintin-bot.service`).

### Docker

```bash
cp .env.example .env && $EDITOR .env
docker compose up -d --build
docker compose logs -f bot
```

دیتابیس/بکاپ/کلید در `./data`, `./backups`, `./.secrets` مانت می‌شوند. پورت `8080` فقط برای callback درگاه‌های آنلاین لازم است (اگر nginx/caddy همان مسیر را به کانتینر پروکسی می‌کند، می‌توانید `ports` را حذف کنید).

### systemd

```bash
sudo useradd -r -m -d /opt/tintin tintin
sudo rsync -a --exclude .git --exclude .venv ./ /opt/tintin/
sudo -u tintin python3 -m venv /opt/tintin/.venv
sudo -u tintin /opt/tintin/.venv/bin/pip install -r /opt/tintin/requirements.txt
sudo cp deploy/tintin-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now tintin-bot
journalctl -u tintin-bot -f
```

---

## ۲) امنیت و لایسنس (fail-closed)

| موضوع | رفتار |
|---|---|
| لایسنس VIP | فقط با **امضای Ed25519** معتبر (`TNT1.<payload>.<sig>`) یا اعتبارسنجی سمت سرور فعال می‌شود. بدون `LICENSE_PUBLIC_KEY` / `LICENSE_SERVER_URL` هر کلیدی **رد** می‌شود. |
| رمزنگاری در حالت سکون | رمز/توکن پنل‌ها، کلیدهای درگاه و رمزهای IPN با Fernet رمز می‌شوند. کلید از `SECRET_ENCRYPTION_KEY` یا فایل `0600` در `SECRETS_DIR` خوانده می‌شود. |
| پیام‌های حاوی رمز | ارسال در گروه → پیام فوراً حذف و به کاربر هشدار داده می‌شود؛ ثبت پنل/کلید فقط در **پیوی** مجاز است. |
| لاگ‌ها | پاک‌سازی خودکار secretها (`install_log_redaction`) و غیرفعال‌کردن لاگ `httpx` با query string. |
| پرداخت | تأیید فقط با **استعلام مستقیم از API درگاه** یا تأیید دستی مدیر؛ بازگشت مرورگر هیچ‌وقت مدرک نیست. |
| تکرارپذیری تسویه | قفل اتمی `pending → settling → paid` + ایندکس یکتای `(gateway, provider_ref)` + `Order` با کلید idempotency. |
| نرخ درخواست | محدودسازی سراسری برای هر کاربر (`RATE_LIMIT_SECONDS` + پنجرهٔ ۶ درخواست/۲ثانیه) با معافیت بررسی پرداخت و مدیران. |

### ساخت و فعال‌سازی لایسنس (فروشنده)

```bash
python -m app.tools.license_cli gen-keys --out ./license_keys
python -m app.tools.license_cli issue \
  --private-key ./license_keys/ed25519_private.pem \
  --license-id LIC-CUSTOMER-001 --days 365 --features "*" \
  [--hwid <شناسه‌نصب مشتری>]
```

کلید عمومی (`ed25519_public.pem`) را در `.env` مشتری روی `LICENSE_PUBLIC_KEY` بگذارید (هرگز کلید خصوصی). سپس مدیر در ربات: **پنل مدیریت ← لایسنس ← فعال‌سازی** و ارسال `TNT1...` در پیوی (پیام پس از پردازش حذف می‌شود). شناسهٔ نصب (HWID) در همان صفحه نمایش داده می‌شود.

---

## ۳) پنل‌ها

| خانواده | انواع | نکته‌های کلیدی پیاده‌سازی |
|---|---|---|
| Marzban | `marzban`, `phoenix`, `alireza` | OAuth2 (`/api/admin/token`) با فرم، تازه‌سازی خودکار توکن در 401. اینباندها از `/api/inbounds` خوانده و `proxies`/`inbounds` فقط برای پروتکل‌های **واقعاً موجود** ساخته می‌شوند. ریست مصرف: `reset_data_usage`. |
| Pasarguard | `pasarguard` | احراز هویت Bearer + بازگشت خودکار به `X-Api-Key`؛ ساخت کاربر با `group_ids` (از `/api/groups`) نه `proxies`؛ `expire` می‌تواند ISO-8601 باشد (پارس می‌شود)؛ ریست مصرف: `/reset`. |
| 3x-ui (مدرن) | `xui` / `3x-ui` | API کلاینت‌های سطح اول: `POST /panel/api/clients/add` با بدنهٔ **`{"client": {...}, "inboundIds": [...]}`**، `get/update/del/resetTraffic/links`، و `setting/all` برای ساخت لینک ساب. |
| 3x-ui (قدیمی/Alireza) | `alireza_xui`, `xui` روی نسخه‌های قدیمی | تشخیص خودکار (fallback روی 404) و استفاده از `inbounds/addClient`، `updateClient`، `{iid}/delClient`، `getClientTraffics`. |
| احراز هویت 3x-ui | — | توکن Bearer **یا** لاگین کوکی + `X-CSRF-Token` از `GET /csrf-token` (تغییرات 3x-ui v2.7+/v3). |

نکات اساسی که در v1.1.0 اصلاح شد:

- **مسیر پایه حفظ می‌شود**: آدرس پنل می‌تواند شامل مسیر باشد (مثلاً `https://host:2053/secret` یا `.../dashboard`) و درخواست‌ها آن را گم نمی‌کنند.
- **`flow` فقط در صورت نیاز**: `xtls-rprx-vision` تنها وقتی تنظیم می‌شود که اینباند VLESS با `security: xtls` باشد (روی Reality باعث خطای `flow` می‌شد).
- **جلوگیری از ساخت تکراری در زمان timeout**: اگر `POST` ساخت کاربر با timeout (وضعیت نامشخص) شکست بخورد، failover به پنل بعدی **متوقف** می‌شود؛ همان پنل در تلاش بعدی با `get_user` بررسی می‌شود.
- **جبران نیمه‌کارهٔ 3x-ui قدیمی**: اگر افزودن به اینباند دوم شکست بخورد، کلاینتِ ساخته‌شده در اینباند اول حذف می‌شود.
- **آدرس سابسکریپشن**: از `subURI` پنل (که خودش شامل `subPath` است) + `subId` ساخته می‌شود و می‌توانید دامنه/CDN خودتان را در «آدرس سابسکریپشن» پنل یا با `{token}`/`{sub_id}` بازنویسی کنید.

منابع مرجع: [Marzban](https://github.com/Gozargah/Marzban) · [PasarGuard](https://github.com/PasarGuard/panel) · [3x-ui API](https://github.com/MHSanaei/3x-ui/tree/main/docs/content/docs/en/reference/api)

---

## ۴) منطق سفارش و تحویل (v1.1.0)

```
پرداخت (آنلاین/کیف پول/رسید دستی)
        │ confirm_payment()  ← اتمی، idempotent، یکتا برای هر provider_ref
        ▼
      Order (idempotency_key="pay:<pid>")   status: provisioning
        │ provision_order()
        │  ├─ get_user روی همان پنل (برای بازیابی بعد از timeout)
        │  ├─ create_user روی بهترین پنل (VIP: failover، FREE: یک پنل)
        │  ├─ ذخیرهٔ panel_snapshot قبل از commit (برای بازیابی بدون تماس دوباره با پنل)
        │  └─ UserConfig
        ▼
   active ──deliver_order_if_needed()──► پیام تحویل + QR (فقط یک‌بار، claim اتمی)
        │
        ├─ panel failure + compensation_mode=wallet ─► عودت خودکار به کیف پول (فقط یک‌بار)
        └─ compensation_mode=manual ─► «سفارش خطا» در پنل مدیر: تلاش مجدد یا عودت
```

- زمان‌بند هر `RECONCILE_MINUTES` دقیقه: پرداخت‌های `settling` را بازیابی، سفارش‌های `provisioned_unsynced` را sync و سفارش‌های گیرکرده را بازیابی می‌کند.
- تمدید: از `max(expire, now)` محاسبه می‌شود و سهمیهٔ باقی‌ماندهٔ فعال حفظ می‌شود (ترافیک مصرفی صفر نمی‌شود).
- کد تخفیف: تخفیف پلن اول، سپس درصد کد روی قیمت تخفیف‌خورده؛ هر کد **یک‌بار برای هر کاربر** (روی پرداخت‌های `paid/settling`) و بازگشت شمارنده در لغو.

---

## ۵) دکمه‌ها و جریان‌های مشتری

| بخش | امکانات |
|---|---|
| 🛒 خرید | لیست پلن، کد تخفیف (VIP)، انتخاب درگاه، پرداخت با کیف پول، پرداخت آنلاین + «بررسی پرداخت» idempotent |
| 🧾 رسید دستی | ارسال عکس رسید **یا** کد پیگیری/متن؛ رد خودکار رسید تکراری (`file_unique_id` + هش مرجع)؛ شمارهٔ پیگیری فقط بعد از تأیید مدیر قفل می‌شود (پس رسید ردشده دوباره قابل ارسال است) |
| 📂 سرویس‌ها | نمایش مصرف/انقضا، sync از پنل، لینک ساب + QR، لینک‌های اتصال، تمدید، تمدید خودکار (VIP)، **ابطال و صدور لینک جدید** (VIP) |
| 👛 کیف پول | شارژ آنلاین/رسید، تاریخچهٔ تراکنش‌ها |
| 🎧 پشتیبانی | تیکتینگ (VIP) + نمایش قوانین/حریم خصوصی/بازپرداخت |
| 👥 دعوت | لینک معرف VIP، پاداش درصدی با سقف/حداقل قابل تنظیم |

## ۶) کنسول مدیریت (`/adm` یا `/adminhelp`)

- 📊 آمار درآمد ۲۴ساعت/۷/۳۰ روز، کاربران، سرویس‌ها، تفکیک درگاه.
- 🧾 صف پرداخت‌ها: نمایش فایل رسید، تأیید/رد **با دلیل** (ثبت ممیزی `reviewed_by/reviewed_at/reject_reason` و اطلاع به کاربر).
- 📦 سفارش‌های خطا: تلاش مجدد ساخت، عودت به کیف پول، ریز وضعیت `panel_snapshot`.
- 🖥 پنل‌ها: افزودن با ویزارد، تست اتصال، فعال/غیرفعال، اولویت/سقف کاربر، آدرس ساب، **نگاشت اینباند به پلن**.
- 📦 پلن‌ها: افزودن/ویرایش فیلدبه‌فیلد/تخفیف/غیرفعال‌سازی.
- 💳 درگاه‌ها: روشن/خاموش، تشخیص خودکار نقص پیکربندی (کلید/callback/کارت/USDT checksum)، کارت‌به‌کارت چرخشی.
- 🎟 کد تخفیف (VIP)، 👥 کاربران (جستجو، مسدودسازی، تعدیل موجودی)، 📣 ارسال همگانی با پیش‌نمایش و نرخ ایمن، ⚙️ تنظیمات (شامل متن قوانین)، 💾 بکاپ رمزنگاری‌شده.

## ۷) بکاپ و بازیابی

```bash
python -c "from app.services.backup import write_encrypted_backup; from pathlib import Path; print(write_encrypted_backup(Path('backups')))"
```

- فایل `tintin_backup_YYYYmmdd_HHMMSS.tntbak` = `TNTBACKUP1::` + Fernet روی **اسنپ‌شات آنلاین SQLite** (سازگار با WAL).
- کلید: `BACKUP_PASSWORD` یا `BACKUP_KEY` (توصیه‌شده، تا بکاپ پس از گم‌شدن سرور قابل بازیابی باشد)، در غیر این صورت از `SECRET_ENCRYPTION_KEY`. **بدون کلید، بکاپ قابل بازیابی نیست.**
- بازیابی: `restore_encrypted_backup(blob)` ابتدا `PRAGMA integrity_check` می‌زند، نسخهٔ `.before_restore` می‌گیرد و سپس به‌صورت اتمی جایگزین می‌کند.
- بکاپ خودکار روزانه (ساعت ۳ به بعد، ۷ نسخه نگهداری) با `auto_backup_enabled=1`.

---

## ۸) بررسی سلامت

```bash
python -m compileall -q app alembic tests
python -m unittest discover -s tests -t .     # 110 تست
python -m alembic current                      # نشان‌دهندهٔ 0004_orders
```

تست‌ها: لایسنس fail-closed، رمزنگاری، مهاجرت‌ها، همهٔ درگاه‌های ریالی/رمزارزی (sandbox fixtures)، تسویهٔ اتمی/رقابتی، رسید تکراری، ماشین حالت سفارش + بازیابی timeout، تمدید، کد تخفیف، آداپتورهای Marzban/Pasarguard/3x-ui (مدرن+قدیمی) با fixtureهای رسمی، بکاپ رمزنگاری‌شده و مسیرهای هندلر.

## ۹) نسخه‌ها

- **v1.2.0**: صفحهٔ سلامت و عیب‌یابی (`/diagnose` + `python -m app.tools.doctor`)، CI چندنسخه‌ای (Python 3.11/3.12)، گردش‌کار امنیتی (pip-audit + CodeQL)، الگوی رسمی ریلیز، مجوز اختصاصی. جزئیات در [`CHANGELOG.md`](CHANGELOG.md).
- **v1.1.0**: سخت‌سازی امنیتی، بازنویسی درگاه‌ها بر اساس مستندات، ماشین حالت سفارش، رسید دستی با ممیزی، تمدید/تمدید خودکار، تیکتینگ، کد تخفیف، کنسول کامل مدیریت، بکاپ رمزنگاری‌شده، زمان‌بند بازیابی، آداپتورهای پنل بر اساس کد منبع رسمی.
- **v1.0.0**: نسخهٔ پایه.

## ۱۰) عیب‌یابی و سلامت

```bash
python -m app.tools.doctor          # گزارش خوانا برای ادمین، کد خروج 1 در صورت خطای بازدارنده
python -m app.tools.doctor --json   # خروجی ماشین‌خوان برای مانیتورینگ/CI
```

یا در ربات: **پنل مدیریت ← 🩺 سلامت و عیب‌یابی سیستم** (و دستور `/diagnose`).
موارد بررسی‌شده: توکن/مدیران، آدرس عمومی callback، کلید رمزنگاری و بکاپ، لایسنس، سلامت و حجم دیتابیس،
تازگی بکاپ، صف پرداخت/سفارش‌های گیرکرده، پنل‌ها (HTTPS/اعتبارنامه/آفلاین)، آمادگی درگاه‌ها و رسیدهای در انتظار.

## ۱۱) انتشار نسخه

الگوی رسمی متن ریلیز، قواعد نسخه‌گذاری و چک‌لیست انتشار در [`docs/RELEASE_TEMPLATE.md`](docs/RELEASE_TEMPLATE.md) است.
همهٔ تغییرات در [`CHANGELOG.md`](CHANGELOG.md) ثبت می‌شوند.

## ۱۲) مجوز

نرم‌افزار **اختصاصی (Proprietary)** — Copyright © 2026 Dark-Sky07. نصب روی سرورهای خودتان مجاز است؛
بازتوزیع/فروش/انتشار سورس بدون اجازهٔ کتبی ممنوع. متن کامل در [`LICENSE`](LICENSE).
گزارش آسیب‌پذیری طبق [`SECURITY.md`](SECURITY.md).
