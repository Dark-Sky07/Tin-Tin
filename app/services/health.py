"""Self-diagnostics for operators: config, license, database, panels, gateways, jobs and backups."""
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import settings
from app.database import Panel, Payment, SessionLocal
from app.licensing import Edition, get_edition
from app.payments.manager import MANUAL_GATEWAYS, is_gateway_enabled, list_available_gateways

OK, WARN, FAIL = "ok", "warn", "fail"
ICONS = {OK: "✅", WARN: "⚠️", FAIL: "❌"}


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""


@dataclass
class HealthReport:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.checks.append(Check(name, status, detail))

    @property
    def worst(self) -> str:
        if any(c.status == FAIL for c in self.checks):
            return FAIL
        if any(c.status == WARN for c in self.checks):
            return WARN
        return OK

    @property
    def counts(self) -> dict[str, int]:
        out = {OK: 0, WARN: 0, FAIL: 0}
        for c in self.checks:
            out[c.status] = out.get(c.status, 0) + 1
        return out

    def as_dict(self) -> dict:
        return {
            "status": self.worst,
            "counts": self.counts,
            "checks": [{"name": c.name, "status": c.status, "detail": c.detail} for c in self.checks],
        }

    def render(self) -> str:
        lines = []
        for c in self.checks:
            icon = ICONS.get(c.status, "•")
            lines.append(f"{icon} <b>{c.name}</b>" + (f": {c.detail}" if c.detail else ""))
        n = self.counts
        header = (
            f"🩺 <b>سلامت سیستم</b>\n\n"
            f"✅ سالم: {n.get(OK, 0)} | ⚠️ هشدار: {n.get(WARN, 0)} | ❌ خطا: {n.get(FAIL, 0)}\n"
        )
        return header + "\n".join(lines)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _check_core() -> list[Check]:
    out: list[Check] = []
    if settings.BOT_TOKEN and ":" in settings.BOT_TOKEN:
        out.append(Check("توکن ربات", OK))
    else:
        out.append(Check("توکن ربات", FAIL, "BOT_TOKEN تنظیم نشده یا نامعتبر است"))
    if settings.ADMIN_ID or settings.admin_ids:
        extra = len(settings.admin_ids) - (1 if settings.ADMIN_ID else 0)
        out.append(Check("مدیران", OK, f"{len(settings.admin_ids)} مدیر" + (f" ({extra} اضافه)" if extra > 0 else "")))
    else:
        out.append(Check("مدیران", FAIL, "ADMIN_ID تنظیم نشده است"))
    if settings.PUBLIC_BASE_URL:
        if settings.PUBLIC_BASE_URL.startswith("https://") or settings.PUBLIC_BASE_URL.startswith("http://localhost"):
            out.append(Check("آدرس عمومی (callback)", OK, settings.PUBLIC_BASE_URL))
        else:
            out.append(Check("آدرس عمومی (callback)", WARN, "برای درگاه‌ها HTTPS توصیه می‌شود"))
    else:
        out.append(Check("آدرس عمومی (callback)", WARN, "PUBLIC_BASE_URL خالی است؛ تأیید خودکار درگاه‌های آنلاین کار نمی‌کند"))
    if settings.SECRET_ENCRYPTION_KEY:
        out.append(Check("کلید رمزنگاری", OK, "از محیط (SECRET_ENCRYPTION_KEY)"))
    else:
        key_file = Path(settings.SECRETS_DIR) / "fernet.key"
        if key_file.exists():
            out.append(Check("کلید رمزنگاری", WARN, "فایل محلی .secrets/fernet.key — برای production آن را به secret manager منتقل و پشتیبان بگیرید"))
        else:
            out.append(Check("کلید رمزنگاری", FAIL, "هیچ کلیدی تنظیم نشده (secrets قابل رمزنگاری نیستند)"))
    has_backup_key = bool(os.getenv("BACKUP_PASSWORD") or os.getenv("BACKUP_KEY"))
    out.append(Check(
        "کلید بکاپ", OK if has_backup_key else WARN,
        "BACKUP_PASSWORD تنظیم شده" if has_backup_key else "تنظیم نشده؛ بکاپ فقط با کلید سرور قابل بازیابی است",
    ))
    return out


def _check_license() -> Check:
    edition = get_edition()
    if edition == Edition.VIP:
        return Check("لایسنس", OK, "VIP فعال")
    if not (settings.LICENSE_PUBLIC_KEY or settings.LICENSE_PUBLIC_KEY_FILE or settings.LICENSE_SERVER_URL):
        return Check("لایسنس", WARN, "نسخه FREE و هیچ ابزار اعتبارسنجی لایسنس تنظیم نشده")
    return Check("لایسنس", WARN, "نسخه FREE (لایسنس VIP فعال نشده)")


