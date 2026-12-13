"""
Built-in HTTP callback / IPN / healthcheck server (runs in the bot's asyncio loop).

Browser redirects are NEVER treated as payment proof: every callback re-verifies
server-to-server with the provider API before atomic settlement.
"""
import html
import json
import logging
from typing import Any, Awaitable, Callable

from aiohttp import web
from sqlalchemy import text

from app.config import settings
from app.database import Payment, SessionLocal, get_setting
from app.payments.crypto import NowPaymentsGateway, PlisioGateway
from app.services.sales import SettleResult, verify_online_payment

logger = logging.getLogger(__name__)

SettledCallback = Callable[[int, SettleResult], Awaitable[None]]

_PAGE_TMPL = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>نتیجه پرداخت - {bot}</title>
<style>body{{font-family:Tahoma,Vazirmatn,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}}
.card{{background:#1e293b;padding:32px;border-radius:16px;max-width:420px;text-align:center;box-shadow:0 10px 30px rgba(0,0,0,.3)}}
h2{{margin-top:0}}.ok{{color:#4ade80}}.warn{{color:#facc15}}.err{{color:#f87171}}
a.btn{{display:inline-block;margin-top:18px;padding:12px 22px;background:#38bdf8;color:#0f172a;text-decoration:none;border-radius:10px;font-weight:bold}}</style>
</head><body><div class="card"><h2 class="{cls}">{title}</h2><p>{msg}</p><a class="btn" href="https://t.me/{username}">بازگشت به ربات تلگرام</a></div></body></html>"""


def render_result_page(title: str, message: str, cls: str = "warn") -> str:
    return _PAGE_TMPL.format(
        bot=html.escape(settings.BOT_NAME),
        cls=cls,
        title=html.escape(title),
        msg=html.escape(message),
        username=html.escape(settings.BOT_USERNAME.lstrip("@")),
    )


async def _request_data(request: web.Request, raw: bytes) -> dict[str, Any]:
    data: dict[str, Any] = {k: v for k, v in request.query.items()}
    ctype = request.headers.get("Content-Type", "").lower()
    if raw:
        if "json" in ctype:
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    data.update(parsed)
            except (ValueError, UnicodeDecodeError):
                pass
        elif "form" in ctype or request.method == "POST":
            try:
                form = await request.post()
                for k, v in form.items():
                    if isinstance(v, str):
                        data[k] = v
            except Exception:
                # Not form-encoded (e.g. JSON IPN) - the caller re-parses the raw body.
                pass
    return data


def _detach(p: Payment | None) -> Payment | None:
    """Return an ORM Payment that is safe to read after its session is closed."""
    if p is None:
        return None
    from sqlalchemy import inspect as sa_inspect
    if sa_inspect(p).detached:
        return p
    from sqlalchemy.orm import Session
    session = Session.object_session(p)
    if session is not None:
        session.expunge(p)
    return p


def _find_payment(gateway: str, data: dict[str, Any]) -> tuple[Payment | None, str]:
    """Locate payment and cross-check authority/order fields against DB (never trust caller)."""
    order_keys = ("order_id", "orderId", "clientrefid", "clientRefId")
    db = SessionLocal()
    try:
        p: Payment | None = None
        if gateway == "zarinpal":
            auth = str(data.get("Authority") or data.get("authority") or "")
            if data.get("Status") and str(data.get("Status")).upper() != "OK":
                p = db.query(Payment).filter(Payment.gateway == gateway, Payment.authority == auth).first()
                return _detach(p), "cancelled"
            p = db.query(Payment).filter(Payment.gateway == gateway, Payment.authority == auth).first() if auth else None
        elif gateway == "payir":
            token = str(data.get("token") or "")
            p = db.query(Payment).filter(Payment.gateway == gateway, Payment.authority == token).first() if token else None
            if p and str(data.get("status") or "1") != "1":
                return _detach(p), "cancelled"
        elif gateway == "nextpay":
            oid = str(data.get("order_id") or "")
            tid = str(data.get("trans_id") or "")
            if oid.isdigit():
                p = db.get(Payment, int(oid))
                if p and (p.gateway != gateway or str(p.authority) != tid):
                    return None, "mismatch"
        elif gateway == "idpay":
            oid = str(data.get("order_id") or "")
            tid = str(data.get("id") or "")
            if oid.isdigit():
                p = db.get(Payment, int(oid))
                if p and (p.gateway != gateway or str(p.authority) != tid):
                    return None, "mismatch"
                if p and str(data.get("status") or "") not in ("", "10", "100"):
                    return _detach(p), "cancelled"
        elif gateway == "zibal":
            track = str(data.get("trackId") or "")
            oid = str(data.get("orderId") or "")
            if track:
                p = db.query(Payment).filter(Payment.gateway == gateway, Payment.authority == track).first()
            if p and oid and oid != str(p.id):
                return None, "mismatch"
            if p and str(data.get("success") or "1") != "1":
                return _detach(p), "cancelled"
        elif gateway == "payping":
            cid = ""
            for k in order_keys:
                if data.get(k):
                    cid = str(data[k])
                    break
            code = str(data.get("code") or "")
            refid = str(data.get("refid") or data.get("refId") or "").strip()
            if cid.isdigit():
                p = db.get(Payment, int(cid))
                if p and (p.gateway != gateway or str(p.authority) != code):
                    return None, "mismatch"
                if p and refid:
                    extra = dict(p.extra or {})
                    extra["refid"] = refid
                    if data.get("cardnumber"):
                        extra["callback_card_number"] = str(data["cardnumber"])
                    p.extra = extra
                    db.commit()
        elif gateway in ("nowpayments", "plisio"):
            txn = str(data.get("payment_id") if gateway == "nowpayments" else data.get("txn_id") or "")
            if txn:
                p = db.query(Payment).filter(Payment.gateway == gateway, Payment.authority == txn).first()
        if p is not None:
            _ = (p.id, p.status, p.gateway, p.authority, p.extra)
            db.expunge(p)
        return p, ""
    finally:
        db.close()


class PaymentWebhookServer:
    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        on_settled: SettledCallback | None = None,
    ):
        self.host = host if host is not None else settings.CALLBACK_HOST
        self.port = port if port is not None else settings.CALLBACK_PORT
        self.on_settled = on_settled
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=1024 * 1024)
        app.router.add_get("/healthz", self.healthz)
        app.router.add_route("*", "/callback/{gateway}", self.gateway_callback)
        # The panel is always mounted; every /admin request re-reads web_panel_enabled so
        # turning it on/off in the Telegram console takes effect immediately (a start-time
        # decision would leave a freshly enabled panel dark and a disabled one reachable
        # until the next restart).
        from app.web.admin import register as register_web_panel

        register_web_panel(app)
        if get_setting("web_panel_enabled", "0") == "1":
            logger.info("Web admin panel enabled at /admin")
        else:
            logger.info("Web admin panel mounted but disabled (web_panel_enabled=0)")
        return app

    def set_bot(self, bot) -> None:
        """Let the admin panel push Telegram notifications after web actions."""
        self._bot = bot

    @property
    def bot(self):
        return getattr(self, "_bot", None)

    async def start(self) -> bool:
        if self._runner is not None:
            return True
        try:
            self._runner = web.AppRunner(self.build_app(), access_log=None)
            await self._runner.setup()
            for app_obj in (self._runner.app,):
                if getattr(self, "_bot", None) is not None:
                    app_obj["tintin_bot"] = self._bot
            self._site = web.TCPSite(self._runner, self.host, self.port)
            await self._site.start()
            logger.info("Payment callback/health server listening on %s:%s", self.host, self.port)
            return True
        except OSError as exc:
            logger.error("Could not bind callback server on %s:%s: %s", self.host, self.port, exc)
            self._runner = None
            return False

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    async def healthz(self, request: web.Request) -> web.Response:
        try:
            db = SessionLocal()
            try:
                db.execute(text("SELECT 1"))
            finally:
                db.close()
            return web.json_response({"status": "ok", "version": settings.VERSION})
        except Exception:
            logger.exception("Healthcheck DB probe failed")
            return web.json_response({"status": "unhealthy"}, status=503)

    async def gateway_callback(self, request: web.Request) -> web.Response:
        gateway = request.match_info["gateway"].lower()
        raw = await request.read()
        data = await _request_data(request, raw)
        is_ipn = gateway in ("nowpayments", "plisio") and request.method == "POST"

        if gateway == "nowpayments" and is_ipn:
            ipn_secret = get_setting("nowpayments_ipn_secret", "")
            sig = request.headers.get("x-nowpayments-sig", "")
            if not ipn_secret:
                logger.warning("Rejected NowPayments IPN: nowpayments_ipn_secret is not configured")
                return web.json_response({"ok": False, "error": "ipn_secret_not_configured"}, status=400)
            verified_payload = NowPaymentsGateway.verify_ipn_signature(raw, sig, ipn_secret)
            if verified_payload is None:
                logger.warning("Rejected NowPayments IPN with invalid signature")
                return web.json_response({"ok": False, "error": "invalid_signature"}, status=401)
            data.update(verified_payload)

        if gateway == "plisio" and is_ipn:
            api_key = get_setting("plisio_api", settings.PLISIO_API_KEY)
            vhash = str(data.get("verify_hash") or "")
            if "json" in request.headers.get("Content-Type", "").lower():
                checked = PlisioGateway.verify_callback_signature(raw, vhash, api_key)
                if checked is None:
                    logger.warning("Rejected Plisio JSON IPN with invalid verify_hash")
                    return web.json_response({"ok": False, "error": "invalid_signature"}, status=401)
                data.update(checked)
            elif not vhash:
                return web.json_response({"ok": False, "error": "missing_verify_hash"}, status=401)

        payment, state = await _run_in_executor(_find_payment, gateway, data)
        if is_ipn:
            if not payment:
                return web.json_response({"ok": False, "error": "not_found"}, status=404)
            outcome = await verify_online_payment(payment.id, force=True)
            if outcome.settle and outcome.settle.changed and self.on_settled:
                await self.on_settled(payment.id, outcome.settle)
            return web.json_response({"ok": True, "paid": outcome.already_paid or bool(outcome.settle and outcome.settle.changed)})

        if not payment or state == "mismatch":
            return web.Response(
                text=render_result_page("پرداخت نامعتبر", "اطلاعات بازگشت با هیچ سفارش معتبری مطابقت ندارد.", "err"),
                content_type="text/html", status=400,
            )
        if state == "cancelled":
            return web.Response(
                text=render_result_page("پرداخت لغو شد", "تراکنش توسط شما لغو شد یا ناموفق بود. می‌توانید از ربات دوباره تلاش کنید.", "warn"),
                content_type="text/html",
            )
        if payment.status == "paid":
            return web.Response(
                text=render_result_page("پرداخت تأیید شد ✅", "پرداخت شما قبلاً ثبت شده است. جزئیات در ربات تلگرام ارسال شده است.", "ok"),
                content_type="text/html",
            )

        outcome = await verify_online_payment(payment.id, force=True)
        if outcome.settle and outcome.settle.changed:
            if self.on_settled:
                await self.on_settled(payment.id, outcome.settle)
            title, msg, cls = "پرداخت با موفقیت تأیید شد ✅", "سفارش شما ثبت شد؛ نتیجه و لینک سرویس در ربات برایتان ارسال می‌شود.", "ok"
        elif outcome.already_paid:
            title, msg, cls = "پرداخت تأیید شد ✅", "پرداخت شما ثبت شده است. به ربات بازگردید.", "ok"
        else:
            reason = outcome.verify.message if outcome.verify else (outcome.settle.message if outcome.settle else "پرداخت هنوز تأیید نشده است.")
            title, msg, cls = "در انتظار تأیید", reason, "warn"
        return web.Response(text=render_result_page(title, msg, cls), content_type="text/html")


async def _run_in_executor(func, *args):
    import asyncio
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, func, *args)
