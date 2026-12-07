"""Password hashing and signed cookie sessions for the web admin panel.

Design notes
------------
* Passwords are stored as ``scrypt`` hashes (stdlib only, no extra dependency) with a
  per-password salt, in the well-known ``scrypt$N$r$p$salt$hash`` format.
* Sessions are stateless **and revocable**: the cookie carries the user id and an
  expiry, signed with HMAC-SHA256 using a key derived from SECRET_ENCRYPTION_KEY.
  The signing key includes a fingerprint of the stored password hash, so changing the
  password instantly invalidates every existing session.
* CSRF protection is the same HMAC: a per-session token is derived and must be sent
  back on every state-changing request.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

from app.config import settings

COOKIE_NAME = "tintin_session"
CSRF_HEADER = "X-CSRF-Token"
SESSION_TTL = 12 * 3600          # 12h idle-independent absolute lifetime
PASSWORD_MIN_LENGTH = 10

# scrypt cost parameters: N=2**14, r=8, p=1 (~16 MB, a few tens of ms) — safe and stdlib.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1


class AuthError(Exception):
    """Raised when a password or session is not valid."""


# ───────────────────────────────────────────── passwords ─────────────────────────────────────
def hash_password(password: str) -> str:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise AuthError(f"رمز عبور باید حداقل {PASSWORD_MIN_LENGTH} کاراکتر باشد.")
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32,
    )
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=salt,
            n=int(n), r=int(r), p=int(p), dklen=len(expected),
        )
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError):
        return False


# ───────────────────────────────────────────── signing key ───────────────────────────────────
def _instance_secret() -> bytes:
    """Stable per-install secret; falls back to the auto-generated key file."""
    raw = (settings.SECRET_ENCRYPTION_KEY or "").strip()
    if not raw:
        key_file = os.path.join(settings.SECRETS_DIR or "./.secrets", "fernet.key")
        try:
            with open(key_file, encoding="utf-8") as fh:
                raw = fh.read().strip()
        except OSError:
            raw = ""
    if not raw:
        # stdlib-only fallback so the panel never silently runs without auth integrity
        raw = f"tintin-web-{settings.BOT_TOKEN or 'local'}"
    return raw.encode("utf-8")


def _signing_key(password_hash: str) -> bytes:
    return hashlib.sha256(b"tintin-web-session|" + _instance_secret() + b"|" + password_hash.encode()).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ───────────────────────────────────────────── sessions ──────────────────────────────────────
@dataclass(frozen=True)
class Session:
    username: str
    issued_at: int
    expires_at: int
    csrf: str

    @property
    def remaining(self) -> int:
        return max(0, int(self.expires_at - time.time()))


def issue_session(username: str, password_hash: str, ttl: int = SESSION_TTL) -> tuple[str, Session]:
    now = int(time.time())
    payload = {"u": username, "iat": now, "exp": now + ttl, "n": secrets.token_hex(8)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_signing_key(password_hash), body.encode(), hashlib.sha256).digest())
    token = f"{body}.{sig}"
    csrf = _b64(hmac.new(_signing_key(password_hash), f"csrf|{body}".encode(), hashlib.sha256).digest())[:32]
    return token, Session(username=username, issued_at=now, expires_at=now + ttl, csrf=csrf)


def read_session(token: str | None, password_hash: str) -> Session | None:
    if not token or "." not in token:
        return None
    body, _, sig = token.rpartition(".")
    expected = _b64(hmac.new(_signing_key(password_hash), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload: dict[str, Any] = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("exp", 0)) <= time.time():
        return None
    csrf = _b64(hmac.new(_signing_key(password_hash), f"csrf|{body}".encode(), hashlib.sha256).digest())[:32]
    return Session(
        username=str(payload.get("u", "")),
        issued_at=int(payload.get("iat", 0)),
        expires_at=int(payload.get("exp", 0)),
        csrf=csrf,
    )


def verify_csrf(session: Session, supplied: str | None) -> bool:
    return bool(supplied) and hmac.compare_digest(str(supplied), session.csrf)


# ───────────────────────────────────────────── credentials store ─────────────────────────────
CRED_USERNAME = "web_username"
CRED_PASSWORD = "web_password_hash"
CRED_ENABLED = "web_panel_enabled"
CRED_FAILS = "web_login_failures"


def load_credentials() -> tuple[str, str]:
    """Return (username, password_hash) from settings, tolerant of a fresh install."""
    from app.database import get_setting

    username = get_setting(CRED_USERNAME, "admin") or "admin"
    password_hash = get_setting(CRED_PASSWORD, "")
    return username, password_hash


def save_credentials(username: str, password: str) -> None:
    from app.database import set_setting

    if not username or len(username) < 3:
        raise AuthError("نام کاربری باید حداقل ۳ کاراکتر باشد.")
    set_setting(CRED_USERNAME, username.strip()[:64])
    set_setting(CRED_PASSWORD, hash_password(password))


def panel_enabled() -> bool:
    from app.database import get_setting

    return get_setting(CRED_ENABLED, "0") == "1"


def set_panel_enabled(flag: bool) -> None:
    from app.database import set_setting

    set_setting(CRED_ENABLED, "1" if flag else "0")


# ───────────────────────────────────────────── brute-force guard ────────────────────────────
_FAIL_WINDOW = 900          # 15 minutes
_FAIL_LIMIT = 8


def login_allowed() -> tuple[bool, int]:
    """Return (allowed, retry_after_seconds). Counts failures per install, not per IP."""
    from app.database import get_setting

    try:
        raw = json.loads(get_setting(CRED_FAILS, "[]") or "[]")
    except ValueError:
        raw = []
    now = time.time()
    recent = [float(t) for t in raw if now - float(t) < _FAIL_WINDOW]
    if len(recent) >= _FAIL_LIMIT:
        retry = int(_FAIL_WINDOW - (now - min(recent)))
        return False, max(1, retry)
    return True, 0


def record_login_failure() -> None:
    from app.database import get_setting, set_setting

    try:
        raw = json.loads(get_setting(CRED_FAILS, "[]") or "[]")
    except ValueError:
        raw = []
    now = time.time()
    recent = [float(t) for t in raw if now - float(t) < _FAIL_WINDOW]
    recent.append(now)
    set_setting(CRED_FAILS, json.dumps(recent[-_FAIL_LIMIT * 2:]))


def clear_login_failures() -> None:
    from app.database import set_setting

    set_setting(CRED_FAILS, "[]")
