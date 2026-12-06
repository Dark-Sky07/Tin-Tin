"""
TinTin VPN Bot - Panel Adapter Base
All panel adapters implement this interface.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class PanelUser:
    username: str
    status: str = "active"  # active/disabled/expired
    data_limit: int = 0  # bytes, 0 = unlimited
    used_traffic: int = 0  # bytes
    expire_at: Optional[int] = None  # unix timestamp
    subscription_url: Optional[str] = None
    links: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PanelResult:
    success: bool
    message: str = ""
    user: Optional[PanelUser] = None
    data: Any = None


class PanelAdapter(ABC):
    """Base class for all panel adapters."""

    def __init__(self, base_url: str, username: str = None, password: str = None, api_token: str = None):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.api_token = api_token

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

    async def close(self):
        pass
