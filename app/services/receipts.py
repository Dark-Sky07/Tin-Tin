"""Manual payment receipt submission, duplicate detection & admin review."""
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import or_

from app.config import settings
from app.database import Payment, Plan, SessionLocal, User, UserConfig

log = logging.getLogger(__name__)

MANUAL_GATEWAYS = {"card_simple", "card_rotating", "crypto_manual"}
TRON_TXID_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class ReceiptResult:
    ok: bool
    message: str
    payment_id: int | None = None
    duplicate_of: int | None = None


def normalize_reference(gateway: str, text: str) -> str | None:
    """Validate & normalize bank tracking number or TRC20 transaction hash."""
    cleaned = re.sub(r"\s+", "", (text or "").strip()).translate(_FA_DIGITS)
    cleaned = cleaned.replace("https://tronscan.org/#/transaction/", "").replace("https://tronscan.io/#/transaction/", "")
    if gateway == "crypto_manual":
        if not TRON_TXID_RE.match(cleaned):
            return None
        return f"trx:{cleaned.lower()}"
    # Bank card-to-card tracking code (شماره پیگیری): 6..24 digits (sometimes alphanumeric ref)
    if re.fullmatch(r"\d{6,24}", cleaned):
        if len(set(cleaned)) == 1:  # e.g. 000000, 111111
            return None
        return f"bank:{cleaned}"
    if re.fullmatch(r"[A-Za-z0-9]{8,40}", cleaned) and any(c.isdigit() for c in cleaned):
        return f"bank:{cleaned.lower()}"
    return None


