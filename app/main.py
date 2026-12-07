"""TinTin VPN Telegram bot entry point."""
import logging

from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.config import settings
from app.database import init_db
from app.handlers.admin import (
    admin_callback, admin_command, admin_media, admin_text, clear_admin_state,
)
from app.handlers.user import (
    clear_user_state, menu_callback, notify_settled_payment, start, user_media, user_text,
)
from app.services.scheduler import register_jobs
from app.utils.helpers import is_admin
from app.utils.keyboards import main_menu_kb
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
    webhook.set_bot(app.bot)
    app.bot_data["webhook_server"] = webhook
    if settings.CALLBACK_ENABLED:
        started = await webhook.start()
        if not started:
            log.warning("Callback HTTP server did not start; manual 'check payment' button still works.")
    register_jobs(app)
    log.info("TinTin bot v%s started; edition=%s", settings.VERSION, get_edition().value)


async def post_shutdown(app: Application):
    webhook: PaymentWebhookServer | None = app.bot_data.get("webhook_server")
    if webhook:
        await webhook.stop()


async def error_handler(update, context):
    log.error("Telegram update failed: %s", context.error, exc_info=context.error)
    try:
        if update and update.effective_message:
            await update.effective_message.reply_text("⚠️ خطای موقتی رخ داد؛ لطفاً دوباره تلاش کنید یا /start بزنید.")
    except Exception as reply_exc:
        log.debug("could not notify user about the failure: %s", reply_exc)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_admin_state(context)
    clear_user_state(context)
    uid = update.effective_user.id
    await update.message.reply_text("عملیات جاری لغو شد.", reply_markup=main_menu_kb(is_admin(uid)))


async def route_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await admin_text(update, context):
        return
    await user_text(update, context)


async def route_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await admin_media(update, context):
        return
    await user_media(update, context)


def build_application() -> Application:
    app = (
        Application.builder()
        .token(settings.BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel_command))
    for command in ("adminhelp", "diagnose", "health", "addplan", "addpanel", "mapplan", "addcard", "testpanel", "setgateway"):
        app.add_handler(CommandHandler(command, admin_command))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^adm:"))
    app.add_handler(CallbackQueryHandler(menu_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, route_text))
    app.add_handler(MessageHandler((filters.PHOTO | filters.Document.ALL) & ~filters.COMMAND, route_media))
    app.add_error_handler(error_handler)
    return app


def main():
    if not settings.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and configure it.")
    init_db()
    app = build_application()
    app.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=False)


if __name__ == "__main__":
    main()
