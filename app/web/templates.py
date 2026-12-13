"""Server-rendered UI for the web admin panel (single-file Jinja-free templates).

Keeping the panel dependency-free (no Jinja2, no CDN, no external fonts) matters here:
the panel is often served on a private server with no egress, and nothing should be
loaded from a third party while an admin is logged in.
"""
from __future__ import annotations

import html
from typing import Any

E = html.escape

# ───────────────────────────────────────────── design tokens ────────────────────────────────
CSS = r"""
:root{
  --bg:#0b1020; --bg2:#111a33; --card:#151f3d; --card2:#1b2851; --line:#24325c;
  --txt:#e8eefc; --muted:#93a1c4; --brand:#38bdf8; --brand2:#22d3ee;
  --ok:#34d399; --warn:#fbbf24; --err:#f87171; --violet:#a78bfa;
  --r:16px; --shadow:0 18px 40px rgba(0,0,0,.35);
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  font-family:Vazirmatn,-apple-system,"Segoe UI",Tahoma,sans-serif;background:
    radial-gradient(1200px 600px at 90% -10%,#1a2a5c 0%,transparent 60%),
    radial-gradient(900px 500px at 0% 100%,#123 0%,transparent 55%),var(--bg);
  color:var(--txt);min-height:100vh;line-height:1.75;
}
a{color:var(--brand);text-decoration:none}
a:hover{text-decoration:underline}
.layout{display:flex;min-height:100vh}
.side{
  width:246px;flex:0 0 246px;background:rgba(17,26,51,.85);backdrop-filter:blur(8px);
  border-left:1px solid var(--line);padding:18px 14px;position:sticky;top:0;height:100vh;overflow:auto;
}
.brand{display:flex;align-items:center;gap:10px;padding:6px 8px 18px}
.brand .dot{width:34px;height:34px;border-radius:11px;background:linear-gradient(135deg,var(--brand),var(--violet));display:grid;place-items:center;font-weight:800;color:#05122a}
.brand b{font-size:15px;display:block}
.brand small{color:var(--muted);font-size:11px}
.nav a{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:12px;color:var(--txt);margin:2px 0;font-size:14px}
.nav a:hover{background:var(--card2);text-decoration:none}
.nav a.on{background:linear-gradient(90deg,rgba(56,189,248,.18),transparent);border:1px solid rgba(56,189,248,.35);color:#fff}
.nav .ic{width:22px;text-align:center}
.main{flex:1;min-width:0;padding:22px 26px 60px}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.top h1{font-size:20px;margin:0}
.top .sub{color:var(--muted);font-size:13px}
.pill{display:inline-flex;align-items:center;gap:6px;background:var(--card);border:1px solid var(--line);padding:6px 12px;border-radius:999px;font-size:12px;color:var(--muted)}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(210px,1fr))}
.card{background:linear-gradient(180deg,var(--card),rgba(21,31,61,.65));border:1px solid var(--line);border-radius:var(--r);padding:16px;box-shadow:var(--shadow)}
.card h3{margin:0 0 10px;font-size:14px;color:var(--muted);font-weight:600}
.kpi{font-size:26px;font-weight:800;letter-spacing:-.5px}
.kpi small{font-size:13px;color:var(--muted);font-weight:500;margin-right:6px}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{padding:10px 12px;text-align:right;border-bottom:1px solid var(--line);vertical-align:middle}
th{color:var(--muted);font-weight:600;font-size:12px;text-transform:none;white-space:nowrap}
tr:hover td{background:rgba(56,189,248,.04)}
.table-wrap{overflow:auto;border:1px solid var(--line);border-radius:var(--r)}
.badge{display:inline-block;padding:3px 9px;border-radius:999px;font-size:11.5px;border:1px solid}
.b-ok{color:#0b2a1c;background:var(--ok);border-color:var(--ok)}
.b-warn{color:#2a1f05;background:var(--warn);border-color:var(--warn)}
.b-err{color:#2a0b0b;background:var(--err);border-color:var(--err)}
.b-mut{color:var(--muted);background:transparent;border-color:var(--line)}
.b-vio{color:#1a0f33;background:var(--violet);border-color:var(--violet)}
.btn{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:10px;border:1px solid var(--line);
  background:var(--card2);color:var(--txt);font:inherit;font-size:13px;cursor:pointer}
.btn:hover{filter:brightness(1.12)}
.btn.primary{background:linear-gradient(135deg,var(--brand),var(--brand2));border:0;color:#04131f;font-weight:700}
.btn.danger{background:#3a1220;border-color:#7f1d3a;color:#fecdd3}
.btn.small{padding:5px 10px;font-size:12px;border-radius:8px}
input,select,textarea{background:#0d1530;border:1px solid var(--line);color:var(--txt);border-radius:10px;
  padding:9px 12px;font:inherit;font-size:13.5px;width:100%}
input:focus,select:focus,textarea:focus{outline:2px solid rgba(56,189,248,.35);border-color:var(--brand)}
label{display:block;font-size:12.5px;color:var(--muted);margin:10px 0 5px}
.row{display:flex;gap:12px;flex-wrap:wrap;align-items:end}
.row > *{flex:1;min-width:140px}
.inline{display:inline}
.muted{color:var(--muted)}
.small{font-size:12px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;direction:ltr;text-align:left}
.flash{padding:12px 16px;border-radius:12px;margin-bottom:14px;border:1px solid}
.flash.ok{background:rgba(52,211,153,.12);border-color:rgba(52,211,153,.45);color:#a7f3d0}
.flash.err{background:rgba(248,113,113,.12);border-color:rgba(248,113,113,.45);color:#fecaca}
.flash.info{background:rgba(56,189,248,.10);border-color:rgba(56,189,248,.4);color:#bae6fd}
/* login */
.login-wrap{min-height:100vh;display:grid;place-items:center;padding:20px}
.login{width:min(420px,100%);background:linear-gradient(180deg,var(--card),rgba(21,31,61,.7));border:1px solid var(--line);
  border-radius:22px;padding:30px;box-shadow:var(--shadow)}
.login h1{margin:6px 0 2px;font-size:20px}
.login p.sub{color:var(--muted);font-size:13px;margin-top:0}
.login .btn{width:100%;justify-content:center;margin-top:18px;padding:11px}
/* bars */
.bar{height:8px;border-radius:99px;background:#0d1530;overflow:hidden;border:1px solid var(--line)}
.bar > i{display:block;height:100%;background:linear-gradient(90deg,var(--brand),var(--violet))}
.chart{display:flex;align-items:flex-end;gap:6px;height:120px;padding-top:8px}
.chart .col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;gap:6px;align-items:center}
.chart .col b{display:block;width:100%;background:linear-gradient(180deg,var(--brand),rgba(56,189,248,.25));border-radius:6px 6px 0 0;min-height:3px}
.chart .col span{font-size:10px;color:var(--muted)}
.checks{display:grid;gap:8px}
.check{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border:1px solid var(--line);border-radius:12px;background:rgba(13,21,48,.5)}
.check .st{font-size:15px;line-height:1.4}
.check .nm{font-weight:600;font-size:13px}
.check .dt{color:var(--muted);font-size:12px}
.hamburger{display:none}
@media (max-width:900px){
  .layout{display:block}
  .side{position:fixed;z-index:40;right:0;transform:translateX(100%);transition:transform .2s;height:100vh}
  .side.open{transform:none}
  .main{padding:16px 14px 50px}
  .hamburger{display:inline-flex}
  .grid{grid-template-columns:1fr 1fr}
}
@media (max-width:520px){ .grid{grid-template-columns:1fr} .top h1{font-size:17px} }
"""

