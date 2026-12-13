"""Web admin panel routes.

Security model
--------------
* Only reachable when ``web_panel_enabled=1`` (turned on from the Telegram admin
  console, so a fresh install exposes nothing).
* Credentials are scrypt-hashed; sessions are HMAC-signed cookies that are revoked
  when the password changes (see app/web/auth.py).
* Every state-changing request requires the CSRF token from the session.
* No secrets are ever rendered: panels show masked credentials, settings show whether
  a value is set (not the value), and encryption keys are never sent to the browser.

The panel is mounted on the existing callback server (same aiohttp app), so there is
nothing extra to run or expose.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote

from aiohttp import web
from sqlalchemy import String, func

from app.config import settings
from app.database import (
    Order, Panel, Payment, Plan, SessionLocal, Ticket, User,
    UserConfig, get_setting, set_setting,
)
from app.web import auth
from app.web.templates import (
    E, badge, dt, error_page, login_page, money, page,
)

log = logging.getLogger(__name__)

SESSION_KEY = web.RequestKey("session", object)  # request-scoped storage key

PANEL_TYPES = ("marzban", "phoenix", "alireza", "pasarguard", "xui", "3x-ui", "alireza_xui")


# ───────────────────────────────────────────── plumbing ─────────────────────────────────────
def _csrf_from(request: web.Request) -> str:
    return request.headers.get(auth.CSRF_HEADER, "") or request.headers.get("X-Csrf-Token", "")


def _redirect(where: str, kind: str = "ok", msg: str = "") -> web.Response:
    url = where
    if msg:
        sep = "&" if "?" in where else "?"
        url = f"{where}{sep}flash={quote(kind)}&msg={quote(msg)}"
    raise web.HTTPFound(url)


def _flashes(request: web.Request) -> list[tuple[str, str]]:
    kind = request.query.get("flash", "")
    msg = request.query.get("msg", "")
    if kind in ("ok", "err", "info") and msg:
        return [(kind, msg)]
    return []


def _session(request: web.Request) -> auth.Session:
    return request[SESSION_KEY]


@web.middleware
async def auth_middleware(request: web.Request, handler):
    """Gate every /admin route: master switch, then session cookie."""
    path = request.path
    if not path.startswith("/admin"):
        return await handler(request)

    # Checked per request (not at server start) so "turn the panel off" takes effect
    # immediately and a disabled panel really is dark.
    if not auth.panel_enabled():
        raise web.HTTPForbidden(text="پنل وب غیرفعال است. از کنسول تلگرام: تنظیمات ← پنل وب",
                                content_type="text/html")

    if path in ("/admin/login", "/admin/setup"):
        return await handler(request)

    username, password_hash = auth.load_credentials()
    if not password_hash:
        if path != "/admin/setup":
            raise web.HTTPFound("/admin/setup")
        return await handler(request)

    session = auth.read_session(request.cookies.get(auth.COOKIE_NAME), password_hash)
    if session is None:
        if path == "/admin/logout":
            raise web.HTTPFound("/admin/login")
        nxt = quote(str(request.rel_url))
        raise web.HTTPFound(f"/admin/login?next={nxt}")

    request[SESSION_KEY] = session
    # CSRF for non-GET requests (forms send it in the body, fetch in a header)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        supplied = _csrf_from(request)
        if not supplied:
            try:
                body = await request.post()
                supplied = str(body.get("csrf", ""))
            except Exception:  # noqa: BLE001 - malformed bodies simply fail CSRF
                supplied = ""
        if not auth.verify_csrf(session, supplied):
            raise web.HTTPForbidden(
                text=error_page(403, "توکن امنیتی نامعتبر یا منقضی است؛ صفحه را دوباره باز کنید."),
                content_type="text/html")
    return await handler(request)


def _response(code: int, msg: str) -> web.Response:
    return web.Response(text=error_page(code, msg), content_type="text/html", status=code)


def _request_is_secure(request: web.Request) -> bool:
    """Trust the proxy's X-Forwarded-Proto: TLS usually terminates in front of us."""
    if request.secure:
        return True
    forwarded = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return False


_INSECURE_WARNED = False


def _warn_once_if_plaintext(request: web.Request) -> None:
    """Log once (not per request) when an admin logs in over plain HTTP.

    Without TLS the admin password and the session cookie travel in clear text; the docs
    say to use HTTPS, but a silent misconfiguration is worse than a loud one.
    """
    global _INSECURE_WARNED
    if _INSECURE_WARNED or _request_is_secure(request):
        return
    _INSECURE_WARNED = True
    log.warning("Web panel is served over plain HTTP (%s). Put it behind HTTPS: the admin "
                "password and session cookie are otherwise sent in clear text.", request.host)


def _cookie_samesite() -> str:
    """Cross-site frames need SameSite=None; plain hosting keeps the stricter Lax."""
    return "None" if settings.WEB_PANEL_EMBEDDABLE else "Lax"


def _set_session_cookie(response: web.Response, request: web.Request, token: str) -> None:
    # SameSite=None is only honoured together with Secure, so an embedded panel must be
    # served over HTTPS (a reverse proxy setting X-Forwarded-Proto, or PUBLIC_BASE_URL).
    same_site = _cookie_samesite()
    secure = _request_is_secure(request) or same_site == "None"
    response.set_cookie(auth.COOKIE_NAME, token, max_age=auth.SESSION_TTL, httponly=True,
                        samesite=same_site, secure=secure, path="/admin")


def _clear_session_cookie(response: web.Response, request: web.Request) -> None:
    response.del_cookie(auth.COOKIE_NAME, path="/admin",
                        samesite=_cookie_samesite(),
                        secure=_request_is_secure(request) or _cookie_samesite() == "None")


def _frame_headers() -> dict[str, str]:
    """Clickjacking protection: DENY unless the operator explicitly opts out."""
    if settings.WEB_PANEL_EMBEDDABLE:
        # No X-Frame-Options at all, plus a CSP frame-ancestors wildcard so both
        # classic and CSP-aware browsers accept the embed.
        return {"Content-Security-Policy": "frame-ancestors *"}
    return {"X-Frame-Options": "DENY"}


def _html(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, content_type="text/html", status=status,
                        headers={"Cache-Control": "no-store",
                                 "Referrer-Policy": "no-referrer", **_frame_headers()})


def _path_int(request: web.Request, key: str) -> int:
    """Parse a numeric path segment; a non-numeric id is a client error, never a 500."""
    raw = request.match_info.get(key, "")
    if not str(raw).isdigit():
        raise web.HTTPNotFound(text=error_page(404, "شناسهٔ درخواستی معتبر نیست."),
                               content_type="text/html")
    return int(raw)


