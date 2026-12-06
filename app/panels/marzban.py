"""
TinTin VPN Bot - Marzban Family Adapter
Supports: Marzban, Pasarguard, Phoenix, Alireza (all share Marzban API)

API Reference (Marzban):
  POST /api/admin/token          (form: username, password) -> {access_token}
  GET  /api/users                -> list
  POST /api/user                 -> create
  GET  /api/user/{username}      -> get
  PUT  /api/user/{username}      -> update
  DELETE /api/user/{username}    -> delete
  GET  /api/system               -> stats
  GET  /api/inbounds             -> inbounds
  POST /api/user/{username}/reset_data_usage
  Subscription: {base_url}/sub/{token}  (token from user response)
"""
import logging
import time
from typing import Optional

import httpx

from app.panels.base import PanelAdapter, PanelResult, PanelUser

logger = logging.getLogger(__name__)


class MarzbanAdapter(PanelAdapter):
    """Adapter for Marzban / Pasarguard / Phoenix / Alireza."""

    def __init__(self, base_url: str, username: str = None, password: str = None, api_token: str = None):
        super().__init__(base_url, username, password, api_token)
        self._token: Optional[str] = api_token
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=30.0,
            verify=True,
            headers={"Accept": "application/json"},
        )

    async def close(self):
        await self._client.aclose()

    async def _authenticate(self) -> bool:
        if self._token:
            return True
        if not self.username or not self.password:
            return False
        try:
            resp = await self._client.post(
                "/api/admin/token",
                data={"username": self.username, "password": self.password},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                self._token = data.get("access_token")
                return bool(self._token)
            logger.warning("Marzban auth failed: %s %s", resp.status_code, resp.text[:300])
            return False
        except Exception as e:
            logger.warning("Marzban auth error: %s", e)
            return False

    async def _headers(self) -> dict:
        if not self._token:
            await self._authenticate()
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = await self._headers()
        resp = await self._client.request(method, path, headers=headers, **kwargs)
        # Token expired -> re-auth once
        if resp.status_code == 401 and self.username and self.password:
            self._token = None
            headers = await self._headers()
            resp = await self._client.request(method, path, headers=headers, **kwargs)
        return resp

    def _parse_user(self, data: dict) -> PanelUser:
        # Marzban user format varies slightly between forks
        username = data.get("username", "")
        status = data.get("status", "active")
        data_limit = data.get("data_limit") or 0
        used = data.get("used_traffic") or data.get("data_limit_used") or 0
        expire = data.get("expire")  # unix timestamp or None
        sub_url = data.get("subscription_url")
        links = data.get("links") or data.get("subscription_links") or []
        # Fallback subscription URL construction
        if not sub_url and data.get("token"):
            sub_url = f"{self.base_url}/sub/{data['token']}"
        return PanelUser(
            username=username,
            status=status,
            data_limit=int(data_limit or 0),
            used_traffic=int(used or 0),
            expire_at=int(expire) if expire else None,
            subscription_url=sub_url,
            links=links if isinstance(links, list) else [],
            raw=data,
        )

    async def test_connection(self) -> PanelResult:
        try:
            ok = await self._authenticate()
            if not ok:
                return PanelResult(success=False, message="احراز هویت ناموفق بود (یوزر/پسورد اشتباه)")
            resp = await self._request("GET", "/api/system")
            if resp.status_code == 200:
                return PanelResult(success=True, message="اتصال موفق ✅", data=resp.json())
            # Some forks use /api/admin/system or root
            resp2 = await self._request("GET", "/api/users?limit=1")
            if resp2.status_code == 200:
                return PanelResult(success=True, message="اتصال موفق ✅")
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=f"خطای اتصال: {e}")

    async def create_user(
        self,
        username: str,
        traffic_gb: float = 0,
        days: int = 0,
        protocol: str = "vless",
        inbound_ids: Optional[list] = None,
    ) -> PanelResult:
        try:
            data_limit = int(traffic_gb * 1024 * 1024 * 1024) if traffic_gb and traffic_gb > 0 else 0
            expire = int(time.time() + days * 86400) if days and days > 0 else None

            # Build proxies dict based on protocol
            proto = (protocol or "vless").lower()
            proxies = {}
            if proto in ("vless", "vmess", "trojan", "shadowsocks"):
                proxies[proto] = {}
            else:
                proxies["vless"] = {}

            payload = {
                "username": username,
                "proxies": proxies,
                "data_limit": data_limit,
                "expire": expire,
                "status": "active",
            }
            # Inbounds filter (Marzban supports inbounds per protocol)
            if inbound_ids:
                payload["inbounds"] = {proto: inbound_ids}

            resp = await self._request("POST", "/api/user", json=payload)
            if resp.status_code in (200, 201):
                user = self._parse_user(resp.json())
                return PanelResult(success=True, message="یوزر ساخته شد ✅", user=user)
            if resp.status_code == 409:
                # Already exists -> get it
                got = await self.get_user(username)
                if got.success:
                    return PanelResult(success=True, message="یوزر از قبل وجود داشت", user=got.user)
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:300]}")
        except Exception as e:
            return PanelResult(success=False, message=f"خطا: {e}")

    async def get_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("GET", f"/api/user/{username}")
            if resp.status_code == 200:
                return PanelResult(success=True, user=self._parse_user(resp.json()))
            return PanelResult(success=False, message=f"یوزر یافت نشد ({resp.status_code})")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def update_user(
        self,
        username: str,
        traffic_gb: Optional[float] = None,
        days: Optional[int] = None,
        status: Optional[str] = None,
        extend_days: Optional[int] = None,
        expire_ts: Optional[int] = None,
    ) -> PanelResult:
        try:
            # Need current user to preserve fields
            cur = await self.get_user(username)
            if not cur.success or not cur.user:
                return PanelResult(success=False, message="یوزر یافت نشد")

            payload = {}
            if traffic_gb is not None:
                payload["data_limit"] = int(traffic_gb * 1024 * 1024 * 1024) if traffic_gb > 0 else 0
            if status:
                payload["status"] = status
            if expire_ts is not None:
                payload["expire"] = int(expire_ts) if expire_ts > 0 else None
            elif days is not None:
                payload["expire"] = int(time.time() + days * 86400) if days > 0 else None
            elif extend_days:
                base = max(cur.user.expire_at or 0, int(time.time()))
                payload["expire"] = base + extend_days * 86400

            if not payload:
                return PanelResult(success=True, message="تغییری اعمال نشد", user=cur.user)

            resp = await self._request("PUT", f"/api/user/{username}", json=payload)
            if resp.status_code == 200:
                return PanelResult(success=True, message="به‌روزرسانی شد ✅", user=self._parse_user(resp.json()))
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:300]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def delete_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("DELETE", f"/api/user/{username}")
            if resp.status_code in (200, 204):
                return PanelResult(success=True, message="حذف شد ✅")
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def reset_traffic(self, username: str) -> PanelResult:
        try:
            resp = await self._request("POST", f"/api/user/{username}/reset_data_usage")
            if resp.status_code in (200, 201):
                return PanelResult(success=True, message="مصرف ریست شد ✅")
            # Fallback: some forks use different endpoint
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_users(self, limit: int = 50, offset: int = 0) -> PanelResult:
        try:
            resp = await self._request("GET", f"/api/users?limit={limit}&offset={offset}")
            if resp.status_code == 200:
                data = resp.json()
                users = data.get("users", data) if isinstance(data, dict) else data
                parsed = [self._parse_user(u) for u in users] if isinstance(users, list) else []
                return PanelResult(success=True, data=parsed)
            return PanelResult(success=False, message=f"خطای {resp.status_code}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_inbounds(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/api/inbounds")
            if resp.status_code == 200:
                return PanelResult(success=True, data=resp.json())
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_stats(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/api/system")
            if resp.status_code == 200:
                return PanelResult(success=True, data=resp.json())
            return PanelResult(success=False, message=f"خطای {resp.status_code}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))
