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

## ۲) نصب دستی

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

## ۳) عیب‌یابی نصب

| نشانه | علت / راه‌حل |
|---|---|
| `This script must be run with sudo` | با `sudo` اجرا کنید (یا برای تست: `TINTIN_INSTALL_TEST=1`) |
| `پایتون 3.10+ پیدا نشد` | با `--python /path/to/python3.12` بدهید یا پکیج `python3.12-venv` را نصب کنید |
| `No module named venv` | روی Debian/Ubuntu: `apt install python3-venv` (نصب‌کننده خودش تلاش می‌کند) |
| سرویس بالا نمی‌آید | `journalctl -u tintin-bot -n 50` — اغلب `BOT_TOKEN` نامعتبر در `.env` |
| «درگاه‌ها آماده نیستند» | `PUBLIC_BASE_URL` را روی HTTPS تنظیم و پورت callback را باز کنید |
| خطای مجوز روی `/opt/tintin` | `chown -R tintin:tintin /opt/tintin` |
| نصب نیمه‌کاره ماند | دوباره همان دستور را اجرا کنید؛ نصب‌کننده idempotent است و داده‌ها را حفظ می‌کند |
| گزارش کامل | `/var/log/tintin-install.log` (یا `/tmp/tintin-install.log`) |

---

## ۴) نکات امنیتی

- `.env` با مجوز `600` و مالکیت `root` نوشته می‌شود؛ سرویس با کاربر بدون دسترسی (`tintin`) اجرا می‌شود.
- یونیت systemd با `ProtectSystem=strict`، `PrivateTmp`، `NoNewPrivileges` و `MemoryDenyWriteExecute` سخت‌شده است.
- `.secrets/` مجوز `700` می‌گیرد و کلید رمزنگاری فقط برای همان کاربر قابل خواندن است.
- اسکریپت هیچ فایل حساسی در مخزن ایجاد نمی‌کند و روی کپی نصب‌شده در `--dir` کار می‌کند.