def _q(request: web.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.query_string).items()}


# ───────────────────────────────────────────── login / logout ───────────────────────────────
async def login_get(request: web.Request) -> web.Response:
    _, password_hash = auth.load_credentials()
    if not password_hash:
        raise web.HTTPFound("/admin/setup")
    return _html(login_page(info=request.query.get("info", ""),
                            error=request.query.get("error", "")))


async def login_post(request: web.Request) -> web.Response:
    form = await request.post()
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))

    allowed, retry = auth.login_allowed()
    if not allowed:
        return _html(login_page(error=f"تلاش‌های ناموفق زیاد بود؛ {retry} ثانیه صبر کنید."), 429)

    stored_user, password_hash = auth.load_credentials()
    if not password_hash:
        raise web.HTTPFound("/admin/setup")
    user_ok = hmac.compare_digest(username, stored_user)
    pass_ok = auth.verify_password(password, password_hash)
    if not (user_ok and pass_ok):
        auth.record_login_failure()
        # Log only which *category* failed: never the supplied password, and never a
        # variable named like one (CodeQL cannot tell a boolean from a secret).
        log.warning(
            "Web panel: failed login for %r — %s",
            username[:32],
            "unknown account" if not user_ok else "wrong password",
        )
        if not user_ok:
            # The account name is not a secret and guessing it gains nothing: the
            # password still has to match, and failures are rate-limited either way.
            msg = f"نام کاربری «{username}» وجود ندارد. نام کاربری این پنل «{stored_user}» است."
        else:
            msg = "رمز عبور درست نیست."
        return _html(login_page(error=msg, username=username if user_ok else stored_user), 401)

    auth.clear_login_failures()
    _warn_once_if_plaintext(request)
    token, session = auth.issue_session(stored_user, password_hash)
    resp = web.HTTPFound("/admin")
    _set_session_cookie(resp, request, token)
    log.info("Web panel: login from %s", request.remote)
    raise resp


def _setup_allowed(request: web.Request) -> bool:
    """Allow first-run setup only from the machine itself or a trusted proxy.

    Otherwise anyone who reaches a freshly enabled panel before the owner does could
    set the admin password and take the installation over.
    """
    if settings.WEB_PANEL_SETUP_TRUST_PROXY:
        return True
    peer = (request.transport.get_extra_info("peername") if request.transport else None) or ("", 0)
    return peer[0] in ("127.0.0.1", "::1", "localhost")


async def _reject_untrusted_setup(request: web.Request) -> web.Response | None:
    if _setup_allowed(request):
        return None
    log.warning("Refused /admin/setup from %s: set the admin password from the Telegram "
                "console (تنظیمات ← پنل وب ← تغییر رمز) or from the server itself.",
                request.remote)
    return _html(login_page(setup=True, error=(
        "برای امنیت، ساخت حساب اولیه فقط از خود سرور یا کنسول تلگرام انجام می‌شود. "
        "از ربات تلگرام: تنظیمات ← 🌐 پنل وب مدیریت ← 🔑 تغییر نام کاربری/رمز."
    )), 403)


async def setup_get(request: web.Request) -> web.Response:
    _, password_hash = auth.load_credentials()
    if password_hash:
        raise web.HTTPFound("/admin/login")
    if not auth.panel_enabled():
        return _response(403, "پنل وب غیرفعال است. از کنسول تلگرام: تنظیمات ← پنل وب")
    blocked = await _reject_untrusted_setup(request)
    if blocked is not None:
        return blocked
    return _html(login_page(setup=True))


async def setup_post(request: web.Request) -> web.Response:
    _, password_hash = auth.load_credentials()
    if password_hash:
        raise web.HTTPFound("/admin/login")
    if not auth.panel_enabled():
        return _response(403, "پنل وب غیرفعال است.")
    blocked = await _reject_untrusted_setup(request)
    if blocked is not None:
        return blocked
    form = await request.post()
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    password2 = str(form.get("password2", ""))
    if password != password2:
        return _html(login_page(setup=True, error="دو رمز یکسان نیستند.", username=username), 400)
    try:
        auth.save_credentials(username, password)
    except auth.AuthError as exc:
        return _html(login_page(setup=True, error=str(exc), username=username), 400)

    auth.clear_login_failures()
    _warn_once_if_plaintext(request)
    username, password_hash = auth.load_credentials()
    token, _ = auth.issue_session(username, password_hash)
    resp = web.HTTPFound("/admin")
    _set_session_cookie(resp, request, token)
    log.info("Web panel: created admin user %r", username)
    raise resp


async def logout(request: web.Request) -> web.Response:
    resp = web.HTTPFound("/admin/login?info=" + quote("از حساب خارج شدید."))
    _clear_session_cookie(resp, request)
    raise resp


# ───────────────────────────────────────────── dashboard ────────────────────────────────────
def _revenue(db, days: int) -> float:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    total = (db.query(func.coalesce(func.sum(Payment.amount), 0.0))
             .filter(Payment.status == "paid", Payment.paid_at >= since).scalar())
    return float(total or 0.0)


