"""
TinTin VPN Bot - Central Configuration
Reads from .env file
"""
import os
from functools import lru_cache
from dotenv import load_dotenv

load_dotenv()


class Settings:
    """Application settings loaded from environment."""

    # Telegram
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
    ADMIN_ID: int = int(os.getenv("ADMIN_ID", "0") or 0)
    BOT_NAME: str = os.getenv("BOT_NAME", "TinTin VPN")
    BOT_USERNAME: str = os.getenv("BOT_USERNAME", "tintin_bot")
    SUPPORT_USERNAME: str = os.getenv("SUPPORT_USERNAME", "support")
    CHANNEL_USERNAME: str = os.getenv("CHANNEL_USERNAME", "")
    CHANNEL_ID: str = os.getenv("CHANNEL_ID", "")

    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./tintin.db")

    # License
    LICENSE_KEY: str = os.getenv("LICENSE_KEY", "")

    # Currency
    DEFAULT_CURRENCY: str = os.getenv("DEFAULT_CURRENCY", "TOMAN")

    # Payment fallbacks (also configurable via admin panel DB)
    ZARINPAL_MERCHANT_ID: str = os.getenv("ZARINPAL_MERCHANT_ID", "")
    ZARINPAL_CALLBACK_URL: str = os.getenv("ZARINPAL_CALLBACK_URL", "")
    PAYIR_API_KEY: str = os.getenv("PAYIR_API_KEY", "")
    NEXTPAY_API_KEY: str = os.getenv("NEXTPAY_API_KEY", "")
    IDPAY_API_KEY: str = os.getenv("IDPAY_API_KEY", "")
    ZIBAL_API_KEY: str = os.getenv("ZIBAL_API_KEY", "")
    NOWPAYMENTS_API_KEY: str = os.getenv("NOWPAYMENTS_API_KEY", "")
    PLISIO_API_KEY: str = os.getenv("PLISIO_API_KEY", "")
    USDT_TRC20_ADDRESS: str = os.getenv("USDT_TRC20_ADDRESS", "")

    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    @property
    def is_configured(self) -> bool:
        return bool(self.BOT_TOKEN and self.ADMIN_ID)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
