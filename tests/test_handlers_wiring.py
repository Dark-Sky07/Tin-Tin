import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

from app.handlers.user import notify_settled_payment
from app.main import build_application, route_media, route_text
from app.services.sales import SettleResult
from app.database import get_or_create_user
from tests.helpers import temp_db


class HandlerWiringTests(unittest.IsolatedAsyncioTestCase):
    def test_application_registers_all_routes(self):
        with patch("app.config.settings.BOT_TOKEN", "123456:ABCDEF_fake_token_for_wiring_test"):
            app = build_application()
        cmds = set()
        patterns = []
        has_text = False
        has_media = False
        for handlers in app.handlers.values():
            for h in handlers:
                if isinstance(h, CommandHandler):
                    cmds.update(h.commands)
                elif isinstance(h, CallbackQueryHandler):
                    patterns.append(getattr(h, "pattern", None))
                elif isinstance(h, MessageHandler):
                    from datetime import datetime
                    from telegram import Chat, Message, PhotoSize, Update as TgUpdate, User as TgUser
                    now = datetime.now()
                    chat = Chat(1, "private")
                    usr = TgUser(1, False, "Test")
                    txt_upd = TgUpdate(1, message=Message(1, now, chat, from_user=usr, text="12345678"))
                    img_upd = TgUpdate(2, message=Message(
                        2, now, chat, from_user=usr,
                        photo=[PhotoSize("f1", "u1", 10, 10, 100)],
                    ))
                    if h.check_update(txt_upd):
                        has_text = True
                    if h.check_update(img_upd):
                        has_media = True
        self.assertTrue({"start", "cancel", "adminhelp"}.issubset(cmds))
        self.assertTrue(has_text, "user/admin text inputs must be routed")
        self.assertTrue(has_media, "receipt photo/document uploads must be routed")
        self.assertEqual(len(patterns), 2)

    async def test_route_text_falls_through_to_user_when_admin_idle(self):
        upd = MagicMock()
        ctx = MagicMock()
        with patch("app.main.admin_text", new=AsyncMock(return_value=False)) as a, \
             patch("app.main.user_text", new=AsyncMock(return_value=True)) as u:
            await route_text(upd, ctx)
            a.assert_awaited_once()
            u.assert_awaited_once()

    async def test_route_media_falls_through_to_user(self):
        upd = MagicMock()
        ctx = MagicMock()
        with patch("app.main.admin_media", new=AsyncMock(return_value=False)), \
             patch("app.main.user_media", new=AsyncMock(return_value=True)) as u:
            await route_media(upd, ctx)
            u.assert_awaited_once()

    async def test_notify_settled_payment_uses_existing_order_not_new_purchase(self):
        bot = AsyncMock()
        settle = SettleResult(True, 42, 7, "paid", order_id=99)
        prov_res = SimpleNamespace(ok=True, message="ok", config=None)
        with patch("app.handlers.user.provision_order", new=AsyncMock(return_value=prov_res)) as prov, \
             patch("app.handlers.user.deliver_order_if_needed", new=AsyncMock(return_value=True)) as dl, \
             patch("app.services.sales.purchase_plan", new=AsyncMock()) as legacy:
            await notify_settled_payment(bot, 55, settle)
            prov.assert_awaited_once_with(99)
            dl.assert_awaited_once_with(bot, 99)
            legacy.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class CallbackOwnershipTests(unittest.IsolatedAsyncioTestCase):
    """A callback token seen in a forwarded message must not act on someone else's data."""

    async def _balance_payment(self, owner_id: int, amount: float, plan_id: int) -> int:
        from datetime import datetime

        from app.database import Payment, Plan, SessionLocal, get_or_create_user
        from app.services.sales import add_balance

        get_or_create_user(owner_id, f"u{owner_id}", f"User {owner_id}")
        add_balance(owner_id, amount, type_="charge", description="test seed")
        db = SessionLocal()
        try:
            plan = db.query(Plan).filter(Plan.id == plan_id).first()
            if plan is None:
                plan = Plan(id=plan_id, name="Test", price=100_000, days=30, traffic_gb=10, is_active=True)
                db.add(plan)
                db.commit()
            pay = Payment(
                user_id=owner_id, amount=100_000, gateway="balance", status="pending",
                extra={"plan_id": plan_id}, created_at=datetime.utcnow(),
            )
            db.add(pay)
            db.commit()
            db.refresh(pay)
            return pay.id
        finally:
            db.close()

    async def test_baldopay_refuses_foreign_payment_and_keeps_balance(self):
        from app.database import SessionLocal, Payment, User, get_or_create_user
        from app.handlers.user import menu_callback

        with temp_db():
            victim_id, attacker_id = 9001, 9002
            pid = await self._balance_payment(victim_id, 500_000, plan_id=910)
            get_or_create_user(attacker_id, f"u{attacker_id}", f"User {attacker_id}")
            # Guard: the payment really is a pending balance purchase for the victim.
            db = SessionLocal()
            try:
                self.assertEqual(db.get(Payment, pid).user_id, victim_id)
            finally:
                db.close()

            update = MagicMock()
            update.callback_query.from_user.id = attacker_id
            update.callback_query.data = f"pay:baldopay:{pid}"
            update.callback_query.answer = AsyncMock()
            context = MagicMock()

            with patch("app.handlers.user._safe_edit", new=AsyncMock()) as edit:
                await menu_callback(update, context)

            # The attacker is told off, nothing is edited, and no money moved.
            update.callback_query.answer.assert_awaited()
            self.assertIn("متعلق به شما نیست", update.callback_query.answer.await_args.args[0])
            edit.assert_not_awaited()

            db = SessionLocal()
            try:
                self.assertEqual(db.get(Payment, pid).status, "pending",
                                 "a foreign callback must not settle the payment")
                self.assertEqual(db.query(User).filter(User.telegram_id == victim_id).one().balance, 500_000)
                self.assertEqual(db.query(User).filter(User.telegram_id == attacker_id).one().balance, 0)
            finally:
                db.close()

    async def test_baldopay_still_works_for_the_owner(self):
        from app.database import SessionLocal, Payment, User
        from app.handlers.user import menu_callback

        with temp_db():
            pid = await self._balance_payment(9101, 500_000, plan_id=911)

            update = MagicMock()
            update.callback_query.from_user.id = 9101
            update.callback_query.data = f"pay:baldopay:{pid}"
            update.callback_query.answer = AsyncMock()
            context = MagicMock()

            with patch("app.handlers.user._safe_edit", new=AsyncMock()), \
                 patch("app.handlers.user.notify_settled_payment", new=AsyncMock()):
                await menu_callback(update, context)

            db = SessionLocal()
            try:
                self.assertEqual(db.get(Payment, pid).status, "paid")
                self.assertEqual(db.query(User).filter(User.telegram_id == 9101).one().balance, 400_000)
            finally:
                db.close()


