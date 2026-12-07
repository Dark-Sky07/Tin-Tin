#!/usr/bin/env python3
"""Standalone demo of the TinTin web admin panel.

Purpose: let someone click through the real panel without a Telegram bot, a real
database or any gateway keys. Everything is fake and local.

    python scripts/demo_web_panel.py            # http serving on :8088
    PORT=9000 python scripts/demo_web_panel.py

This file is NOT part of the bot runtime: it only imports the app package.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ── environment (must be set before importing app.config) ─────────────────────
DEMO_DIR = tempfile.mkdtemp(prefix="tintin-demo-")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{DEMO_DIR}/demo.db")
os.environ.setdefault("BOT_TOKEN", "123456:DEMO-TOKEN-NOT-REAL")
os.environ.setdefault("ADMIN_ID", "1")
os.environ.setdefault("SECRET_ENCRYPTION_KEY", "demo-only-encryption-key-32chars!!")
os.environ.setdefault("BACKUP_PASSWORD", "demo-only-backup-password-24chr")
os.environ.setdefault("WEB_PANEL_EMBEDDABLE", "1")  # preview panes render inside a frame
os.environ.setdefault("PORT", "8088")

from aiohttp import web  # noqa: E402

from app.database import (  # noqa: E402
    Panel, Payment, Plan, SessionLocal, get_or_create_user, init_db, set_setting,
)
from app.web import admin as web_admin  # noqa: E402
from app.web import auth  # noqa: E402

# Fixed demo credentials: letters+digits only, so RTL rendering cannot reorder them.
# Operators can override the password without editing the file; it is never logged.
USERNAME = os.environ.get("DEMO_USER", "admin")
PASSWORD = os.environ.get("DEMO_PASSWORD", "Demo1234567")


def seed() -> None:
    init_db()
    set_setting("web_panel_enabled", "1")
    set_setting("web_username", USERNAME)
    set_setting("web_password_hash", auth.hash_password(PASSWORD))
    set_setting("support_username", "TinTinSupport")
    set_setting("usdt_rate", "98000")
    set_setting("terms_of_service", "استفاده از سرویس به معنی پذیرش قوانین است.")
    set_setting("zarinpal_merchant", "demo-merchant-uuid")

    db = SessionLocal()
    try:
        db.add(Panel(name="main-panel", panel_type="marzban",
                     base_url="https://panel.example.com", username="root",
                     password="demo-secret", api_token="demo-token", is_active=True))
        db.add(Panel(name="3xui-backup", panel_type="3x-ui",
                     base_url="https://backup.example.com", username="admin",
                     password="demo-secret-2", api_token="demo-token-2", is_active=False))
        for plan in (
            Plan(name="۳۰ روزه · ۵۰ گیگ", price=250_000, days=30, traffic_gb=50, protocol="vless"),
            Plan(name="۹۰ روزه · ۲۰۰ گیگ", price=690_000, days=90, traffic_gb=200,
                 protocol="vless", discount_percent=10),
            Plan(name="۳۰ روزه · نامحدود", price=420_000, days=30, traffic_gb=0, protocol="trojan"),
        ):
            db.add(plan)
        db.commit()

        now = datetime.utcnow()
        for telegram_id, name in ((1001, "Ali"), (1002, "Sara"), (1003, "Reza"), (1004, "Maryam")):
            get_or_create_user(telegram_id, f"user{telegram_id}", name)
        for i, status in enumerate(("paid", "paid", "awaiting_review", "pending",
                                    "awaiting_review", "failed", "paid")):
            db.add(Payment(
                user_id=1001 + (i % 4),
                gateway=("card", "zarinpal", "card", "payir")[i % 4],
                amount=150_000 + i * 40_000,
                status=status,
                receipt_file_id="file" if status == "awaiting_review" else None,
                created_at=now - timedelta(hours=6 * i),
                paid_at=now - timedelta(hours=6 * i) if status == "paid" else None,
            ))
        db.commit()
    finally:
        db.close()


@web.middleware
async def framable(request: web.Request, handler):
    """Let the preview pane frame us: strip DENY on redirects as well as pages."""
    response = await handler(request)
    response.headers.pop("X-Frame-Options", None)
    response.headers["Content-Security-Policy"] = "frame-ancestors *"
    return response


class HttpsAwareRequest(web.Request):
    """Report the connection as secure: the preview proxy already terminated TLS."""

    @property
    def secure(self) -> bool:  # type: ignore[override]
        return True


def build_app() -> web.Application:
    app = web.Application(middlewares=[framable])
    web_admin.register(app)
    app.router.add_get("/healthz", lambda _r: web.json_response({"status": "ok", "demo": True}))
    return app


def main() -> None:
    seed()
    # Prove the advertised credentials work before telling anyone they do.
    _, stored_hash = auth.load_credentials()
    assert auth.verify_password(PASSWORD, stored_hash), "demo credentials are broken!"

    port = int(os.environ["PORT"])
    # Never print the credential itself: INSTALL documents the default and any override
    # is chosen by whoever started the process.
    source = "overridden by DEMO_PASSWORD" if "DEMO_PASSWORD" in os.environ else "default (see docs/INSTALL.md)"
    print(f"DEMO READY  user={USERNAME}  password={source}  ->  http://0.0.0.0:{port}/", flush=True)
    web.run_app(build_app(), host="0.0.0.0", port=port, access_log=None,
                handle_signals=True, request_class=HttpsAwareRequest,
                print=lambda *a, **k: None)


if __name__ == "__main__":
    main()
