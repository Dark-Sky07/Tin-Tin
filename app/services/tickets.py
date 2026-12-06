"""Support ticket storage & notifications (VIP feature)."""
import logging
from datetime import datetime, timezone

from app.config import settings
from app.database import SessionLocal, Ticket, TicketMessage
from app.utils.texts import esc

log = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_ticket(user_id: int, subject: str, body: str, file_id: str | None = None, file_type: str | None = None) -> int:
    db = SessionLocal()
    try:
        now = _now()
        t = Ticket(user_id=user_id, subject=(subject or body[:60])[:250], message=body, status="open", created_at=now, updated_at=now)
        db.add(t)
        db.flush()
        db.add(TicketMessage(
            ticket_id=t.id, sender_id=user_id, is_admin=False, body=body,
            file_id=file_id, file_type=file_type, created_at=now,
        ))
        db.commit()
        return t.id
    finally:
        db.close()


def add_ticket_message(
    ticket_id: int, sender_id: int, body: str, *, is_admin: bool = False,
    file_id: str | None = None, file_type: str | None = None,
) -> tuple[bool, str, int | None]:
    db = SessionLocal()
    try:
        t = db.get(Ticket, ticket_id)
        if not t:
            return False, "تیکت یافت نشد.", None
        if not is_admin and t.user_id != sender_id:
            return False, "این تیکت متعلق به شما نیست.", None
        if t.status == "closed":
            return False, "این تیکت بسته شده است.", t.user_id
        now = _now()
        db.add(TicketMessage(
            ticket_id=ticket_id, sender_id=sender_id, is_admin=is_admin, body=body,
            file_id=file_id, file_type=file_type, created_at=now,
        ))
        if is_admin:
            t.status = "answered"
            t.admin_reply = body
        else:
            t.status = "open"
        t.updated_at = now
        uid = t.user_id
        db.commit()
        return True, "پیام ثبت شد.", uid
    finally:
        db.close()


def set_ticket_status(ticket_id: int, status: str, actor_id: int, is_admin: bool = False) -> tuple[bool, int | None]:
    db = SessionLocal()
    try:
        t = db.get(Ticket, ticket_id)
        if not t or (not is_admin and t.user_id != actor_id):
            return False, None
        t.status = status
        t.updated_at = _now()
        db.commit()
        return True, t.user_id
    finally:
        db.close()


def list_user_tickets(user_id: int, limit: int = 10) -> list[Ticket]:
    db = SessionLocal()
    try:
        rows = db.query(Ticket).filter(Ticket.user_id == user_id).order_by(Ticket.updated_at.desc()).limit(limit).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def list_open_tickets(limit: int = 20) -> list[Ticket]:
    db = SessionLocal()
    try:
        rows = db.query(Ticket).filter(Ticket.status != "closed").order_by(Ticket.updated_at.asc()).limit(limit).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def get_ticket(ticket_id: int, user_id: int | None = None) -> tuple[Ticket | None, list[TicketMessage]]:
    db = SessionLocal()
    try:
        t = db.get(Ticket, ticket_id)
        if not t or (user_id is not None and t.user_id != user_id):
            return None, []
        msgs = db.query(TicketMessage).filter(TicketMessage.ticket_id == ticket_id).order_by(TicketMessage.id.asc()).all()
        db.expunge_all()
        return t, msgs
    finally:
        db.close()


async def notify_admins_new_ticket(bot, ticket_id: int) -> None:
    t, msgs = get_ticket(ticket_id)
    if not t:
        return
    text = (
        f"🎟 <b>تیکت پشتیبانی #{t.id}</b>\n"
        f"👤 کاربر: <code>{t.user_id}</code>\n"
        f"📌 موضوع: {esc(t.subject or '-')}\n"
        f"📝 آخرین پیام: {esc(msgs[-1].body[:600] if msgs else t.message[:600])}"
    )
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("📨 مشاهده و پاسخ", callback_data=f"adm:tview:{t.id}")]])
    for aid in settings.admin_ids:
        try:
            await bot.send_message(aid, text, parse_mode="HTML", reply_markup=kb)
        except Exception:
            log.warning("Could not notify admin %s about ticket %s", aid, ticket_id)