class MalformedCallbackTests(unittest.IsolatedAsyncioTestCase):
    """callback_data is user-controlled: garbage in it must not crash or confuse the bot."""

    async def test_user_callback_with_non_numeric_id_is_answered_politely(self):
        from app.handlers.user import menu_callback

        with temp_db():
            update = MagicMock()
            update.callback_query.from_user.id = 5001
            update.callback_query.data = "cfg:view:not-a-number"
            update.callback_query.answer = AsyncMock()
            context = MagicMock()

            await menu_callback(update, context)     # must not raise
            update.callback_query.answer.assert_awaited()
            args = update.callback_query.answer.await_args
            self.assertIn("معتبر نیست", args.args[0])

    async def test_admin_callback_with_garbage_id_is_answered(self):
        from app.handlers.admin import admin_callback

        with temp_db():
            update = MagicMock()
            update.callback_query.from_user.id = 777
            update.callback_query.data = "adm:panelview:xyz"
            update.callback_query.answer = AsyncMock()
            context = MagicMock()
            context.bot.send_message = AsyncMock()
            with patch("app.handlers.admin.is_admin", return_value=True):
                await admin_callback(update, context)      # must not raise
            update.callback_query.answer.assert_awaited()

    async def test_valid_callback_still_works(self):
        from app.handlers.user import menu_callback

        with temp_db():
            get_or_create_user(5002, "u", "U")
            update = MagicMock()
            update.callback_query.from_user.id = 5002
            update.callback_query.data = "menu:main"
            update.callback_query.answer = AsyncMock()
            with patch("app.handlers.user._safe_edit", new=AsyncMock()) as edit:
                await menu_callback(update, MagicMock())
            edit.assert_awaited()