def ref_hash(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def submit_receipt(
    payment_id: int,
    user_id: int,
    *,
    file_id: str | None = None,
    unique_id: str | None = None,
    receipt_type: str | None = None,
    reference: str | None = None,
    note: str | None = None,
    force: bool = False,
) -> ReceiptResult:
    """Attach receipt/tracking id to a payment and queue it for admin review."""
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if not p:
            return ReceiptResult(False, "پرداخت یافت نشد.")
        if p.user_id != user_id:
            return ReceiptResult(False, "این پرداخت متعلق به حساب شما نیست.")
        if p.gateway not in MANUAL_GATEWAYS:
            return ReceiptResult(False, "این درگاه پرداخت دستی نیست.")
        if p.status in ("paid", "settling"):
            return ReceiptResult(False, "این پرداخت قبلاً تایید شده است.")
        if p.status in ("expired", "failed"):
            return ReceiptResult(False, "این پرداخت بسته شده است؛ لطفاً سفارش جدیدی ثبت کنید.")

        normalized = normalize_reference(p.gateway, reference) if reference else None
        if reference and not normalized:
            if p.gateway == "crypto_manual":
                return ReceiptResult(False, "فرمت TXID معتبر نیست. هش تراکنش ترون باید ۶۴ کاراکتر هگزادسیمال باشد.")
            return ReceiptResult(False, "شماره پیگیری معتبر نیست (۶ تا ۲۴ رقم). لطفاً شماره پیگیری کارت‌به‌کارت را دقیق وارد کنید.")
        if not file_id and not normalized:
            return ReceiptResult(False, "لطفاً تصویر رسید یا کد پیگیری تراکنش را ارسال کنید.")

        # Duplicate receipt image (including forwards: Telegram file_unique_id stays constant)
        if unique_id and not force:
            dup = (
                db.query(Payment)
                .filter(
                    Payment.id != payment_id,
                    Payment.receipt_unique_id == unique_id,
                    Payment.status.in_(("pending", "awaiting_review", "settling", "paid")),
                )
                .order_by(Payment.id.asc())
                .first()
            )
            if dup:
                log.warning("Duplicate receipt image user=%s payment=%s prior_payment=%s", user_id, payment_id, dup.id)
                return ReceiptResult(
                    False,
                    f"⚠️ این تصویر رسید قبلاً برای پرداخت #{dup.id} ارسال شده است. هر رسید فقط یک‌بار قابل استفاده است.",
                    duplicate_of=dup.id,
                )

        h = ref_hash(normalized) if normalized else None
        if h:
            dup = (
                db.query(Payment)
                .filter(
                    Payment.id != payment_id,
                    Payment.receipt_hash == h,
                    Payment.status.in_(("pending", "awaiting_review", "settling", "paid")),
                )
                .order_by(Payment.id.asc())
                .first()
            )
            if dup:
                if not force:
                    return ReceiptResult(
                        False,
                        f"⚠️ این کد پیگیری/TXID قبلاً در پرداخت #{dup.id} ثبت شده و قابل استفاده مجدد نیست.",
                        duplicate_of=dup.id,
                    )
                return ReceiptResult(False, "کد تکراری", duplicate_of=dup.id)

        p.receipt_file_id = file_id or p.receipt_file_id
        p.receipt_unique_id = unique_id or p.receipt_unique_id
        p.receipt_type = receipt_type or p.receipt_type
        p.receipt_note = (note or "")[:500] or None
        if normalized:
            # Keep unverified manual refs out of the unique `provider_ref` index until approved.
            p.extra = {**(p.extra or {}), "manual_ref": normalized}
            p.receipt_hash = h
        p.status = "awaiting_review"
        p.submitted_at = _utcnow_naive()
        p.updated_at = _utcnow_naive()
        db.commit()
        return ReceiptResult(True, f"✅ رسید پرداخت #{payment_id} دریافت شد و در صف بررسی مدیر قرار گرفت.", payment_id=payment_id)
    except Exception:
        db.rollback()
        log.exception("submit_receipt failed for payment %s", payment_id)
        return ReceiptResult(False, "خطا در ثبت رسید؛ لطفاً دوباره تلاش کنید.")
    finally:
        db.close()


def reject_payment(payment_id: int, admin_id: int, reason: str = "") -> tuple[bool, str, int | None]:
    """Reject a manual payment (closes the payment so its ref cannot be reused ambiguously)."""
    from sqlalchemy import update

    db = SessionLocal()
    try:
        claim = db.execute(
            update(Payment)
            .where(Payment.id == payment_id, Payment.status.in_(("pending", "awaiting_review")))
            .values(
                status="failed",
                reviewed_by=admin_id,
                reviewed_at=_utcnow_naive(),
                reject_reason=(reason or "رسید یا اطلاعات تراکنش تایید نشد.")[:300],
                updated_at=_utcnow_naive(),
            )
        )
        if claim.rowcount != 1:
            p = db.get(Payment, payment_id)
            if p and p.status in ("paid", "settling"):
                return False, "این پرداخت هم‌اکنون تایید شده است.", p.user_id
            return False, "این پرداخت قبلاً بررسی شده یا منقضی است.", p.user_id if p else None
        p = db.get(Payment, payment_id)
        uid = p.user_id
        db.commit()
        return True, f"پرداخت #{payment_id} رد شد.", uid
    except Exception:
        db.rollback()
        log.exception("reject_payment failed for %s", payment_id)
        return False, "خطا در رد پرداخت.", None
    finally:
        db.close()


def build_admin_review_summary(payment_id: int) -> dict | None:
    db = SessionLocal()
    try:
        p = db.get(Payment, payment_id)
        if not p:
            return None
        extra = dict(p.extra or {})
        plan = db.get(Plan, extra["plan_id"]) if extra.get("plan_id") else None
        user = db.query(User).filter(User.telegram_id == p.user_id).first()
        warnings = []
        if p.receipt_unique_id:
            prior = db.query(Payment).filter(Payment.id != p.id, Payment.receipt_unique_id == p.receipt_unique_id).count()
            if prior:
                warnings.append(f"این تصویر در {prior} پرداخت دیگر هم دیده شده است!")
        if p.receipt_hash:
            prior = db.query(Payment).filter(Payment.id != p.id, Payment.receipt_hash == p.receipt_hash).count()
            if prior:
                warnings.append(f"این کد پیگیری در {prior} پرداخت دیگر هم ثبت شده است!")
        return {
            "id": p.id,
            "user_id": p.user_id,
            "username": user.username if user else None,
            "gateway": p.gateway,
            "amount": p.amount,
            "status": p.status,
            "plan_name": plan.name if plan else ("شارژ کیف پول" if not extra.get("renew_config_id") else "تمدید سرویس"),
            "ref": p.provider_ref or extra.get("manual_ref"),
            "note": p.receipt_note,
            "file_id": p.receipt_file_id,
            "file_type": p.receipt_type,
            "submitted_at": p.submitted_at,
            "warnings": warnings,
        }
    finally:
        db.close()


async def notify_admins_of_receipt(bot, payment_id: int) -> None:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from app.utils.texts import esc

    info = build_admin_review_summary(payment_id)
    if not info:
        return
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ تایید و تحویل", callback_data=f"adm:approve:{payment_id}"),
            InlineKeyboardButton("❌ رد پرداخت", callback_data=f"adm:reject:{payment_id}"),
        ],
        [InlineKeyboardButton("🔄 بارگذاری مجدد وضعیت", callback_data=f"adm:payview:{payment_id}")],
    ])
    warn_txt = "\n".join(f"🚨 {esc(w)}" for w in info["warnings"])
    if warn_txt:
        warn_txt = "\n" + warn_txt + "\n"
    caption = (
        f"🧾 <b>بررسی پرداخت دستی #{info['id']}</b>\n"
        f"👤 کاربر: <code>{info['user_id']}</code> (@{esc(info['username'] or '-')})\n"
        f"📦 موضوع: {esc(info['plan_name'])}\n"
        f"💰 مبلغ: <b>{int(info['amount']):,}</b> تومان\n"
        f"🏦 درگاه: {esc(info['gateway'])}\n"
        f"🔖 کد پیگیری: <code>{esc(info['ref'] or '-')}</code>\n"
        f"📝 توضیح: {esc(info['note'] or '-')}\n"
        f"وضعیت: <b>{esc(info['status'])}</b>{warn_txt}"
    )
    for admin_id in settings.admin_ids:
        try:
            if info["file_id"] and info["file_type"] == "photo":
                await bot.send_photo(admin_id, photo=info["file_id"], caption=caption[:1024], parse_mode="HTML", reply_markup=kb)
            elif info["file_id"]:
                await bot.send_document(admin_id, document=info["file_id"], caption=caption[:1024], parse_mode="HTML", reply_markup=kb)
            else:
                await bot.send_message(admin_id, caption, parse_mode="HTML", reply_markup=kb)
        except Exception as exc:
            log.warning("Could not notify admin %s of receipt %s: %s", admin_id, payment_id, type(exc).__name__)
