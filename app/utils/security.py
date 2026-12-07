"""
Security utilities: encryption at rest for secrets, log redaction, URL helpers.
"""
import base64
import hashlib
import logging
import os
import re
import stat
import threading
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import String, Text
from sqlalchemy.types import TypeDecorator

from app.config import settings

logger = logging.getLogger(__name__)

_ENC_PREFIX = "ENC::"
_MASK = "***REDACTED***"


class SecretDecryptionError(RuntimeError):
    """Raised when an encrypted secret cannot be decrypted with the configured key."""


class SecretCipher:
    """Fernet symmetric cipher for secrets stored in the database.

    Key resolution order:
      1. SECRET_ENCRYPTION_KEY env var (Fernet key or arbitrary passphrase)
      2. <SECRETS_DIR>/fernet.key (auto-generated with 0600 permissions)
    The key is never stored inside the database or Git.
    """

    def __init__(self, key: str | None = None, secrets_dir: str | None = None):
        raw_key = (key if key is not None else settings.SECRET_ENCRYPTION_KEY).strip()
        directory = Path(secrets_dir if secrets_dir is not None else settings.SECRETS_DIR)
        if raw_key:
            fernet_key = self._normalize_key(raw_key)
            self._auto_generated = False
        else:
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
            key_file = directory / "fernet.key"
            if key_file.exists():
                fernet_key = self._normalize_key(key_file.read_text(encoding="utf-8").strip())
            else:
                fernet_key = Fernet.generate_key()
                fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(fernet_key)
                self._auto_generated = True
                logger.warning(
                    "Generated a local encryption key file (mode 0600) inside SECRETS_DIR. Set "
                    "SECRET_ENCRYPTION_KEY in your secret manager before production; losing that file "
                    "makes encrypted DB secrets unreadable."
                )
        self._fernet = Fernet(fernet_key)

    @staticmethod
    def _normalize_key(raw: str) -> bytes:
        try:
            candidate = raw.encode("utf-8")
            # Validate if already a valid Fernet key (32 url-safe base64 bytes)
            if len(base64.urlsafe_b64decode(candidate)) == 32:
                return candidate
        except Exception:
            # Not already a Fernet key - fall through to HKDF derivation.
            pass
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")

    def is_encrypted(self, value: str | None) -> bool:
        return bool(value and value.startswith(_ENC_PREFIX))

    def encrypt(self, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        if self.is_encrypted(value):
            return value
        token = self._fernet.encrypt(value.encode("utf-8")).decode("ascii")
        return f"{_ENC_PREFIX}{token}"

    def decrypt(self, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        if not self.is_encrypted(value):
            # Legacy plaintext row (pre-encryption). Re-save or run migration to encrypt.
            return value
        try:
            return self._fernet.decrypt(value[len(_ENC_PREFIX):].encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise SecretDecryptionError(
                "امکان رمزگشایی اطلاعات محرمانه وجود ندارد؛ کلید SECRET_ENCRYPTION_KEY تغییر کرده یا نادرست است."
            ) from exc


_cipher_lock = threading.Lock()
_cipher_instance: SecretCipher | None = None


def get_cipher() -> SecretCipher:
    global _cipher_instance
    if _cipher_instance is None:
        with _cipher_lock:
            if _cipher_instance is None:
                _cipher_instance = SecretCipher()
    return _cipher_instance


def reset_cipher_for_tests() -> None:
    global _cipher_instance
    with _cipher_lock:
        _cipher_instance = None


class EncryptedText(TypeDecorator):
    """SQLAlchemy column type that transparently encrypts/decrypts strings at rest."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return value
        return get_cipher().encrypt(str(value))

    def process_result_value(self, value, dialect):
        if value is None or value == "":
            return value
        return get_cipher().decrypt(value)


class EncryptedString(EncryptedText):
    """Same encryption as EncryptedText with String length for constrained columns."""

    impl = String(512)


# ═══════════════════════════════════════════════════════════
# Log / message redaction
# ═══════════════════════════════════════════════════════════

_BOT_TOKEN_RE = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_ENC_RE = re.compile(r"ENC::[A-Za-z0-9_=-]+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)\b(api_key|apikey|api|token|access_token|merchant|merchant_id|password|secret)=([^&\s\"']+)"
)
_dynamic_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    if value and len(value.strip()) >= 6:
        _dynamic_secrets.add(value.strip())


def redact(text: object) -> str:
    if text is None:
        return ""
    s = str(text)
    if settings.BOT_TOKEN:
        s = s.replace(settings.BOT_TOKEN, _MASK)
    for sec in (settings.LICENSE_SERVER_TOKEN, settings.SECRET_ENCRYPTION_KEY):
        if sec:
            s = s.replace(sec, _MASK)
    for sec in list(_dynamic_secrets):
        s = s.replace(sec, _MASK)
    s = _BOT_TOKEN_RE.sub(_MASK, s)
    s = _BEARER_RE.sub(r"\1" + _MASK, s)
    s = _ENC_RE.sub(_MASK, s)
    s = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}={_MASK}", s)
    return s


class RedactingFilter(logging.Filter):
    """Logging filter that strips bot tokens, API keys and ciphertext from log output."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        cleaned = redact(msg)
        record.msg = cleaned
        record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            # Replace exception args so traceback formatting does not leak secrets
            try:
                exc.args = (redact(" ".join(str(a) for a in exc.args)),)
            except Exception:
                # Some exception types refuse attribute writes (e.g. frozen).
                # Never let log redaction itself break logging.
                pass
        return True


def install_log_redaction() -> None:
    root = logging.getLogger()
    if not any(isinstance(f, RedactingFilter) for f in root.filters):
        root.addFilter(RedactingFilter())
    for handler in root.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())


# ═══════════════════════════════════════════════════════════
# URL helpers
# ═══════════════════════════════════════════════════════════

def join_base_url(base_url: str, path: str = "") -> str:
    """Join preserving any base path (e.g. 3x-ui secret webBasePath /abc/).

    Unlike httpx/urllib urljoin with leading '/', a leading '/' in `path` does not
    discard the panel's base path.
    """
    base = (base_url or "").strip().rstrip("/")
    if not path:
        return base
    return f"{base}/{path.lstrip('/')}"


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else url.rstrip("/")


def is_secure_file(path: str | Path) -> bool:
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        return (mode & 0o077) == 0
    except OSError:
        return False
