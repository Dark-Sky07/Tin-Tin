# TinTin VPN Bot v1.4.1

**تاریخ انتشار:** 2026-12-06 · **نوع:** سخت‌سازی زیرساخت (پس از v1.4.0)

## 🔒 نشت راز در build داکر

فایل `.dockerignore` وجود نداشت. هر `docker build` تمام موارد زیر را به دیمن داکر می‌فرستاد و در
لایه‌های کش نگه می‌داشت:

- `.env` (توکن ربات، کلید رمزنگاری، رمز کلیدهای درگاه)
- `data/` (دیتابیس SQLite مشتریان)
- `backups/` (بکاپ رمزنگاری‌شدهٔ دیتابیس)
- `.secrets/` (کلید Fernet تولیدشده)

حالا context ساخت فقط شامل `app/`، `alembic/`، `alembic.ini`، `requirements.txt` و اسکریپت health است.

## 🩺 healthcheck که واقعاً سلامت را می‌سنجد

`HEALTHCHECK` قبلی این بود:

```dockerfile
CMD python -c "import os,sys; sys.exit(0 if os.getenv('BOT_TOKEN') else 1)"
```

یعنی یک کانتینر با حلقهٔ مرده و `BOT_TOKEN` تنظیم‌شده **healthy** گزارش می‌شد. حالا:

```dockerfile
CMD ["python", "scripts/healthcheck.py"]
```

که `/healthz` را صدا می‌زند (یک `SELECT 1` واقعی) و در حالت `CALLBACK_ENABLED=0` صریحاً و با پیام
مناسب fallback می‌کند.

## 🔧 pool اتصال

`QueuePool` پیش‌فرض (۵ + ۱۰) با ۱۴۲ نقطهٔ `SessionLocal()` و چند `asyncio.to_thread` می‌توانست به سقف
بخورد. حالا ۲۰ + ۳۰ با `pool_pre_ping=True` و `pool_timeout=30`.

## ✅ CI

- `pyflakes app scripts alembic` (قبلاً فقط `app`)
- job جدید `Docker image builds` که تصویر را می‌سازد و probe را اجرا می‌کند

## ⬆️ ارتقا

بدون تغییر اسکیما و بدون مهاجرت:

```bash
git pull && pip install -r requirements.txt
docker compose up -d --build     # یا: systemctl restart tintin-bot
```
