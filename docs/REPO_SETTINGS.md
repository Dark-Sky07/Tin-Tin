# تنظیمات پیشنهادی صفحهٔ مخزن (GitHub)

> این پنل فقط با دسترسی *Administration* قابل ویرایش است. توکن فعلی اجازهٔ آن را ندارد؛ این تنظیمات را
> در **Settings → General** مخزن انجام دهید (یک‌بار).

## Description (توضیح مخزن)

```
Self-hosted Telegram bot for selling VPN subscriptions — verified payments, idempotent provisioning, auto-renewal, encrypted backups and admin console.
```

## Website (آدرس سایت)

```
https://github.com/Dark-Sky07/Tin-Tin/releases/latest
```

## Topics (تگ‌ها)

```
telegram-bot
vpn
marzban
3x-ui
x-ui
pasarguard
python
sqlalchemy
telegram
zarinpal
crypto-payments
subscription
backup
alembic
```

## دستور `gh` (اگر توکن با دسترسی admin داشتید)

```bash
gh api -X PATCH repos/Dark-Sky07/Tin-Tin \
  -f description="Self-hosted Telegram bot for selling VPN subscriptions — verified payments, idempotent provisioning, auto-renewal, encrypted backups and admin console." \
  -f homepage="https://github.com/Dark-Sky07/Tin-Tin/releases/latest"

gh api -X PUT repos/Dark-Sky07/Tin-Tin/topics \
  -H "Accept: application/vnd.github+json" \
  -f names='["telegram-bot","vpn","marzban","3x-ui","x-ui","pasarguard","python","sqlalchemy","telegram","zarinpal","crypto-payments","subscription","backup","alembic"]'
```

## تنظیمات دیگر که پیشنهاد می‌شود

| گزینه | مقدار پیشنهادی | مسیر |
|---|---|---|
| Releases | ✅ فعال | Settings → General → Features |
| Issues | ✅ فعال | همان‌جا |
| Discussions | اختیاری (پرسش‌های نصب) | همان‌جا |
| Social preview | تصویر لوگو/بنر (۱۲۰۰×۶۳۰) | Settings → General → Social preview |
| Merge strategy | Allow merge commits فقط | Settings → General → Pull Requests |
| Default branch | `main` | Settings → Branches |
| Branch protection | نیازمند review + وضعیت CI سبز | Settings → Branches → Add rule |

> بعد از ارسال فایل لوگو: `docs/branding/logo.png` را بسازید و در README خط `<img>` کامنت‌شده را فعال کنید
> (بالای فایل، بخش «جایگاه لوگو»). همان تصویر را می‌توانید برای Social preview هم بارگذاری کنید.
