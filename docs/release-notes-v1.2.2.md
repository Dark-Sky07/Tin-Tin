## 🚀 TinTin VPN Bot v1.2.2

دیگر برای نصب لازم نیست چیزی دستی نصب کنید: **یک دستور** می‌دهید و نصب‌کننده هر چیزی که لازم دارد — از پایتون و بیلدتولز تا کلید رمزنگاری و سرویس systemd — خودش فراهم می‌کند.

### ✨ تازه‌ها
- **نصب‌کنندهٔ یک‌دستوری [`scripts/install.sh`](https://github.com/Dark-Sky07/Tin-Tin/blob/main/scripts/install.sh)**
  ```bash
  curl -fsSL https://raw.githubusercontent.com/Dark-Sky07/Tin-Tin/main/scripts/install.sh -o install.sh
  sudo bash install.sh
  ```
- **نصب کامل و خودکار پیش‌نیازها** — تشخیص توزیع (Debian/Ubuntu · RHEL/Fedora/Rocky/Alma · Arch · Alpine) و نصب:
  `python3` (و در صورت قدیمی‌بودن، افزودن مخزن **deadsnakes**)، `venv`، `pip`، بیلدتولز، `ca-certificates`، `tzdata`، `sqlite3`، `git`، `rsync`.
- **راه‌اندازی بدون سؤال اضافه** — ساخت کاربر بدون دسترسی سرویس، کپی امن به `/opt/tintin`، ساخت virtualenv، نصب وابستگی‌ها،
  **تولید خودکار `SECRET_ENCRYPTION_KEY` و `BACKUP_PASSWORD`**، نوشتن `.env` با مجوز `600`، اجرای مهاجرت Alembic،
  نمایش گزارش `doctor` و ساخت/فعال‌سازی یونیت systemd سخت‌شده.
- **حالت Docker** (`--docker`) با نصب خودکار Docker/Compose، و **حالت بدون پرسش** (`-y` + متغیرهای محیطی) برای Ansible/CI.
- **آپگرید idempotent** — اجرای دوباره، `.env`، دیتابیس، بکاپ و کلیدها را دست‌نخورده نگه می‌دارد.
- **حذف سرویس** (`--uninstall`) و **حذف کامل** (`--uninstall --purge`) با تأیید.
- **[`docs/INSTALL.md`](https://github.com/Dark-Sky07/Tin-Tin/blob/main/docs/INSTALL.md)** — جدول گام‌ها، همهٔ گزینه‌ها، عیب‌یابی و نکات امنیتی.

### 🛠 بهبودها
- **ShellCheck در CI** — نصب از مخزن توزیع در هر اجرا، تا لینت اسکریپت نصب همیشه با نسخهٔ به‌روز و قابل بازتولید اجرا شود.
- **`.env` قابل source** — همهٔ مقادیر دارای فاصله خودکار کوتیشن‌گذاری می‌شوند و مقادیر قبلی حفظ می‌شوند.

### 🐞 اصلاح باگ‌ها
- **`BOT_NAME=TinTin VPN` در `.env.example`** باعث خطای `VPN: command not found` هنگام `set -a; . .env` می‌شد (و نصب را نیمه‌کاره می‌گذاشت). حالا `BOT_NAME="TinTin VPN"` است و نصب‌کننده هم مقدارهایش را خودش کوتیشن‌گذاری می‌کند.
- **آپگرید دوبار کوتیشن‌گذاری می‌کرد** (`"\""V9uk...\""`) — خواندن مقادیر موجود حالا کوتیشن‌ها را حذف می‌کند.
- **`PUBLIC_BASE_URL` بدون کوتیشن نوشته می‌شد** — تست‌ها این را گرفتند و اکنون الگوی خروجی ثابت است.

### 🔐 امنیت
- `.env` با مجوز `600` و مالکیت root؛ `.secrets/` با مجوز `700`؛ سرویس با کاربر بدون شل تعاملی.
- یونیت systemd تولیدی همان سخت‌سازی قبلی را دارد (`ProtectSystem=strict`، `NoNewPrivileges`، `MemoryDenyWriteExecute`، `PrivateTmp`).
- نصب‌کننده هیچ فایل حساسی در مخزن نمی‌سازد و همیشه روی کپی `--dir` کار می‌کند.

### ⬆️ بروزرسانی از v1.2.1

```bash
git pull
sudo bash scripts/install.sh        # همان دستور نصب؛ داده‌ها و رازها حفظ می‌شوند
```

مهاجرت داده‌ای جدیدی لازم نیست (آخرین مهاجرت `0004_orders`). اگر دستی نصب کرده‌اید، فقط `git pull` و `systemctl restart tintin-bot` کافی است.

### ✅ وضعیت آزمون
- `python -m unittest discover -s tests -t .` → **۱۲۶ تست، OK** (۹ تست جدید مخصوص نصب‌کننده)
- تست‌های نصب واقعاً اسکریپت را در پوشهٔ موقت نصب می‌کنند: ساخت `.env`/دیتابیس/رازها، **قابل‌source بودن `.env` با مقادیر دارای فاصله**، حفظ رازها و دیتابیس در آپگرید، ثبت `PUBLIC_BASE_URL`، و رفتار `--uninstall`/`--purge`.
- `shellcheck --severity=warning scripts/install.sh` پاک · `pyflakes app` پاک · `compileall` پاک
- CI روی **Python 3.11 و 3.12** و گردش‌کار امنیتی سبز

### 📌 نکتهٔ سازگاری
- نصب‌کننده به شبکه (GitHub/PyPI/مدیر بسته) و به `sudo` نیاز دارد؛ برای محیط بدون اینترنت `--skip-packages` و مخزن آینهٔ pip را استفاده کنید.
- رمز بکاپ تولیدشده یک‌بار در پایان نصب نمایش داده می‌شود و در `<dir>/.backup-password` (مجوز 600) هم ذخیره می‌شود — **آن را بیرون از سرور نگه دارید**.
