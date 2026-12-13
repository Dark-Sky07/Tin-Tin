# نصب TinTin VPN Bot

دو راه دارید: **نصب خودکار با یک دستور** (پیشنهادی) یا **نصب دستی**. هر دو به همان نتیجه می‌رسند.

---

## ۱) نصب خودکار (پیشنهادی)

```bash
curl -fsSL https://raw.githubusercontent.com/Dark-Sky07/Tin-Tin/main/scripts/install.sh -o install.sh
sudo bash install.sh
```

نصب‌کننده از شما فقط دو چیز می‌پرسد: **توکن ربات** (از [@BotFather](https://t.me/BotFather)) و **شناسهٔ عددی تلگرام** (از [@userinfobot](https://t.me/userinfobot)). بقیه خودکار است.

### نصب‌کننده دقیقاً چه می‌کند؟

| # | گام | جزئیات |
|---|---|---|
| ۱ | شناسایی سیستم | Debian/Ubuntu · RHEL/Fedora/Rocky/Alma · Arch · Alpine |
| ۲ | نصب پیش‌نیازها | `python3`، `venv`، `pip`، بیلدتولز، `ca-certificates`، `tzdata`، `sqlite3`، `git`، `rsync` |
| ۳ | پایتون | جدیدترین نسخهٔ موجود (۳.۱۲ ترجیح)؛ اگر توزیع قدیمی باشد، روی Ubuntu مخزن **deadsnakes** خودکار اضافه می‌شود |
| ۴ | کاربر سرویس | کاربر `tintin` بدون شل تعاملی |
| ۵ | فایل‌ها | کپی امن به `/opt/tintin` (در آپگرید، `.env`، دیتابیس، بکاپ و کلیدها دست‌نخورده می‌مانند) |
| ۶ | محیط پایتون | ساخت `.venv` و نصب `requirements.txt` |
| ۷ | رازها | تولید `SECRET_ENCRYPTION_KEY` و `BACKUP_PASSWORD` قوی (یا حفظ مقادیر قبلی) |
| ۸ | پیکربندی | نوشتن `.env` با مجوز `600` و کوتیشن‌گذاری صحیح مقادیر |
| ۹ | دیتابیس | اجرای مهاجرت‌های Alembic تا `head` |
| ۱۰ | سلامت | اجرای `python -m app.tools.doctor` و نمایش گزارش |
| ۱۱ | سرویس | ساخت یونیت systemd سخت‌شده و فعال/استارت آن |

### گزینه‌ها

```bash
sudo bash install.sh --docker            # استقرار با Docker Compose (نصب خودکار Docker + Compose)
sudo bash install.sh --dir /srv/tintin   # مسیر نصب دلخواه (پیش‌فرض /opt/tintin)
sudo bash install.sh --user vpnbot       # نام کاربر سرویس
sudo bash install.sh --python /usr/bin/python3.12
sudo bash install.sh --public-url https://bot.example.com   # برای callback درگاه‌ها
sudo bash install.sh --skip-packages     # مدیر بسته را دست نمی‌زند (همه پیش‌نیازها از قبل نصبند)
sudo bash install.sh --no-doctor
sudo bash install.sh --uninstall         # توقف و حذف سرویس (داده‌ها می‌مانند)
sudo bash install.sh --uninstall --purge # حذف کامل شامل دیتابیس، بکاپ و کلیدها
```

### نصب بدون پرسش (اتوماتیک / Ansible)

```bash
sudo BOT_TOKEN='123456:AA...' \
     ADMIN_ID='987654321' \
     bash install.sh --yes --public-url https://bot.example.com
```

### بعد از نصب

```bash
journalctl -u tintin-bot -f                     # لاگ زنده
systemctl status tintin-bot                     # وضعیت
cd /opt/tintin && .venv/bin/python -m app.tools.doctor   # گزارش سلامت
```

در تلگرام: `/start` → `/adm` → 🖥 پنل‌ها → افزودن پنل، و 💳 درگاه‌ها → تنظیم کلید.

> ⚠️ رمز بکاپ (`BACKUP_PASSWORD`) در پایان نصب یک‌بار نمایش داده می‌شود و در `/opt/tintin/.backup-password` (مجوز 600) هم ذخیره می‌شود. **بدون آن، فایل‌های `.tntbak` قابل بازیابی نیستند.**
>
> اگر رمز را گم کردید: مقدار `SECRET_ENCRYPTION_KEY` را در `.env` نگاه دارید؛ بکاپ‌هایی که با آن کلید ساخته شده‌اند همچنان باز می‌شوند.

---

## ۱.۵) بعد از هر ارتقا: بررسی سلامت پایگاه‌داده

از نسخهٔ 1.3.1 کلیدهای خارجی SQLite **اجرا** می‌شوند و پایگاه‌داده در حالت **WAL** کار می‌کند.
قبل از ارتقا یک بکاپ بگیرید، سپس:

```bash
# اگر ردیف یتیم از نسخه‌های قبل مانده باشد، این دستور آن را نشان می‌دهد:
sqlite3 data/tintin.db "PRAGMA foreign_key_check;"

# پس از بکاپ، WAL را در فایل اصلی ادغام کنید (اختیاری، فقط برای بکاپ دستی):
sqlite3 data/tintin.db "PRAGMA wal_checkpoint(TRUNCATE);"
```

فایل‌های `tintin.db-wal` و `tintin.db-shm` بخشی از دیتابیس هستند: در بکاپ دستی **هر سه** را کپی کنید یا
از بکاپ رمزنگاری‌شدهٔ خود ربات استفاده کنید. بازیابی بکاپ به‌صورت خودکار فایل‌های جانبی قدیمی را پاک می‌کند.

---

## ۲) پنل مدیریت وب (اختیاری)

نسخهٔ 1.4.0 یک پنل وب کامل روی **همان سرویس callback** دارد. پنل پیش‌فرض خاموش است؛
برای روشن‌کردن: در تلگرام `/adm` → ⚙️ تنظیمات → **🌐 پنل وب مدیریت**.

اولین حساب را **از ربات** بسازید (تنظیمات ← 🌐 پنل وب مدیریت ← 🔑 تغییر نام کاربری/رمز)؛ این کار پنل را
همان لحظه روشن می‌کند و نیازی به ری‌استارت نیست. صفحهٔ `/admin/setup` فقط از خود سرور (loopback) در دسترس است،
چون در غیر این صورت اولین بازدیدکنندهٔ اینترنتی می‌توانست رمز ادمین را تعیین کند.
اگر پشت یک پروکسی معکوس معتبر هستید و می‌خواهید setup از راه دور کار کند، `WEB_PANEL_SETUP_TRUST_PROXY=1` بگذارید.

سوئیچ روشن/خاموش پنل **آنّی** اثر می‌کند: خاموش‌کردن آن حتی روی سرور در حال اجرا، همهٔ مسیرهای `/admin` را
بلافاصله `403` و `/` را `404` می‌کند.

1. **HTTPS بدهید** — پنل روی پورت callback (پیش‌فرض `8080`) سوار است. نمونهٔ Nginx:

```nginx
server {
    listen 443 ssl http2;
    server_name panel.example.com;

    location /admin/ { proxy_pass http://127.0.0.1:8080; proxy_set_header Host $host;
                       proxy_set_header X-Forwarded-Proto $scheme;
                       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for; }
    location /callback/ { proxy_pass http://127.0.0.1:8080; proxy_set_header Host $host;
                          proxy_set_header X-Forwarded-Proto $scheme; }
    location = /healthz { proxy_pass http://127.0.0.1:8080; }
    # دسترسی پنل را محدود کنید (پیشنهادی):
    # allow 203.0.113.10; deny all;
}
```

2. **`PUBLIC_BASE_URL` را با `https://`** تنظیم کنید (در `.env`).
3. **ساخت حساب**: اولین بازدید از `https://<domain>/admin` صفحهٔ ساخت نام کاربری/رمز را نشان می‌دهد
   (حداقل ۱۰ کاراکتر). همین کار از تلگرام هم ممکن است: `🔑 تغییر نام کاربری/رمز پنل وب`.
4. **تغییر رمز بعدی**: از داخل پنل → تنظیمات → تغییر رمز (همهٔ سشن‌ها باطل می‌شوند)، یا از همان دکمهٔ تلگرام.

| نکته | توضیح |
|---|---|
| سشن | کوکی `HttpOnly`/`SameSite=Lax` با اعتبار ۱۲ ساعت و امضای HMAC؛ تغییر رمز همهٔ سشن‌ها را باطل می‌کند |
| قفل رمز | ۸ تلاش ناموفق در ۱۵ دقیقه → قفل موقت (HTTP 429) |
| خاموش‌کردن | همان دکمهٔ تلگرام؛ مسیرهای `/admin` بلافاصله `404` می‌شوند |
| دیدن پنل بدون ربات | `python scripts/demo_web_panel.py` — دادهٔ ساختگی، پورت ۸۰۸۸، کاربر `admin` / رمز پیش‌فرض `Demo1234567` (قابل تغییر با `DEMO_PASSWORD`) |
| کوکی در iframe | با `WEB_PANEL_EMBEDDABLE=1` کوکی `SameSite=None; Secure` می‌شود (تنها ترکیبی که مرورگر در قاب میان‌سایتی می‌پذیرد) — پس **HTTPS الزامی** است و پروکسی باید `X-Forwarded-Proto: https` بفرستد |
| جاسازی در iframe | پیش‌فرض مسدود است (`X-Frame-Options: DENY`). اگر پنل را داخل داشبورد/پورتال خودتان نشان می‌دهید، `WEB_PANEL_EMBEDDABLE=1` بگذارید — وگرنه قاب خالی می‌بینید |
| بکاپ | پنل به بکاپ/دیتابیس دسترسی مستقیم فایل ندارد؛ همهٔ تغییرات از لایهٔ سرویس می‌گذرد |
| چند ادمین تلگرام | حساب وب **مستقل** از `ADMIN_ID` است و فقط یک حساب وب وجود دارد؛ رمز را با ادمین‌های مورد اعتماد به اشتراک بگذارید یا پنل را خاموش نگه دارید |

---

## ۳) نصب دستی

```bash
git clone https://github.com/Dark-Sky07/Tin-Tin.git && cd Tin-Tin
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && $EDITOR .env        # BOT_TOKEN و ADMIN_ID الزامی‌اند
python -m alembic upgrade head              # یا AUTO_MIGRATE=1
python -m app.main
```

برای systemd از [`deploy/tintin-bot.service`](../deploy/tintin-bot.service) و برای Docker از `docker compose up -d --build` استفاده کنید. جزئیات در [README](../README.md).

---

## ۴) عیب‌یابی نصب

| نشانه | علت / راه‌حل |
|---|---|
| `This script must be run with sudo` | با `sudo` اجرا کنید (یا برای تست: `TINTIN_INSTALL_TEST=1`) |
| `پایتون 3.10+ پیدا نشد` | با `--python /path/to/python3.12` بدهید یا پکیج `python3.12-venv` را نصب کنید |
| `No module named venv` | روی Debian/Ubuntu: `apt install python3-venv` (نصب‌کننده خودش تلاش می‌کند) |
| سرویس بالا نمی‌آید | `journalctl -u tintin-bot -n 50` — اغلب `BOT_TOKEN` نامعتبر در `.env` |
| «درگاه‌ها آماده نیستند» | `PUBLIC_BASE_URL` را روی HTTPS تنظیم و پورت callback را باز کنید |
| پنل وب باز نمی‌شود | `web_panel_enabled` را از تلگرام روشن کنید؛ پروکسی باید `/admin` را پاس بدهد |
| ورود پنل رد می‌شود ولی رمز درست است | کوکی را پاک کنید؛ اگر رمز را عوض کرده‌اید همهٔ سشن‌های قدیمی باطل شده‌اند |
| خطای مجوز روی `/opt/tintin` | `chown -R tintin:tintin /opt/tintin` |
| نصب نیمه‌کاره ماند | دوباره همان دستور را اجرا کنید؛ نصب‌کننده idempotent است و داده‌ها را حفظ می‌کند |
| گزارش کامل | `/var/log/tintin-install.log` (یا `/tmp/tintin-install.log`) |

---

## ۵) نکات امنیتی

- `.env` با مجوز `600` و مالکیت `root` نوشته می‌شود؛ سرویس با کاربر بدون دسترسی (`tintin`) اجرا می‌شود.
- یونیت systemd با `ProtectSystem=strict`، `PrivateTmp`، `NoNewPrivileges` و `MemoryDenyWriteExecute` سخت‌شده است.
- `.secrets/` مجوز `700` می‌گیرد و کلید رمزنگاری فقط برای همان کاربر قابل خواندن است.
- اسکریپت هیچ فایل حساسی در مخزن ایجاد نمی‌کند و روی کپی نصب‌شده در `--dir` کار می‌کند.
- پنل وب هیچ رازی را به مرورگر نمی‌فرستد (رمز/توکن پنل‌ها ماسک می‌شوند، کلید درگاه‌ها فقط وضعیت دارند) و
  هر درخواست تغییردهنده بدون توکن CSRF رد می‌شود.
