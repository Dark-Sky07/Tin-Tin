"""
TinTin VPN Bot - Card-to-Card Gateways
Simple (single card, FREE) + Rotating (round-robin multiple cards, VIP)
"""
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import update

from app.database import Card, SessionLocal
from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse

logger = logging.getLogger(__name__)


def normalize_card_number(raw: str) -> str:
    """Normalize Persian/Arabic digits and strip separators to 16 ASCII digits."""
    if not raw:
        return ""
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return re.sub(r"[\s-]", "", raw.strip().translate(trans))


def is_valid_card_number(raw: str) -> bool:
    num = normalize_card_number(raw)
    return len(num) == 16 and num.isdigit()


def format_card_number(raw: str) -> str:
    num = normalize_card_number(raw)
    return " ".join(num[i:i + 4] for i in range(0, len(num), 4)) if len(num) == 16 else raw


def get_active_cards() -> list[Card]:
    db = SessionLocal()
    try:
        cards = db.query(Card).filter(Card.is_active.is_(True)).order_by(Card.usage_count.asc(), Card.id.asc()).all()
        db.expunge_all()
        return cards
    finally:
        db.close()


def get_next_card() -> Card | None:
    """Atomically pick least-used active card and increment usage (round-robin)."""
    db = SessionLocal()
    try:
        card = (
            db.query(Card)
            .filter(Card.is_active.is_(True))
            .order_by(Card.usage_count.asc(), Card.id.asc())
            .with_for_update(skip_locked=True)
            .first()
        )
        if not card:
            return None
        res = db.execute(
            update(Card)
            .where(Card.id == card.id, Card.usage_count == (card.usage_count or 0))
            .values(usage_count=(card.usage_count or 0) + 1, last_used_at=datetime.now(timezone.utc))
        )
        if res.rowcount != 1:
            db.rollback()
            return None
        db.commit()
        db.refresh(card)
        db.expunge(card)
        return card
    finally:
        db.close()


class SimpleCardGateway(PaymentGateway):
    """Single fixed card number (FREE edition)."""

    name = "card_simple"
    display_name = "کارت‌به‌کارت"
    is_manual = True

    def __init__(self, card_number: str = "", owner_name: str = "", bank_name: str = ""):
        super().__init__(None)
        self.card_number = normalize_card_number(card_number)
        self.owner_name = owner_name
        self.bank_name = bank_name

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.card_number:
            cards = get_active_cards()
            if cards:
                c = cards[0]
                self.card_number = normalize_card_number(c.card_number)
                self.owner_name = c.owner_name or ""
                self.bank_name = c.bank_name or ""
        if not is_valid_card_number(self.card_number):
            return PaymentResponse(success=False, message="شماره کارت معتبری برای پرداخت تنظیم نشده است.")
        authority = f"card_{req.payment_id or req.user_id}_{uuid.uuid4().hex[:8]}"
        return PaymentResponse(
            success=True,
            payment_url=self.card_number,
            authority=authority,
            extra={
                "card_number": self.card_number,
                "card_display": format_card_number(self.card_number),
                "owner": self.owner_name,
                "bank": self.bank_name,
            },
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=False, message="کارت‌به‌کارت پس از ارسال رسید و تأیید مدیر نهایی می‌شود.")


class RotatingCardGateway(PaymentGateway):
    """Rotating cards: each payment uses next card in rotation (VIP)."""

    name = "card_rotating"
    display_name = "کارت‌به‌کارت چرخشی"
    is_manual = True

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        card = get_next_card()
        if not card or not is_valid_card_number(card.card_number):
            return PaymentResponse(success=False, message="هیچ کارت فعال معتبری تنظیم نشده است.")
        num = normalize_card_number(card.card_number)
        authority = f"card_{req.payment_id or req.user_id}_{uuid.uuid4().hex[:8]}"
        return PaymentResponse(
            success=True,
            payment_url=num,
            authority=authority,
            extra={
                "card_number": num,
                "card_display": format_card_number(num),
                "owner": card.owner_name or "",
                "bank": card.bank_name or "",
                "card_id": card.id,
            },
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=False, message="کارت‌به‌کارت پس از ارسال رسید و تأیید مدیر نهایی می‌شود.")
