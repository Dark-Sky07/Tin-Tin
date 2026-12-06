import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

from app.handlers.user import notify_settled_payment
from app.main import build_application, route_media, route_text
from app.services.sales import SettleResult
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
