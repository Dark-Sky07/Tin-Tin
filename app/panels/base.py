"""
TinTin VPN Bot - Panel Adapter Base
All panel adapters implement this interface.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlsplit

GIB = 1024 * 1024 * 1024


def extract_sub_token(url: Optional[str]) -> Optional[str]:
    """Extract the trailing path segment (subscription token) ignoring query/fragment."""
    if not url:
        return None
    path = urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] if path else None


def parse_expire_ts(value: Any) -> Optional[int]:
    """Normalize panel expiry (unix seconds, milliseconds, or ISO-8601 string) to unix seconds."""
    if value is None or value == "" or value == 0:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v <= 0:
            return None
        if v > 10_000_000_000:  # milliseconds
            v = v / 1000.0
        return int(v)
    if isinstance(value, str):
        s = value.strip()
        try:
            return parse_expire_ts(float(s))
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return None
    return None


@dataclass
class PanelUser:
    username: str
    status: str = "active"  # active/on_hold/disabled/expired/limited
    data_limit: int = 0  # bytes, 0 = unlimited
    used_traffic: int = 0  # bytes
    expire_at: Optional[int] = None  # unix timestamp (seconds)
    subscription_url: Optional[str] = None
    links: list[str] = field(default_factory=list)
    client_id: Optional[str] = None  # UUID / password used by 3x-ui legacy endpoints
    sub_id: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PanelResult:
    success: bool
    message: str = ""
    user: Optional[PanelUser] = None
    data: Any = None
    # "" | network | ambiguous | auth | not_found | conflict | bad_request | unsupported
    error_kind: str = ""


class PanelAdapter(ABC):
    """Base class for all panel adapters."""

    def __init__(
        self,
        base_url: str,
        username: str = None,
        password: str = None,
        api_token: str = None,
        subscription_base_url: str = None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.username = username
        self.password = password
        self.api_token = (api_token or "").strip() or None
        self.subscription_base_url = (subscription_base_url or "").strip().rstrip("/") or None

    def apply_subscription_override(self, panel_sub_url: Optional[str], token: Optional[str] = None) -> Optional[str]:
        """Rebuild subscription URL against subscription_base_url override if configured."""
        if not self.subscription_base_url:
            return panel_sub_url
        tok = token or extract_sub_token(panel_sub_url)
        if not tok:
            return panel_sub_url
        if "{token}" in self.subscription_base_url or "{sub_id}" in self.subscription_base_url:
            return self.subscription_base_url.replace("{token}", tok).replace("{sub_id}", tok)
        return f"{self.subscription_base_url}/{tok}"

    @abstractmethod
    async def test_connection(self) -> PanelResult:
        """Test if panel is reachable and credentials work."""

    @abstractmethod
    async def create_user(
        self,
        username: str,
        traffic_gb: float = 0,
        days: int = 0,
        protocol: str = "vless",
        inbound_ids: Optional[list] = None,
    ) -> PanelResult:
        """Create a new user on the panel."""

    @abstractmethod
    async def get_user(self, username: str) -> PanelResult:
        """Get user info."""

    @abstractmethod
    async def update_user(
        self,
        username: str,
        traffic_gb: Optional[float] = None,
        days: Optional[int] = None,
        status: Optional[str] = None,
        extend_days: Optional[int] = None,
        expire_ts: Optional[int] = None,
    ) -> PanelResult:
        """Update user (traffic, expiry, status)."""

    @abstractmethod
    async def delete_user(self, username: str) -> PanelResult:
        """Delete user."""

    @abstractmethod
    async def reset_traffic(self, username: str) -> PanelResult:
        """Reset user traffic usage."""

    @abstractmethod
    async def get_users(self, limit: int = 50, offset: int = 0) -> PanelResult:
        """List users."""

    @abstractmethod
    async def get_inbounds(self) -> PanelResult:
        """List inbounds/protocols available."""

    @abstractmethod
    async def get_stats(self) -> PanelResult:
        """Panel statistics (total users, online, etc.)."""

    async def revoke_subscription(self, username: str) -> PanelResult:
        """Rotate subscription token so old sub links stop working."""
        return PanelResult(success=False, message="این پنل از ابطال لینک سابسکریپشن پشتیبانی نمی‌کند.", error_kind="unsupported")

    async def close(self):
        pass
