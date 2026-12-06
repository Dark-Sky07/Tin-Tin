"""TinTin VPN Telegram bot entry point."""
import logging

from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from app.config import settings
from app.database import init_db
from app.handlers.user import check_online_payment, menu_callback, notify_settled_payment, start
from app.handlers.admin import admin_callback, admin_command, admin_text
from app.utils.security import install_log_redaction
from app.webhook import PaymentWebhookServer

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
install_log_redaction()
# Avoid leaking query-string API keys in httpx/httpcore request logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger(__name__)


async def post_init(app: Application):
    from app.licensing import get_edition
    install_log_redaction()
    webhook = PaymentWebhookServer(
        on_settled=lambda pid, settle: notify_settled_payment(app.bot, pid, settle)
    )
    app.bot_data["webhook_server"] = webhook
    if settings.CALLBACK_ENABLED:
        started = await webhook.start()
        if not started:
            log.warning("Callback HTTP server did not start; manual 'check payment' button still works.")
    log.info("TinTin bot v%s started; edition=%s", settings.VERSION, get_edition().value)


async def post_shutdown(app: Application):
    webhook: PaymentWebhookServer | None = app.bot_data.get("webhook_server")
    if webhook:
        await webhook.stop()


async def error_handler(update, context):
    log.error("Telegram update failed: %s", context.error, exc_info=context.error)


def build_application() -> Application:
    app = (
        Application.builder()
        .token(settings.BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("adminhelp", admin_command))
    for command in ("addplan", "addpanel", "mapplan", "addcard", "testpanel", "setgateway", "cancel"):
        app.add_handler(CommandHandler(command, admin_command))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^adm:"))
    app.add_handler(CallbackQueryHandler(menu_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_text))
    app.add_error_handler(error_handler)
    return app


def main():
    if not settings.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and configure it.")
    init_db()
    app = build_application()
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