JS = r"""
function toggleNav(){document.querySelector('.side').classList.toggle('open')}
document.addEventListener('click',function(e){
  const t=e.target.closest('[data-side]');
  if(t){const side=document.querySelector('.side');if(window.innerWidth<900)side.classList.remove('open')}
});
document.addEventListener('submit',function(e){
  const f=e.target;
  if(f.dataset.confirm && !confirm(f.dataset.confirm)){e.preventDefault();return}
  const btn=f.querySelector('button[type=submit]');
  if(btn){btn.disabled=true;btn.dataset.label=btn.textContent;btn.textContent='در حال انجام…'}
});
setTimeout(function(){document.querySelectorAll('.flash').forEach(function(f){f.style.transition='opacity .6s';f.style.opacity='0';setTimeout(function(){f.remove()},700)})},6000);
"""

# ───────────────────────────────────────────── helpers ──────────────────────────────────────
NAV = [
    ("/admin", "📊", "داشبورد"),
    ("/admin/payments", "🧾", "پرداخت‌ها"),
    ("/admin/orders", "📦", "سفارش‌ها"),
    ("/admin/users", "👥", "کاربران"),
    ("/admin/panels", "🖥", "پنل‌ها"),
    ("/admin/plans", "📋", "پلن‌ها"),
    ("/admin/settings", "⚙️", "تنظیمات"),
    ("/admin/health", "🩺", "سلامت"),
]


def badge(status: str) -> str:
    """Map a domain status to a coloured badge."""
    status = (status or "").lower()
    if status in ("paid", "active", "ok", "delivered", "success"):
        return f'<span class="badge b-ok">{E(status)}</span>'
    if status in ("pending", "awaiting_review", "provisioning", "on_hold", "warn", "settling"):
        return f'<span class="badge b-warn">{E(status)}</span>'
    if status in ("failed", "banned", "offline", "error", "fail", "rejected"):
        return f'<span class="badge b-err">{E(status)}</span>'
    if status in ("refunded", "vip"):
        return f'<span class="badge b-vio">{E(status)}</span>'
    return f'<span class="badge b-mut">{E(status or "—")}</span>'


def money(value: Any) -> str:
    try:
        return f"{float(value):,.0f} <small class='muted'>تومان</small>"
    except (TypeError, ValueError):
        return "—"


