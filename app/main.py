"""TinTin VPN Telegram bot entry point."""
import logging
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from app.config import settings
from app.database import init_db
from app.handlers.user import start, menu_callback, check_online_payment
from app.handlers.admin import admin_callback, admin_text, admin_command
from app.utils.helpers import is_admin
from app.utils.security import install_log_redaction

logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
install_log_redaction()
log = logging.getLogger(__name__)

async def post_init(app: Application):
    log.info("TinTin bot started; edition=%s", __import__("app.licensing", fromlist=["get_edition"]).get_edition().value)

async def error_handler(update, context):
    log.exception("Telegram update failed", exc_info=context.error)


def main():
    if not settings.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and configure it.")
    init_db()
    app = Application.builder().token(settings.BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("adminhelp", admin_command))
    for command in ("addplan", "addpanel", "mapplan", "addcard", "testpanel", "setgateway", "cancel"):
        app.add_handler(CommandHandler(command, admin_command))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^adm:"))
    app.add_handler(CallbackQueryHandler(menu_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_text))
    app.add_error_handler(error_handler)
    app.run_polling(allowed_updates=["message", "callback_query"])

if __name__ == "__main__":
    main()
