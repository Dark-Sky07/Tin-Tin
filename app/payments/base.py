"""
TinTin VPN Bot - Payment Gateway Base
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass
class PaymentRequest:
    amount: int  # Toman (for Rial gateways) or USDT cents etc.
    user_id: int
    description: str = "شارژ کیف پول TinTin"
    callback_url: str = ""
    extra: dict | None = None


@dataclass
class PaymentResponse:
    success: bool
    payment_url: Optional[str] = None
    authority: Optional[str] = None
    track_id: Optional[str] = None
    message: str = ""
    extra: dict = None


@dataclass
class VerifyResponse:
    success: bool
    message: str = ""
    amount: Optional[int] = None
    ref_number: Optional[str] = None


class PaymentGateway(ABC):
    name: str = "base"
    display_name: str = "Base Gateway"
    currency: str = "TOMAN"

    @abstractmethod
    async def create_payment(self, req: PaymentRequest) -> PaymentResponse:
        ...

    @abstractmethod
    async def verify_payment(self, authority: str, amount: int, **kwargs) -> VerifyResponse:
        ...
