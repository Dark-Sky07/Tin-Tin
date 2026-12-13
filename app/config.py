"""
TinTin VPN Bot - Central Configuration
Reads and validates settings from environment / .env file.
Empty values in .env never crash parsing.
"""
import os
from functools import lru_cache
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _env_str(key: str, default: str = "") -> str:
    val = os.getenv(key)
    return val.strip() if val is not None and val.strip() != "" else default


def _env_int(key: str, default: int = 0) -> int:
    raw = _env_str(key, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(key: str, default: float = 0.0) -> float:
    raw = _env_str(key, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(key: str, default: bool = False) -> bool:
    raw = _env_str(key, "")
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


class Settings:
    """Application settings loaded from environment."""

    # Version
    VERSION: str = "1.4.0"

    # Telegram
    BOT_TOKEN: str = _env_str("BOT_TOKEN", "")
    ADMIN_ID: int = _env_int("ADMIN_ID", 0)
    # Comma-separated extra admin IDs (ADMIN_ID is always included)
    ADMIN_IDS_RAW: str = _env_str("ADMIN_IDS", "")
    BOT_NAME: str = _env_str("BOT_NAME", "TinTin VPN")
    BOT_USERNAME: str = _env_str("BOT_USERNAME", "tintin_bot")
    SUPPORT_USERNAME: str = _env_str("SUPPORT_USERNAME", "support")
    CHANNEL_USERNAME: str = _env_str("CHANNEL_USERNAME", "")
    CHANNEL_ID: str = _env_str("CHANNEL_ID", "")

    # Database
    DATABASE_URL: str = _env_str("DATABASE_URL", "sqlite:///./tintin.db")
    AUTO_MIGRATE: bool = _env_bool("AUTO_MIGRATE", True)

    # Secrets at rest: prefer setting SECRET_ENCRYPTION_KEY in env/secret manager.
    SECRET_ENCRYPTION_KEY: str = _env_str("SECRET_ENCRYPTION_KEY", "")
    SECRETS_DIR: str = _env_str("SECRETS_DIR", "./.secrets")

    # License (fail-closed unless an offline public key OR verification server is set)
    LICENSE_KEY: str = _env_str("LICENSE_KEY", "")
    LICENSE_PUBLIC_KEY: str = _env_str("LICENSE_PUBLIC_KEY", "")
    LICENSE_PUBLIC_KEY_FILE: str = _env_str("LICENSE_PUBLIC_KEY_FILE", "")
    LICENSE_SERVER_URL: str = _env_str("LICENSE_SERVER_URL", "")
    LICENSE_SERVER_TOKEN: str = _env_str("LICENSE_SERVER_TOKEN", "")
    LICENSE_CACHE_TTL: int = _env_int("LICENSE_CACHE_TTL", 3600)
    LICENSE_OFFLINE_GRACE: int = _env_int("LICENSE_OFFLINE_GRACE", 21600)  # 6h grace for server mode
    INSTANCE_ID: str = _env_str("INSTANCE_ID", "")

    # Currency
    DEFAULT_CURRENCY: str = _env_str("DEFAULT_CURRENCY", "TOMAN")

    # Public callback endpoint for online gateways (optional HTTP callback server)
    PUBLIC_BASE_URL: str = _env_str("PUBLIC_BASE_URL", "")
    CALLBACK_ENABLED: bool = _env_bool("CALLBACK_ENABLED", True)
    CALLBACK_HOST: str = _env_str("CALLBACK_HOST", "0.0.0.0")
    CALLBACK_PORT: int = _env_int("CALLBACK_PORT", 8080)
    # Allow the panel to be shown inside an iframe (reverse-proxy dashboards, demos).
    # Off by default: clickjacking protection stays on unless the operator opts out.
    WEB_PANEL_EMBEDDABLE: bool = _env_bool("WEB_PANEL_EMBEDDABLE", False)
    # First-run /admin/setup is loopback-only by default, so a freshly enabled panel cannot
    # be claimed by whoever reaches it first. Set to true only behind a trusted proxy.
    WEB_PANEL_SETUP_TRUST_PROXY: bool = _env_bool("WEB_PANEL_SETUP_TRUST_PROXY", False)

    # Timeouts
    PANEL_TIMEOUT: float = _env_float("PANEL_TIMEOUT", 20.0)
    PAYMENT_TIMEOUT: float = _env_float("PAYMENT_TIMEOUT", 20.0)

    # Gateway sandboxes
    ZARINPAL_SANDBOX: bool = _env_bool("ZARINPAL_SANDBOX", False)
    IDPAY_SANDBOX: bool = _env_bool("IDPAY_SANDBOX", False)

    # Payment fallbacks (also configurable via admin panel DB, encrypted at rest)
    ZARINPAL_MERCHANT_ID: str = _env_str("ZARINPAL_MERCHANT_ID", "")
    ZARINPAL_CALLBACK_URL: str = _env_str("ZARINPAL_CALLBACK_URL", "")
    PAYIR_API_KEY: str = _env_str("PAYIR_API_KEY", "")
    NEXTPAY_API_KEY: str = _env_str("NEXTPAY_API_KEY", "")
    IDPAY_API_KEY: str = _env_str("IDPAY_API_KEY", "")
    ZIBAL_API_KEY: str = _env_str("ZIBAL_API_KEY", "")
    PAYPING_API_KEY: str = _env_str("PAYPING_API_KEY", "")
    NOWPAYMENTS_API_KEY: str = _env_str("NOWPAYMENTS_API_KEY", "")
    PLISIO_API_KEY: str = _env_str("PLISIO_API_KEY", "")
    USDT_TRC20_ADDRESS: str = _env_str("USDT_TRC20_ADDRESS", "")

    # Operations / jobs
    EXPIRY_CHECK_MINUTES: int = _env_int("EXPIRY_CHECK_MINUTES", 60)
    EXPIRY_NOTIFY_DAYS: int = _env_int("EXPIRY_NOTIFY_DAYS", 3)
    RECONCILE_MINUTES: int = _env_int("RECONCILE_MINUTES", 2)
    RATE_LIMIT_SECONDS: float = _env_float("RATE_LIMIT_SECONDS", 1.0)
    BROADCAST_SLEEP: float = _env_float("BROADCAST_SLEEP", 0.05)
    BACKUP_DIR: str = _env_str("BACKUP_DIR", "./backups")

    LOG_LEVEL: str = _env_str("LOG_LEVEL", "INFO")

    @property
    def is_configured(self) -> bool:
        return bool(self.BOT_TOKEN and self.ADMIN_ID)

    @property
    def admin_ids(self) -> set[int]:
        """All admin Telegram IDs (ADMIN_ID + comma/space separated ADMIN_IDS)."""
        ids: set[int] = set()
        if self.ADMIN_ID:
            ids.add(int(self.ADMIN_ID))
        raw = (self.ADMIN_IDS_RAW or "").replace(";", ",").replace("\n", ",")
        for chunk in raw.replace(" ", ",").replace("\t", ",").split(","):
            part = chunk.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError:
                continue
            if value:
                ids.add(value)
        return ids

    def license_public_key_material(self) -> str:
        if self.LICENSE_PUBLIC_KEY:
            return self.LICENSE_PUBLIC_KEY.replace("\\n", "\n")
        if self.LICENSE_PUBLIC_KEY_FILE:
            try:
                return Path(self.LICENSE_PUBLIC_KEY_FILE).read_text(encoding="utf-8").strip()
            except OSError:
                return ""
        return ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