async def dashboard(request: web.Request) -> web.Response:
    session = _session(request)
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        users = db.query(func.count(User.id)).scalar() or 0
        active = (db.query(func.count(UserConfig.id))
                  .filter(UserConfig.status == "active", UserConfig.expire_at > now).scalar() or 0)
        pending = (db.query(func.count(Payment.id))
                   .filter(Payment.status.in_(("awaiting_review", "pending"))).scalar() or 0)
        failed_orders = (db.query(func.count(Order.id))
                         .filter(Order.status.in_(("failed", "provisioned_unsynced"))).scalar() or 0)
        open_tickets = (db.query(func.count(Ticket.id)).filter(Ticket.status != "closed").scalar() or 0)
        rev_24, rev_7, rev_30 = _revenue(db, 1), _revenue(db, 7), _revenue(db, 30)

        # last 7 days chart
        series = []
        for offset in range(6, -1, -1):
            day_start = (now - timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = day_start + timedelta(days=1)
            amount = (db.query(func.coalesce(func.sum(Payment.amount), 0.0))
                      .filter(Payment.status == "paid", Payment.paid_at >= day_start,
                              Payment.paid_at < day_end).scalar()) or 0
            series.append((day_start.strftime("%m-%d"), float(amount)))
        peak = max([v for _, v in series] + [1.0])

        recent_payments = (db.query(Payment).order_by(Payment.id.desc()).limit(8).all())
        recent_orders = (db.query(Order).order_by(Order.id.desc()).limit(6).all())
        user_names = {u.id: (u.username or u.first_name or str(u.telegram_id))
                      for u in db.query(User).filter(User.id.in_([p.user_id for p in recent_payments])).all()} \
            if recent_payments else {}
    finally:
        db.close()

    cards = f"""
    <div class="grid">
      <div class="card"><h3>درآمد ۲۴ ساعت</h3><div class="kpi">{money(rev_24)}</div></div>
      <div class="card"><h3>درآمد ۷ روز</h3><div class="kpi">{money(rev_7)}</div></div>
      <div class="card"><h3>درآمد ۳۰ روز</h3><div class="kpi">{money(rev_30)}</div></div>
      <div class="card"><h3>کاربران</h3><div class="kpi">{users:,}</div></div>
      <div class="card"><h3>سرویس‌های فعال</h3><div class="kpi">{active:,}</div></div>
      <div class="card"><h3>در انتظار بررسی</h3><div class="kpi">{pending:,}</div>
        <div class="small"><a href="/admin/payments?status=awaiting_review">مشاهدهٔ صف →</a></div></div>
      <div class="card"><h3>سفارش‌های نیازمند اقدام</h3><div class="kpi">{failed_orders:,}</div>
        <div class="small"><a href="/admin/orders?status=attention">مشاهده →</a></div></div>
      <div class="card"><h3>تیکت‌های باز</h3><div class="kpi">{open_tickets:,}</div></div>
    </div>"""

    bars = "".join(
        f'<div class="col"><b style="height:{max(3, int(v / peak * 100))}%" title="{v:,.0f} تومان"></b>'
        f'<span>{E(label)}</span></div>'
        for label, v in series
    )

    pay_rows = "".join(
        f"<tr><td class='mono'>#{p.id}</td><td>{E(p.gateway)}</td>"
        f"<td>{money(p.amount)}</td><td>{badge(p.status)}</td><td>{dt(p.created_at)}</td>"
        f"<td>{E(user_names.get(p.user_id, str(p.user_id)))}</td></tr>"
        for p in recent_payments
    ) or "<tr><td colspan='6' class='muted'>پرداختی ثبت نشده است.</td></tr>"

    order_rows = "".join(
        f"<tr><td class='mono'>#{o.id}</td><td class='mono'>{E(o.panel_username or '—')}</td>"
        f"<td>{badge(o.status)}</td><td>{dt(o.updated_at)}</td></tr>"
        for o in recent_orders
    ) or "<tr><td colspan='4' class='muted'>سفارشی ثبت نشده است.</td></tr>"

    body = f"""
    {cards}
    <div class="card" style="margin-top:14px">
      <h3>درآمد ۷ روز گذشته</h3>
      <div class="chart">{bars}</div>
    </div>
    <div class="grid" style="grid-template-columns:2fr 1fr;margin-top:14px">
      <div class="card">
        <h3>آخرین پرداخت‌ها</h3>
        <div class="table-wrap"><table>
          <tr><th>#</th><th>درگاه</th><th>مبلغ</th><th>وضعیت</th><th>زمان</th><th>کاربر</th></tr>
          {pay_rows}
        </table></div>
      </div>
      <div class="card">
        <h3>آخرین سفارش‌ها</h3>
        <div class="table-wrap"><table>
          <tr><th>#</th><th>نام کاربری پنل</th><th>وضعیت</th><th>زمان</th></tr>
          {order_rows}
        </table></div>
      </div>
    </div>"""
    return _html(page(title="داشبورد", body=body, active="/admin", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


# ───────────────────────────────────────────── payments ─────────────────────────────────────
async def payments(request: web.Request) -> web.Response:
    session = _session(request)
    q = _q(request)
    status = q.get("status", "awaiting_review")
    page_no = max(1, int(q.get("p", "1") or 1))
    per = 25
    db = SessionLocal()
    try:
        query = db.query(Payment)
        if status and status != "all":
            if status == "review":
                query = query.filter(Payment.status.in_(("awaiting_review", "pending")))
            else:
                query = query.filter(Payment.status == status)
        total = query.count()
        rows = (query.order_by(Payment.id.desc())
                .offset((page_no - 1) * per).limit(per).all())
        names = {u.id: (u.username or u.first_name or str(u.telegram_id))
                 for u in db.query(User).filter(User.id.in_([r.user_id for r in rows])).all()} if rows else {}
    finally:
        db.close()

    tabs = [
        ("review", "🧾 صف بررسی"), ("paid", "✅ پرداخت‌شده"), ("failed", "✖ رد‌شده"),
        ("settling", "⏳ در حال تسویه"), ("all", "همه"),
    ]
    tab_html = "".join(
        f'<a class="btn small {"primary" if key == status else ""}" '
        f'href="/admin/payments?status={key}">{label}</a>'
        for key, label in tabs
    )
    trs = ""
    for p in rows:
        actions = ""
        if p.status in ("awaiting_review", "pending"):
            actions = (
                f'<form class="inline" method="post" action="/admin/payments/{p.id}/approve" '
                f'data-confirm="پرداخت #{p.id} تأیید و سفارش ساخته شود؟">'
                f'<input type="hidden" name="csrf" value="{E(session.csrf)}">'
                f'<button class="btn small primary" type="submit">تأیید</button></form> '
                f'<form class="inline" method="post" action="/admin/payments/{p.id}/reject" '
                f'data-confirm="پرداخت #{p.id} رد شود؟">'
                f'<input type="hidden" name="csrf" value="{E(session.csrf)}">'
                f'<input type="hidden" name="reason" value="رد از پنل وب">'
                f'<button class="btn small danger" type="submit">رد</button></form>'
            )
        receipt = "🧾" if p.receipt_file_id else ("—")
        dash = '<span class="muted">—</span>'
        trs += (
            f"<tr><td class='mono'>#{p.id}</td>"
            f"<td>{E(names.get(p.user_id, str(p.user_id)))}</td>"
            f"<td>{E(p.gateway)}</td><td>{money(p.amount)}</td>"
            f"<td>{badge(p.status)}</td><td class='small'>{E(p.provider_ref or '—')}</td>"
            f"<td class='mono'>{receipt}</td><td>{dt(p.created_at)}</td>"
            f"<td style='white-space:nowrap'>{actions or dash}</td></tr>"
        )
    if not trs:
        trs = "<tr><td colspan='9' class='muted'>موردی پیدا نشد.</td></tr>"
    pages = max(1, (total + per - 1) // per)
    pager = ""
    if pages > 1:
        pager = "<div style='margin-top:10px;display:flex;gap:6px;flex-wrap:wrap'>" + "".join(
            f'<a class="btn small {"primary" if n == page_no else ""}" '
            f'href="/admin/payments?status={status}&p={n}">{n}</a>'
            for n in range(1, min(pages, 12) + 1)
        ) + "</div>"

    body = f"""
    <div class="row" style="margin-bottom:12px">{tab_html}</div>
    <div class="card"><div class="table-wrap"><table>
      <tr><th>#</th><th>کاربر</th><th>درگاه</th><th>مبلغ</th><th>وضعیت</th>
          <th>مرجع درگاه</th><th>رسید</th><th>زمان</th><th>اقدام</th></tr>
      {trs}
    </table></div>{pager}
    <p class="small muted" style="margin-top:10px">تأیید پرداخت همان مسیر اتمی و idempotent ربات را اجرا می‌کند
    (کیف پول یک‌بار شارژ و سفارش یک‌بار ساخته می‌شود) و کاربر در تلگرام مطلع می‌شود.</p>
    </div>"""
    return _html(page(title=f"پرداخت‌ها ({total})", body=body, active="/admin/payments",
                      user=session.username, csrf=session.csrf, flashes=_flashes(request),
                      version=settings.VERSION))


async def payment_action(request: web.Request) -> web.Response:
    """Approve / reject a payment from the web panel (same code path as the bot)."""
    session = _session(request)
    pid = _path_int(request, "pid")
    action = request.match_info["action"]
    admin_id = sorted(settings.admin_ids)[0] if settings.admin_ids else 0

    if action == "approve":
        from app.handlers.user import notify_settled_payment
        from app.services.sales import confirm_payment

        # No ref_number here on purpose: manual receipts keep their ref in extra["manual_ref"]
        # so a web approval never collides with the gateway (gateway, provider_ref) unique index.
        result = await asyncio.to_thread(confirm_payment, pid, reviewed_by=admin_id)
        if not result.changed:
            return _redirect("/admin/payments", "err", result.message or "تأیید انجام نشد.")
        bot = request.app.get("tintin_bot")
        if bot is not None:
            try:
                await notify_settled_payment(bot, pid, result)
            except Exception:  # noqa: BLE001 - settlement already committed; never undo it
                log.exception("Web panel: notification for payment %s failed", pid)
        log.info("Web panel: payment #%s approved by %r", pid, session.username)
        return _redirect("/admin/payments", "ok", f"پرداخت #{pid} تأیید شد؛ تسویه و تحویل انجام می‌شود.")

    form = await request.post()
    reason = str(form.get("reason", "")).strip() or "رد از پنل وب"
    from app.services.receipts import reject_payment

    ok, msg, uid = await asyncio.to_thread(reject_payment, pid, admin_id, reason)
    bot = request.app.get("tintin_bot")
    if ok and bot is not None and uid:
        try:
            await bot.send_message(
                uid,
                f"❌ <b>پرداخت #{pid} تأیید نشد</b>\n\nدلیل: {E(reason)}\n\n"
                "اگر وجهی واریز کرده‌اید، از بخش پشتیبانی پیام دهید تا بررسی شود.",
                parse_mode="HTML",
            )
        except Exception:  # noqa: BLE001 - notification failure must not undo the rejection
            log.exception("Web panel: could not notify user %s about rejection", uid)
    log.info("Web panel: payment #%s rejected by %r", pid, session.username)
    return _redirect("/admin/payments", "ok" if ok else "err", msg)


# ───────────────────────────────────────────── orders ───────────────────────────────────────
async def orders(request: web.Request) -> web.Response:
    session = _session(request)
    q = _q(request)
    filt = q.get("status", "attention")
    db = SessionLocal()
    try:
        query = db.query(Order)
        if filt == "attention":
            query = query.filter(Order.status.in_(("failed", "provisioned_unsynced")))
        elif filt != "all":
            query = query.filter(Order.status == filt)
        rows = query.order_by(Order.id.desc()).limit(50).all()
    finally:
        db.close()

    tabs = [("attention", "⚠ نیازمند اقدام"), ("active", "✅ فعال"), ("all", "همه")]
    tab_html = "".join(
        f'<a class="btn small {"primary" if key == filt else ""}" href="/admin/orders?status={key}">{label}</a>'
        for key, label in tabs
    )
    trs = ""
    dash = '<span class="muted">—</span>'
    for o in rows:
        actions = ""
        if o.status == "failed":
            actions += (
                f'<form class="inline" method="post" action="/admin/orders/{o.id}/retry" '
                f'data-confirm="ساخت مجدد سفارش #{o.id}؟"><input type="hidden" name="csrf" value="{E(session.csrf)}">'
                f'<button class="btn small primary" type="submit">تلاش مجدد</button></form> '
            )
        if o.status in ("failed", "provisioned_unsynced"):
            actions += (
                f'<form class="inline" method="post" action="/admin/orders/{o.id}/refund" '
                f'data-confirm="مبلغ سفارش #{o.id} به کیف پول برگردد؟"><input type="hidden" name="csrf" value="{E(session.csrf)}">'
                f'<button class="btn small danger" type="submit">عودت</button></form>'
            )
        trs += (
            f"<tr><td class='mono'>#{o.id}</td><td class='mono'>#{o.payment_id}</td>"
            f"<td>{E(o.panel_username or '—')}</td><td>{badge(o.status)}</td>"
            f"<td class='mono'>{o.attempts}</td>"
            f"<td class='small muted'>{E((o.last_error or '—')[:70])}</td>"
            f"<td>{dt(o.updated_at)}</td>"
            f"<td style='white-space:nowrap'>{actions or dash}</td></tr>"
        )
    if not trs:
        trs = "<tr><td colspan='8' class='muted'>موردی پیدا نشد.</td></tr>"
    body = f"""
    <div class="row" style="margin-bottom:12px">{tab_html}</div>
    <div class="card"><div class="table-wrap"><table>
      <tr><th>#</th><th>پرداخت</th><th>کاربر پنل</th><th>وضعیت</th><th>تلاش</th>
          <th>آخرین خطا</th><th>زمان</th><th>اقدام</th></tr>
      {trs}
    </table></div></div>"""
    return _html(page(title="سفارش‌ها", body=body, active="/admin/orders",
                      user=session.username, csrf=session.csrf, flashes=_flashes(request),
                      version=settings.VERSION))


async def order_action(request: web.Request) -> web.Response:
    oid = _path_int(request, "oid")
    action = request.match_info["action"]
    if action == "retry":
        from app.services.orders import provision_order, retry_order

        if not await asyncio.to_thread(retry_order, oid):
            return _redirect("/admin/orders", "err", f"سفارش #{oid} قابل تلاش مجدد نیست.")
        result = await provision_order(oid)
        bot = request.app.get("tintin_bot")
        if result.ok and bot is not None:
            from app.services.orders import deliver_order_if_needed

            await deliver_order_if_needed(bot, oid)
        return _redirect("/admin/orders", "ok" if result.ok else "err",
                         result.message or ("سفارش ساخته شد." if result.ok else "ساخت سفارش ناموفق بود."))

    from app.services.orders import compensate_order

    ok = await asyncio.to_thread(compensate_order, oid, reason="refund from web panel")
    return _redirect("/admin/orders", "ok" if ok else "err",
                     f"سفارش #{oid} به کیف پول عودت شد." if ok else "عودت انجام نشد (وضعیت اجازه نمی‌دهد).")


# ───────────────────────────────────────────── users ────────────────────────────────────────
async def users(request: web.Request) -> web.Response:
    session = _session(request)
    q = _q(request)
    search = q.get("q", "").strip()
    db = SessionLocal()
    try:
        query = db.query(User)
        if search:
            like = f"%{search}%"
            query = query.filter(
                (User.username.ilike(like)) | (User.first_name.ilike(like))
                | (User.referral_code.ilike(like))
                | (func.cast(User.telegram_id, String).like(like))
            )
        rows = query.order_by(User.id.desc()).limit(60).all()
        cfg_counts = dict(db.query(UserConfig.user_id, func.count(UserConfig.id))
                          .filter(UserConfig.user_id.in_([u.id for u in rows]))
                          .group_by(UserConfig.user_id).all()) if rows else {}
    finally:
        db.close()
    trs = "".join(
        f"<tr><td class='mono'>#{u.id}</td><td class='mono'>{u.telegram_id}</td>"
        f"<td>{E(u.username or '—')}</td><td>{E(u.first_name or '—')}</td>"
        f"<td>{money(u.balance)}</td><td>{money(u.total_spent)}</td>"
        f"<td class='mono'>{cfg_counts.get(u.id, 0)}</td>"
        f"<td>{'⛔' if u.is_banned else '✅'}</td><td>{dt(u.last_seen)}</td>"
        f"<td class='mono'>{E(u.referral_code or '—')}</td></tr>"
        for u in rows
    ) or "<tr><td colspan='10' class='muted'>کاربری پیدا نشد.</td></tr>"
    body = f"""
    <form class="card" method="get" action="/admin/users" style="display:flex;gap:10px;align-items:end;margin-bottom:12px">
      <div><label for="f-q">جستجو (نام، یوزرنیم، آیدی یا کد معرف)</label>
        <input id="f-q" name="q" value="{E(search)}" placeholder="مثلاً 123456789"></div>
      <button class="btn primary" type="submit">جستجو</button>
    </form>
    <div class="card"><div class="table-wrap"><table>
      <tr><th>#</th><th>تلگرام</th><th>یوزرنیم</th><th>نام</th><th>موجودی</th><th>خرج کل</th>
          <th>سرویس</th><th>وضعیت</th><th>آخرین بازدید</th><th>کد معرف</th></tr>
      {trs}
    </table></div><p class="small muted" style="margin-top:10px">ویرایش موجودی/مسدودسازی از کنسول تلگرام
    (کاربران ← انتخاب کاربر) انجام می‌شود تا ممیزی کامل در همان‌جا بماند.</p></div>"""
    return _html(page(title="کاربران", body=body, active="/admin/users", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


# ───────────────────────────────────────────── panels ───────────────────────────────────────
def _mask(value: str) -> str:
    value = value or ""
    if not value:
        return "<span class='muted'>—</span>"
    return f"<span class='mono'>••••{E(value[-4:])}</span>" if len(value) > 4 else "<span class='mono'>••••</span>"


async def panels(request: web.Request) -> web.Response:
    session = _session(request)
    db = SessionLocal()
    try:
        rows = db.query(Panel).order_by(Panel.priority.desc(), Panel.id).all()
        info = [
            {
                "id": p.id, "name": p.name, "type": p.panel_type, "url": p.base_url,
                "active": bool(p.is_active), "status": p.status or "unknown",
                "users": p.current_users or 0, "max": p.max_users or 0,
                "priority": p.priority, "checked": p.last_check,
                "tok": _mask(p.api_token or ""), "user_m": _mask(p.username or ""),
                "https": (p.base_url or "").startswith("https://"),
            }
            for p in rows
        ]
    finally:
        db.close()
    trs = "".join(
        f"<tr><td class='mono'>#{p['id']}</td><td>{E(p['name'])}</td><td class='mono'>{E(p['type'])}</td>"
        f"<td class='mono small'>{E(p['url'])} {'🔒' if p['https'] else '⚠️'}</td>"
        f"<td>{'✅' if p['active'] else '⛔'}</td><td>{badge(p['status'])}</td>"
        f"<td>{p['users']}/{p['max'] or '∞'}</td><td>{p['priority']}</td>"
        f"<td class='mono'>{p['tok']}</td><td>{dt(p['checked'])}</td></tr>"
        for p in info
    ) or "<tr><td colspan='10' class='muted'>پنلی ثبت نشده است.</td></tr>"
    body = f"""
    <div class="card"><div class="table-wrap"><table>
      <tr><th>#</th><th>نام</th><th>نوع</th><th>آدرس</th><th>فعال</th><th>وضعیت</th>
          <th>کاربر</th><th>اولویت</th><th>توکن</th><th>آخرین بررسی</th></tr>
      {trs}
    </table></div>
    <p class="small muted" style="margin-top:10px">🔒 = HTTPS · اعتبارنامه‌ها فقط ماسک‌شده نمایش داده می‌شوند
    (رمزها هیچ‌وقت به مرورگر فرستاده نمی‌شوند). افزودن/ویرایش پنل از ویزارد تلگرام انجام می‌شود.</p></div>"""
    return _html(page(title="پنل‌ها", body=body, active="/admin/panels", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


# ───────────────────────────────────────────── plans ────────────────────────────────────────
async def plans(request: web.Request) -> web.Response:
    session = _session(request)
    db = SessionLocal()
    try:
        rows = db.query(Plan).order_by(Plan.sort_order, Plan.id).all()
        plans_info = [
            {"id": p.id, "name": p.name, "price": p.price, "days": p.days,
             "traffic": p.traffic_gb, "proto": p.protocol, "active": p.is_active,
             "disc": p.discount_percent}
            for p in rows
        ]
    finally:
        db.close()
    trs = ""
    for p in plans_info:
        trs += (
            f"<tr><td class='mono'>#{p['id']}</td><td>{E(p['name'])}</td>"
            f"<td><input form='plan{p['id']}' name='price' value='{p['price']:.0f}' style='width:120px'></td>"
            f"<td><input form='plan{p['id']}' name='days' value='{p['days']}' style='width:80px'></td>"
            f"<td><input form='plan{p['id']}' name='traffic_gb' value='{p['traffic']:.0f}' style='width:90px'></td>"
            f"<td><input form='plan{p['id']}' name='discount_percent' value='{p['disc']:.0f}' style='width:80px'></td>"
            f"<td class='mono'>{E(p['proto'] or '—')}</td>"
            f"<td><form id='plan{p['id']}' method='post' action='/admin/plans/{p['id']}'>"
            f"<input type='hidden' name='csrf' value='{E(session.csrf)}'>"
            f"<input type='hidden' name='active' value='{'0' if p['active'] else '1'}'>"
            f"<button class='btn small {'danger' if p['active'] else 'primary'}' type='submit'>"
            f"{'غیرفعال' if p['active'] else 'فعال'}</button></form></td></tr>"
        )
    if not trs:
        trs = "<tr><td colspan='8' class='muted'>پلنی ثبت نشده است.</td></tr>"
    body = f"""
    <div class="card"><div class="table-wrap"><table>
      <tr><th>#</th><th>نام</th><th>قیمت (تومان)</th><th>روز</th><th>ترافیک (GB)</th>
          <th>تخفیف %</th><th>پروتکل</th><th>وضعیت</th></tr>
      {trs}
    </table></div>
    <form class="row" method="post" action="/admin/plans" style="margin-top:14px">
      <input type="hidden" name="csrf" value="{E(session.csrf)}">
      <div><label for="f-name">نام پلن جدید</label><input id="f-name" name="name" required minlength="2"></div>
      <div><label for="f-price">قیمت (تومان)</label><input id="f-price" name="price" type="number" min="1000" required></div>
      <div><label for="f-days">مدت (روز)</label><input id="f-days" name="days" type="number" min="1" value="30" required></div>
      <div><label for="f-traffic_gb">ترافیک (GB)</label><input id="f-traffic_gb" name="traffic_gb" type="number" min="1" value="50" required></div>
      <div><label for="f-protocol">پروتکل</label><select id="f-protocol" name="protocol">
        <option value="vless">vless</option><option value="vmess">vmess</option>
        <option value="trojan">trojan</option><option value="shadowsocks">shadowsocks</option>
      </select></div>
      <button class="btn primary" type="submit">افزودن پلن</button>
    </form></div>"""
    return _html(page(title="پلن‌ها", body=body, active="/admin/plans", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


PLAN_PROTOCOLS = ("vless", "vmess", "trojan", "shadowsocks")


async def plan_create(request: web.Request) -> web.Response:
    form = await request.post()
    try:
        name = str(form.get("name", "")).strip()
        price = float(form.get("price", 0))
        days = int(form.get("days", 30))
        traffic = float(form.get("traffic_gb", 50))
        protocol = str(form.get("protocol", "vless")).strip()[:32]
        if protocol not in PLAN_PROTOCOLS:
            protocol = "vless"
    except (TypeError, ValueError):
        return _redirect("/admin/plans", "err", "مقادیر پلن نامعتبر است.")
    if not name or price < 1000 or days < 1 or traffic < 1:
        return _redirect("/admin/plans", "err", "نام، قیمت (حداقل ۱۰۰۰ تومان)، مدت و ترافیک را درست وارد کنید.")
    db = SessionLocal()
    try:
        max_sort = db.query(func.coalesce(func.max(Plan.sort_order), 0)).scalar() or 0
        db.add(Plan(name=name[:128], price=price, days=days, traffic_gb=traffic,
                    protocol=protocol, is_active=True, sort_order=int(max_sort) + 1))
        db.commit()
    finally:
        db.close()
    return _redirect("/admin/plans", "ok", f"پلن «{name}» ساخته شد.")


async def plan_update(request: web.Request) -> web.Response:
    pid = _path_int(request, "pid")
    form = await request.post()
    db = SessionLocal()
    try:
        plan = db.get(Plan, pid)
        if plan is None:
            return _redirect("/admin/plans", "err", "پلن پیدا نشد.")
        new_name = str(form.get("name", "")).strip()
        if new_name:
            plan.name = new_name[:128]
        new_protocol = str(form.get("protocol", "")).strip()[:32]
        if new_protocol in PLAN_PROTOCOLS:
            plan.protocol = new_protocol
        for field, caster, minimum in (("price", float, 1000), ("days", int, 1),
                                       ("traffic_gb", float, 1), ("discount_percent", float, 0)):
            raw = form.get(field)
            if raw not in (None, ""):
                try:
                    value = caster(raw)
                except (TypeError, ValueError):
                    continue
                if field == "discount_percent":
                    setattr(plan, field, max(0.0, min(100.0, value)))
                elif value >= minimum:
                    setattr(plan, field, value)
        if "active" in form:
            plan.is_active = str(form.get("active")) == "1"
        db.commit()
    finally:
        db.close()
    return _redirect("/admin/plans", "ok", f"پلن #{pid} ذخیره شد.")


# ───────────────────────────────────────────── settings ─────────────────────────────────────
# Mirrors the keys the Telegram console manages (app/handlers/admin.py SETTINGS_ITEMS)
# plus the two numeric wallet limits. Keep this list and the bot's list in sync: the
# hygiene test below compares them so a web form can never write a key the bot ignores.
EDITABLE_SETTINGS = [
    ("support_username", "آیدی پشتیبانی (بدون @)", "text", False),
    ("welcome_text", "متن خوش‌آمدگویی", "textarea", False),
    ("usdt_rate", "نرخ دلار/تتر به تومان", "number", False),
    ("wallet_min_charge", "حداقل شارژ کیف پول (تومان)", "number", False),
    ("wallet_max_charge", "حداکثر شارژ کیف پول (تومان)", "number", False),
    ("referral_percent", "درصد پاداش زیرمجموعه‌گیری", "number", False),
    ("referral_min_amount", "حداقل خرید برای پاداش معرف (تومان)", "number", False),
    ("terms_of_service", "متن قوانین استفاده", "textarea", False),
    ("privacy_policy", "متن حریم خصوصی", "textarea", False),
    ("refund_policy", "متن سیاست بازپرداخت", "textarea", False),
]
# Non-text switches the bot reads as "1"/"0"; rendered as checkboxes, never free text.
TOGGLE_SETTINGS = [
    ("card_to_card_enabled", "کارت‌به‌کارت"),
    ("crypto_enabled", "پرداخت ارزی (USDT)"),
    ("referral_enabled", "زیرمجموعه‌گیری"),
    ("referral_first_only", "پاداش فقط اولین خرید"),
]
NUMERIC_SETTINGS = {key for key, _, kind, _ in EDITABLE_SETTINGS if kind == "number"}
SECRET_FLAGS = [
    ("zarinpal_merchant", "کلید زرین‌پال"),
    ("payir_api", "کلید Pay.ir"),
    ("nextpay_api", "کلید NextPay"),
    ("idpay_api", "کلید IDPay"),
    ("zibal_api", "کلید زیبال"),
    ("payping_api", "کلید PayPing"),
    ("nowpayments_api", "کلید NowPayments"),
    ("plisio_api", "کلید Plisio"),
]


async def settings_page(request: web.Request) -> web.Response:
    session = _session(request)
    def _field(key: str, label: str, kind: str) -> str:
        # label[for] + input[id] so tapping the caption focuses the field (and screen
        # readers announce them together).
        fid = f"set-{key}"
        head = f"<div><label for='{fid}'>{E(label)}</label>"
        if kind == "textarea":
            return f"{head}<textarea id='{fid}' name='{key}' rows='3'>{E(get_setting(key, ''))}</textarea></div>"
        return (f"{head}<input id='{fid}' name='{key}' "
                f"type='{'number' if kind == 'number' else 'text'}' "
                f"value='{E(get_setting(key, ''))}'></div>")

    rows = "".join(_field(key, label, kind) for key, label, kind, _ in EDITABLE_SETTINGS)
    toggles_html = "".join(
        f"<label class='inline'><input type='checkbox' name='{key}' value='1'"
        f"{' checked' if get_setting(key, '1') == '1' else ''}> {E(label)}</label>"
        for key, label in TOGGLE_SETTINGS
    )
    ok_badge = '<span class="badge b-ok">تنظیم شده</span>'
    empty_badge = '<span class="badge b-mut">خالی</span>'
    configured = "".join(
        f"<tr><td>{E(label)}</td><td class='mono'>{key}</td>"
        f"<td>{ok_badge if get_setting(key, '') else empty_badge}</td>"
        f"<td><form method='post' action='/admin/settings/secret' style='display:flex;gap:6px'>"
        f"<input type='hidden' name='csrf' value='{E(session.csrf)}'><input type='hidden' name='key' value='{key}'>"
        f"<input name='value' placeholder='مقدار جدید'><button class='btn small' type='submit'>ذخیره</button>"
        f"</form></td></tr>"
        for key, label in SECRET_FLAGS
    )
    panel_on = auth.panel_enabled()
    enabled_badge = '<span class="badge b-ok">فعال</span>'
    disabled_badge = '<span class="badge b-mut">غیرفعال</span>'
    body = f"""
    <form class="card" method="post" action="/admin/settings">
      <input type="hidden" name="csrf" value="{E(session.csrf)}">
      <h3>تنظیمات عمومی</h3>
      <div class="row">{rows}</div>
      <h3 style="margin-top:18px">سوئیچ‌ها</h3>
      <div style="display:flex;gap:18px;flex-wrap:wrap">{toggles_html}</div>
      <button class="btn primary" type="submit" style="margin-top:14px">ذخیرهٔ تنظیمات</button>
    </form>

    <div class="card" style="margin-top:14px">
      <h3>کلید درگاه‌ها (رمزنگاری‌شده در دیتابیس، هرگز نمایش داده نمی‌شود)</h3>
      <div class="table-wrap"><table>
        <tr><th>درگاه</th><th>کلید تنظیم</th><th>وضعیت</th><th>تنظیم مقدار</th></tr>
        {configured}
      </table></div>
      <p class="small muted">مقادیر جدید با Fernet رمز می‌شوند و جای مقدار قبلی را می‌گیرند. برای فعال‌سازی/غیرفعال‌سازی
      درگاه و بررسی کامل، از «پرداخت‌ها» و «سلامت» استفاده کنید.</p>
    </div>

    <div class="card" style="margin-top:14px">
      <h3>دسترسی پنل وب</h3>
      <p class="small">وضعیت فعلی: {enabled_badge if panel_on else disabled_badge}
        — برای خاموش‌کردن کامل پنل، از کنسول تلگرام (تنظیمات ← پنل وب) استفاده کنید یا دکمهٔ زیر.</p>
      <form method="post" action="/admin/settings/panel" data-confirm="وضعیت پنل وب تغییر کند؟">
        <input type="hidden" name="csrf" value="{E(session.csrf)}">
        <input type="hidden" name="mode" value="{'off' if panel_on else 'on'}">
        <button class="btn {'danger' if panel_on else 'primary'}" type="submit">
          {'خاموش‌کردن پنل وب' if panel_on else 'روشن‌کردن پنل وب'}</button>
      </form>
      <h3 style="margin-top:18px">تغییر رمز عبور</h3>
      <form method="post" action="/admin/settings/password" class="row">
        <input type="hidden" name="csrf" value="{E(session.csrf)}">
        <div><label for="pw-current">رمز فعلی</label><input id="pw-current" type="password" name="current" autocomplete="current-password" required></div>
        <div><label for="pw-new">رمز جدید (حداقل ۱۰ کاراکتر)</label><input id="pw-new" type="password" name="new" minlength="10" autocomplete="new-password" required></div>
        <button class="btn primary" type="submit">تغییر رمز</button>
      </form>
      <p class="small muted">با تغییر رمز، همهٔ سشن‌های فعال فوراً باطل می‌شوند.</p>
    </div>"""
    return _html(page(title="تنظیمات", body=body, active="/admin/settings", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


async def settings_save(request: web.Request) -> web.Response:
    form = await request.post()
    changed = 0
    for key, label, _kind, _ in EDITABLE_SETTINGS:
        if key not in form:
            continue
        value = str(form.get(key, "")).strip()
        if key in NUMERIC_SETTINGS:
            value = value.replace(",", "").replace("٫", "")
            try:
                if value == "":
                    continue
                number = float(value)
            except ValueError:
                return _redirect("/admin/settings", "err", f"«{label}» باید عدد باشد.")
            if number < 0:
                return _redirect("/admin/settings", "err", f"«{label}» نمی‌تواند منفی باشد.")
            value = str(int(number)) if number.is_integer() else str(number)
        set_setting(key, value[:4000])
        changed += 1
    for key, _label in TOGGLE_SETTINGS:
        # an unchecked checkbox is simply absent from the body — that means "off"
        set_setting(key, "1" if key in form else "0")
    log.info("Web panel: %s settings updated from web", changed)
    return _redirect("/admin/settings", "ok", f"{changed} تنظیم و {len(TOGGLE_SETTINGS)} سوئیچ ذخیره شد.")


async def settings_secret(request: web.Request) -> web.Response:
    form = await request.post()
    key = str(form.get("key", ""))
    value = str(form.get("value", "")).strip()
    allowed = {k for k, _ in SECRET_FLAGS}
    if key not in allowed:
        return _redirect("/admin/settings", "err", "کلید مجاز نیست.")
    if not value:
        return _redirect("/admin/settings", "err", "مقدار خالی است.")
    set_setting(key, value)
    return _redirect("/admin/settings", "ok", f"کلید «{key}» ذخیره و رمزنگاری شد.")


async def settings_panel(request: web.Request) -> web.Response:
    form = await request.post()
    mode = str(form.get("mode", ""))
    auth.set_panel_enabled(mode == "on")
    if mode != "on":
        resp = web.HTTPFound("/admin/login?info=" + quote("پنل وب خاموش شد."))
        _clear_session_cookie(resp, request)
        raise resp
    return _redirect("/admin/settings", "ok", "پنل وب روشن است.")


async def settings_password(request: web.Request) -> web.Response:
    session = _session(request)
    form = await request.post()
    current = str(form.get("current", ""))
    new = str(form.get("new", ""))
    username, password_hash = auth.load_credentials()
    if not auth.verify_password(current, password_hash):
        return _redirect("/admin/settings", "err", "رمز فعلی درست نیست.")
    try:
        auth.save_credentials(username, new)
    except auth.AuthError as exc:
        return _redirect("/admin/settings", "err", str(exc))
    log.info("Web panel: password changed for %r (all sessions revoked)", session.username)
    resp = web.HTTPFound("/admin/login?info=" + quote("رمز تغییر کرد؛ دوباره وارد شوید."))
    _clear_session_cookie(resp, request)
    raise resp


# ───────────────────────────────────────────── health ───────────────────────────────────────
async def health(request: web.Request) -> web.Response:
    session = _session(request)
    from app.services.health import build_report

    # build_report() opens the DB synchronously; running it inline would freeze the
    # whole event loop (and with it the bot) for the duration of every probe.
    report = await asyncio.to_thread(build_report)
    worst = report.worst
    icon = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
    checks = "".join(
        f'<div class="check"><span class="st">{icon.get(c.status, "•")}</span>'
        f'<div><div class="nm">{E(c.name)}</div><div class="dt">{E(c.detail)}</div></div></div>'
        for c in report.checks
    )
    summary = {"ok": ("ok", "سالم"), "warn": ("warn", "هشدار"), "fail": ("err", "خطا")}[worst]
    body = f"""
    <div class="grid" style="grid-template-columns:repeat(3,1fr)">
      <div class="card"><h3>وضعیت کلی</h3><div class="kpi"><span class="badge b-{'ok' if worst == 'ok' else ('warn' if worst == 'warn' else 'err')}">
        {summary[1]}</span></div></div>
      <div class="card"><h3>سالم</h3><div class="kpi">{sum(1 for c in report.checks if c.status == 'ok')}</div></div>
      <div class="card"><h3>هشدار / خطا</h3><div class="kpi">{sum(1 for c in report.checks if c.status == 'warn')} / {sum(1 for c in report.checks if c.status == 'fail')}</div></div>
    </div>
    <div class="card" style="margin-top:14px"><h3>بررسی‌ها</h3><div class="checks">{checks}</div>
      <div style="margin-top:14px;display:flex;gap:8px;flex-wrap:wrap">
        <a class="btn primary" href="/admin/health">🔄 بررسی مجدد</a>
        <a class="btn" href="/admin/health.json" target="_blank">{'{}'} خروجی JSON</a>
      </div>
    </div>"""
    return _html(page(title="سلامت سیستم", body=body, active="/admin/health", user=session.username,
                      csrf=session.csrf, flashes=_flashes(request), version=settings.VERSION))


async def health_json(request: web.Request) -> web.Response:
    from app.services.health import build_report

    report = await asyncio.to_thread(build_report)
    payload = {"version": settings.VERSION, "worst": report.worst, **report.as_dict()}
    return web.json_response(payload, headers={"Cache-Control": "no-store"})


# ───────────────────────────────────────────── registration ─────────────────────────────────
async def root_redirect(request: web.Request) -> web.Response:
    """"/" is the address people type first; send them to the panel, not a bare 404."""
    if not auth.panel_enabled():
        # Do not advertise a disabled panel: a redirect to a 403 looks broken and leaks
        # that an admin surface exists here.
        return _response(404, "صفحه یافت نشد.")
    raise web.HTTPFound("/admin")


def register(app: web.Application) -> None:
    """Attach the panel (middleware + routes) to the shared aiohttp application."""
    app.middlewares.append(auth_middleware)
    # Only the exact root is redirected: /healthz and /callback/* keep their own handlers,
    # and any other unknown path still 404s (a catch-all would hide typos and confuse gateways).
    app.router.add_get("/", root_redirect)
    app.router.add_get("/admin/login", login_get)
    app.router.add_post("/admin/login", login_post)
    app.router.add_get("/admin/setup", setup_get)
    app.router.add_post("/admin/setup", setup_post)
    app.router.add_get("/admin/logout", logout)
    app.router.add_post("/admin/logout", logout)

    app.router.add_get("/admin", dashboard)
    app.router.add_get("/admin/", dashboard)

    app.router.add_get("/admin/payments", payments)
    app.router.add_post("/admin/payments/{pid:\\d+}/{action:approve|reject}", payment_action)

    app.router.add_get("/admin/orders", orders)
    app.router.add_post("/admin/orders/{oid:\\d+}/{action:retry|refund}", order_action)

    app.router.add_get("/admin/users", users)
    app.router.add_get("/admin/panels", panels)

    app.router.add_get("/admin/plans", plans)
    app.router.add_post("/admin/plans", plan_create)
    app.router.add_post("/admin/plans/{pid:\\d+}", plan_update)

    app.router.add_get("/admin/settings", settings_page)
    app.router.add_post("/admin/settings", settings_save)
    app.router.add_post("/admin/settings/secret", settings_secret)
    app.router.add_post("/admin/settings/panel", settings_panel)
    app.router.add_post("/admin/settings/password", settings_password)

    app.router.add_get("/admin/health", health)
    app.router.add_get("/admin/health.json", health_json)
