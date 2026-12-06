"""
TinTin VPN Bot - Card-to-Card Gateways
Simple (single card) + Rotating (round-robin multiple cards)
"""
import logging
import uuid
from datetime import datetime, timezone

from app.database import Card, SessionLocal
from app.payments.base import PaymentGateway, PaymentRequest, PaymentResponse, VerifyResponse

logger = logging.getLogger(__name__)


def get_active_cards() -> list[Card]:
    db = SessionLocal()
    try:
        cards = db.query(Card).filter(Card.is_active == True).order_by(Card.usage_count.asc()).all()
        db.expunge_all()
        return cards
    finally:
        db.close()


def get_next_card() -> Card | None:
    """Round-robin: pick least-used active card and increment usage."""
    db = SessionLocal()
    try:
        card = db.query(Card).filter(Card.is_active == True).order_by(Card.usage_count.asc()).first()
        if not card:
            return None
        card.usage_count = (card.usage_count or 0) + 1
        card.last_used_at = datetime.now(timezone.utc)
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

    def __init__(self, card_number: str = "", owner_name: str = "", bank_name: str = ""):
        self.card_number = card_number
        self.owner_name = owner_name
        self.bank_name = bank_name

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        if not self.card_number:
            # Try DB first card
            cards = get_active_cards()
            if cards:
                c = cards[0]
                self.card_number = c.card_number
                self.owner_name = c.owner_name or ""
                self.bank_name = c.bank_name or ""
            else:
                return PaymentResponse(success=False, message="شماره کارت تنظیم نشده است")
        authority = f"card_{req.user_id}_{uuid.uuid4().hex[:8]}"
        return PaymentResponse(
            success=True,
            payment_url=self.card_number,
            authority=authority,
            extra={"card_number": self.card_number, "owner": self.owner_name, "bank": self.bank_name},
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=False, message="کارت‌به‌کارت نیاز به تایید ادمین دارد")


class RotatingCardGateway(PaymentGateway):
    """Rotating cards: each payment uses next card in rotation (VIP)."""
    name = "card_rotating"
    display_name = "کارت‌به‌کارت چرخشی"

    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        card = get_next_card()
        if not card:
            return PaymentResponse(success=False, message="هیچ کارت فعالی تنظیم نشده است")
        authority = f"card_{req.user_id}_{uuid.uuid4().hex[:8]}"
        return PaymentResponse(
            success=True,
            payment_url=card.card_number,
            authority=authority,
            extra={
                "card_number": card.card_number,
                "owner": card.owner_name or "",
                "bank": card.bank_name or "",
                "card_id": card.id,
            },
        )

    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        return VerifyResponse(success=False, message="کارت‌به‌کارت نیاز به تایید ادمین دارد")