def dt(value: Any) -> str:
    if not value:
        return "<span class='muted'>—</span>"
    try:
        return value.strftime("%Y-%m-%d %H:%M")
    except AttributeError:
        return E(str(value))


def page(*, title: str, body: str, active: str = "", user: str = "", csrf: str = "",
         flashes: list[tuple[str, str]] | None = None, version: str = "") -> str:
    nav = "".join(
        f'<a href="{href}" class="{"on" if href == active else ""}" data-side>'
        f'<span class="ic">{icon}</span>{label}</a>'
        for href, icon, label in NAV
    )
    def _flash(kind: str, text: str) -> str:
        # Errors are announced by screen readers; they are the reason the page re-rendered.
        role = ' role="alert"' if kind == "err" else ""
        return f'<div class="flash {E(str(kind))}"{role}>{E(str(text))}</div>'

    flash_html = "".join(_flash(kind, text) for kind, text in (flashes or []))
    return f"""<!doctype html>
<html lang="fa" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="csrf-token" content="{E(csrf)}">
<meta name="robots" content="noindex,nofollow">
<title>{E(title)} · TinTin</title>
<style>{CSS}</style>
</head><body>
<div class="layout">
  <aside class="side">
    <div class="brand">
      <span class="dot">T</span>
      <span><b>TinTin VPN</b><small>پنل مدیریت {E(version)}</small></span>
    </div>
    <nav class="nav">{nav}</nav>
    <div style="margin-top:18px;border-top:1px solid var(--line);padding-top:12px">
      <form method="post" action="/admin/logout" data-confirm="از حساب خارج می‌شوید؟">
        <input type="hidden" name="csrf" value="{E(csrf)}">
        <button class="btn small" type="submit" style="width:100%;justify-content:center">🚪 خروج ({E(user)})</button>
      </form>
    </div>
  </aside>
  <main class="main">
    <div class="top">
      <div style="display:flex;gap:10px;align-items:center">
        <button class="btn small hamburger" type="button" onclick="toggleNav()">☰</button>
        <div><h1>{E(title)}</h1><div class="sub">پنل مدیریت TinTin VPN</div></div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <a class="pill" href="/healthz" target="_blank">❤️ healthz</a>
        <span class="pill">🔐 {E(user)}</span>
      </div>
    </div>
    {flash_html}
    {body}
  </main>
</div>
<script>{JS}</script>
</body></html>"""


def login_page(*, error: str = "", info: str = "", setup: bool = False, username: str = "") -> str:
    """Login (or first-run setup) page — deliberately minimal and self-contained."""
    if setup:
        title = "راه‌اندازی پنل مدیریت"
        sub = "یک‌بار نام کاربری و رمز عبور قوی تعیین کنید."
        fields = f"""
        <label for="f-username">نام کاربری</label>
        <input id="f-username" name="username" value="{E(username or 'admin')}" autocomplete="username" required minlength="3">
        <label for="f-password">رمز عبور (حداقل ۱۰ کاراکتر)</label>
        <input id="f-password" name="password" type="password" autocomplete="new-password" required minlength="10">
        <label for="f-password2">تکرار رمز عبور</label>
        <input id="f-password2" name="password2" type="password" autocomplete="new-password" required minlength="10">
        <button class="btn primary" type="submit">ساخت پنل و ورود</button>
        """
        action = "/admin/setup"
    else:
        title = "ورود به پنل مدیریت"
        sub = "دسترسی فقط برای مدیران تلگرام مجاز است."
        fields = f"""
        <label for="f-username">نام کاربری</label>
        <input id="f-username" name="username" value="{E(username)}" autocomplete="username" required>
        <label for="f-password">رمز عبور</label>
        <input id="f-password" name="password" type="password" autocomplete="current-password" required>
        <button class="btn primary" type="submit">ورود</button>
        """
        action = "/admin/login"
    msg = ""
    if error:
        msg = f'<div class="flash err" role="alert">{E(error)}</div>'
    elif info:
        msg = f'<div class="flash info">{E(info)}</div>'
    return f"""<!doctype html>
<html lang="fa" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{E(title)} · TinTin</title><style>{CSS}</style></head>
<body><div class="login-wrap"><form class="login" method="post" action="{action}">
  <div class="brand" style="padding:0 0 10px">
    <span class="dot">T</span>
    <span><b>TinTin VPN</b><small>پنل مدیریت</small></span>
  </div>
  <h1>{E(title)}</h1><p class="sub">{E(sub)}</p>
  {msg}
  {fields}
</form></div></body></html>"""


def error_page(code: int, message: str) -> str:
    return f"""<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{code} · TinTin</title>
<style>{CSS}</style></head><body><div class="login-wrap"><div class="login" style="text-align:center">
<div style="font-size:44px">{'🔒' if code in (401, 403) else '⚠️'}</div>
<h1>{code}</h1><p class="sub">{E(message)}</p>
<a class="btn primary" href="/admin" style="width:100%;justify-content:center">بازگشت به پنل</a>
</div></div></body></html>"""