def _check_database(report: HealthReport) -> None:
    # Resolve the URL from the *actual* session bind (tests/overrides rebind it).
    url = settings.DATABASE_URL or ""
    try:
        from app.database import SessionLocal
        _db = SessionLocal()
        try:
            bind = _db.get_bind()
            if bind is not None:
                url = str(bind.url)
        finally:
            _db.close()
    except Exception:
        # Diagnostics only: fall back to the configured URL above.
        pass
    if url.startswith("sqlite+memory") or ":memory:" in url:
        report.add("دیتابیس", WARN, "دیتابیس در حافظه (داده‌ها پایدار نیستند)")
        return
    if not url.startswith("sqlite"):
        report.add("دیتابیس", OK, "غیر SQLite")
        return
    path = Path(url.replace("sqlite:///", "", 1))
    if str(path) == ":memory:":
        report.add("دیتابیس", WARN, "دیتابیس در حافظه (داده‌ها پایدار نیستند)")
        return
    if not path.exists():
        report.add("دیتابیس", FAIL, f"فایل یافت نشد: {path}")
        return
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            size_mb = path.stat().st_size / (1024 * 1024)
            if integrity != "ok":
                report.add("دیتابیس", FAIL, f"integrity_check: {integrity}")
            elif size_mb > 2048:
                report.add("دیتابیس", WARN, f"{size_mb:.0f} MB — به سمت PostgreSQL مهاجرت کنید")
            else:
                report.add("دیتابیس", OK, f"{size_mb:.1f} MB، سالم")
        finally:
            conn.close()
    except Exception as exc:
        report.add("دیتابیس", FAIL, f"خطای باز/بازرسی: {type(exc).__name__}")
    from app.database import get_setting
    from app.services.backup import backup_directory

    data_dir = backup_directory()
    backups = sorted(data_dir.glob("tintin_backup_*.tntbak"), key=lambda p: p.stat().st_mtime) if data_dir.exists() else []
    last_status = (get_setting("last_backup_status", "") or "").strip()
    if not backups:
        report.add("بکاپ", WARN, f"هیچ فایل بکاپی در {data_dir} یافت نشد")
    else:
        age_days = (_now() - datetime.fromtimestamp(backups[-1].stat().st_mtime, tz=timezone.utc).replace(tzinfo=None)).days
        report.add("بکاپ", OK if age_days <= 2 else WARN, f"آخرین بکاپ {age_days} روز پیش ({len(backups)} فایل)")
    if last_status.startswith("failed"):
        # The scheduler records failures so a silently broken backup (disk full, bad path)
        # shows up here instead of only in the log.
        report.add("بکاپ خودکار", FAIL, f"آخرین اجرا ناموفق بود ({last_status})")
    try:
        db = SessionLocal()
        try:
            stale = db.query(Payment).filter(
                Payment.status.in_(("settling", "pending", "awaiting_review")),
                Payment.updated_at < _now() - timedelta(hours=6),
            ).count()
            from app.database import Order
            stuck = db.query(Order).filter(Order.status.in_(("provisioning", "provisioned_unsynced"))).count()
            failed = db.query(Payment).filter(Payment.status == "failed", Payment.updated_at > _now() - timedelta(days=1)).count()
        finally:
            db.close()
        report.add(
            "صف پرداخت/سفارش", OK if (stale == 0 and failed == 0) else WARN,
            f"{stale} پرداخت کهنه، {failed} خطای ۲۴ساعت، {stuck} سرویس بدون sync",
        )
    except Exception as exc:
        report.add("صف پرداخت/سفارش", FAIL, f"{type(exc).__name__}")


def build_report() -> HealthReport:
    report = HealthReport()
    for c in _check_core():
        report.add(c.name, c.status, c.detail)
    lic = _check_license()
    report.add(lic.name, lic.status, lic.detail)

    db = SessionLocal()
    try:
        panels = db.query(Panel).all()
        db.expunge_all()
    finally:
        db.close()

    if not panels:
        report.add("پنل‌ها", FAIL, "هیچ پنلی ثبت نشده است")
    else:
        active = [p for p in panels if p.is_active]
        if not active:
            report.add("پنل‌ها", FAIL, "همهٔ پنل‌ها غیرفعال هستند")
        else:
            problems = []
            no_https = [p for p in active if not (p.base_url or "").startswith("https://")]
            no_creds = [p for p in active if not p.api_token and not (p.username and p.password)]
            offline = [p for p in active if (p.status or "") == "offline"]
            if no_https:
                problems.append(f"{len(no_https)} پنل بدون HTTPS")
            if no_creds:
                problems.append(f"{len(no_creds)} پنل بدون اعتبارنامه")
            if offline:
                problems.append(f"{len(offline)} پنل آفلاین")
            status = OK if not problems else (FAIL if no_creds or not active else WARN)
            report.add("پنل‌ها", status, f"{len(active)} فعال از {len(panels)}" + (" — " + "، ".join(problems) if problems else ""))

    gw = list_available_gateways()
    ready = [g for g in gw if g["configured"] and g["enabled"]]
    if not ready:
        report.add("درگاه‌ها", FAIL, "هیچ درگاه پرداختی آماده نیست (فروش غیرفعال می‌شود)")
    else:
        incomplete = [g["name"] for g in gw if g["enabled"] and not g["configured"]]
        report.add(
            "درگاه‌ها", OK if not incomplete else WARN,
            f"{len(ready)} آماده" + (f"، ناقص: {', '.join(incomplete[:4])}" if incomplete else ""),
        )
    manual_enabled = any(is_gateway_enabled(g) for g in MANUAL_GATEWAYS)
    if manual_enabled:
        pending = 0
        db = SessionLocal()
        try:
            pending = db.query(Payment).filter(Payment.status == "awaiting_review").count()
        finally:
            db.close()
        report.add("رسیدهای دستی", OK if pending < 10 else WARN, f"{pending} رسید در انتظار بررسی")

    _check_database(report)

    from app.licensing import has_feature
    report.add("قابلیت‌های VIP", OK if get_edition() == Edition.VIP else WARN,
               f"تیکتینگ={'فعال' if has_feature('tickets') else 'غیرفعال'}، "
               f"کد تخفیف={'فعال' if has_feature('discounts') else 'غیرفعال'}، "
               f"تمدید خودکار={'فعال' if has_feature('auto_renew') else 'غیرفعال'}")
    return report


def quick_preflight() -> tuple[bool, str]:
    """Used by CLI/tests: returns (ok, message) without touching Telegram."""
    report = build_report()
    return report.worst != FAIL, report.render()
