"""
TinTin VPN Bot - Payment Gateway Base
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from app.config import settings


@dataclass
class PaymentRequest:
    amount: int  # Toman (always integer Toman for both Rial and Crypto gateways)
    user_id: int
    description: str = "شارژ کیف پول TinTin"
    callback_url: str = ""
    payment_id: Optional[int] = None
    extra: dict = field(default_factory=dict)


@dataclass
class PaymentResponse:
    success: bool
    payment_url: Optional[str] = None
    authority: Optional[str] = None
    track_id: Optional[str] = None
    message: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class VerifyResponse:
    success: bool
    message: str = ""
    amount: Optional[int] = None  # verified amount in Toman
    ref_number: Optional[str] = None  # unique provider transaction ref (for double-spend check)
    already_verified: bool = False
    retryable: bool = False  # True on network/timeout/pending-confirmation
    extra: dict = field(default_factory=dict)


class PaymentGateway(ABC):
    name: str = "base"
    display_name: str = "Base Gateway"
    currency: str = "TOMAN"
    is_manual: bool = False
    requires_callback: bool = False

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    def _http_client(self, timeout: float | None = None) -> httpx.AsyncClient:
        t = timeout or settings.PAYMENT_TIMEOUT
        return httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=t, write=10.0, pool=10.0),
            verify=True,
            transport=self._transport,
            headers={"Accept": "application/json", "User-Agent": f"TinTinBot/{settings.VERSION}"},
        )

    @abstractmethod
    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        ...

    @abstractmethod
    async def verify_payment(self, authority: str, amount: int, **kwargs: Any) -> VerifyResponse:
        ...


def toman_to_rial(toman: int | float) -> int:
    return int(round(float(toman) * 10))


def safe_int(value: Any, default: int | None = None) -> int | None:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(float(str(value).replace(",", "").strip()))
    except (ValueError, TypeError):
        return default
