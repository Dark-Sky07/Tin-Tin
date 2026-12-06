"""
TinTin VPN Bot - 3x-ui (X-UI) Adapter

Supports 3x-ui panel API (newer versions with /panel/api/* and legacy /inbounds/*).

Auth methods:
  1. API Token (Bearer) - recommended: Settings -> Security -> API Token
  2. Username/Password session login via /login (sets cookie)

Key endpoints:
  GET  /panel/api/inbounds/list
  POST /panel/api/clients/add          {email, inbound_ids, totalGB, expiryTime, ...}
  GET  /panel/api/clients/get/{email}
  POST /panel/api/clients/update/{email}
  POST /panel/api/clients/del/{email}
  POST /panel/api/clients/resetTraffic/{email}
  GET  /panel/api/clients/links/{email}  -> share links
  GET  /panel/api/clients/subLinks/{subId}
  GET  /panel/api/server/status

Legacy fallback paths (older 3x-ui):
  /inbounds/list, /inbound/addClient/{id}, etc.
"""
import logging
import time
import uuid
from typing import Optional

import httpx

from app.panels.base import PanelAdapter, PanelResult, PanelUser

logger = logging.getLogger(__name__)


class XuiAdapter(PanelAdapter):
    """Adapter for 3x-ui panel."""

    def __init__(self, base_url: str, username: str = None, password: str = None, api_token: str = None):
        super().__init__(base_url, username, password, api_token)
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=30.0,
            verify=True,
            headers={"Accept": "application/json"},
        )
        self._logged_in = False

    async def close(self):
        await self._client.aclose()

    async def _login(self) -> bool:
        if self.api_token:
            self._logged_in = True
            return True
        if self._logged_in:
            return True
        if not self.username or not self.password:
            return False
        try:
            resp = await self._client.post(
                "/login",
                json={"username": self.username, "password": self.password},
            )
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200 and (data.get("success") or "session" in str(resp.cookies)):
                self._logged_in = True
                return True
            # Try form-encoded (some versions)
            resp2 = await self._client.post(
                "/login",
                data={"username": self.username, "password": self.password},
            )
            if resp2.status_code == 200:
                self._logged_in = True
                return True
            logger.warning("3x-ui login failed: %s %s", resp.status_code, resp.text[:200])
            return False
        except Exception as e:
            logger.warning("3x-ui login error: %s", e)
            return False

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_token:
            h["Authorization"] = f"Bearer {self.api_token}"
        return h

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        if not self.api_token and not self._logged_in:
            await self._login()
        return await self._client.request(method, path, headers=self._headers(), **kwargs)

    def _unwrap(self, resp: httpx.Response):
        """3x-ui wraps responses as {success, msg, obj}. Return (ok, obj, msg)."""
        try:
            data = resp.json()
        except Exception:
            return False, None, resp.text[:200]
        if isinstance(data, dict) and "success" in data:
            return bool(data.get("success")), data.get("obj"), data.get("msg", "")
        return resp.status_code in (200, 201), data, ""

    async def test_connection(self) -> PanelResult:
        try:
            if not self.api_token:
                ok = await self._login()
                if not ok:
                    return PanelResult(success=False, message="لاگین ناموفق بود (یوزر/پسورد یا توکن اشتباه)")
            resp = await self._request("GET", "/panel/api/inbounds/list")
            ok, obj, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, message="اتصال موفق ✅", data=obj)
            # Legacy path
            resp2 = await self._request("GET", "/inbounds/list")
            ok2, obj2, msg2 = self._unwrap(resp2)
            if ok2:
                return PanelResult(success=True, message="اتصال موفق ✅ (legacy)", data=obj2)
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}")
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
            total_bytes = int(traffic_gb * 1024 * 1024 * 1024) if traffic_gb and traffic_gb > 0 else 0
            expiry_ms = int((time.time() + days * 86400) * 1000) if days and days > 0 else 0

            # New API: /panel/api/clients/add
            payload = {
                "email": username,
                "totalGB": total_bytes,
                "expiryTime": expiry_ms,
                "enable": True,
                "limitIp": 0,
                "inboundIds": inbound_ids or [],
            }
            resp = await self._request("POST", "/panel/api/clients/add", json=payload)
            ok, obj, msg = self._unwrap(resp)
            if ok:
                # Fetch links + sub link
                links = await self._fetch_links(username)
                sub = await self._fetch_sub_link(username)
                user = PanelUser(
                    username=username,
                    status="active",
                    data_limit=total_bytes,
                    expire_at=int(expiry_ms / 1000) if expiry_ms else None,
                    subscription_url=sub,
                    links=links,
                    raw=obj or {},
                )
                return PanelResult(success=True, message="یوزر ساخته شد ✅", user=user)

            # Legacy: add client to each inbound
            if inbound_ids:
                legacy_ok = False
                for iid in inbound_ids:
                    client = {
                        "id": str(uuid.uuid4()),
                        "email": username,
                        "totalGB": total_bytes,
                        "expiryTime": expiry_ms,
                        "enable": True,
                        "limitIp": 0,
                    }
                    r = await self._request("POST", f"/inbound/addClient/{iid}", json=client)
                    ok2, _, _ = self._unwrap(r)
                    if ok2:
                        legacy_ok = True
                if legacy_ok:
                    links = await self._fetch_links(username)
                    user = PanelUser(username=username, status="active", data_limit=total_bytes,
                                     expire_at=int(expiry_ms / 1000) if expiry_ms else None,
                                     links=links)
                    return PanelResult(success=True, message="یوزر ساخته شد ✅ (legacy)", user=user)

            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:300]}")
        except Exception as e:
            return PanelResult(success=False, message=f"خطا: {e}")

    async def _fetch_links(self, email: str) -> list[str]:
        try:
            resp = await self._request("GET", f"/panel/api/clients/links/{email}")
            ok, obj, _ = self._unwrap(resp)
            if ok and isinstance(obj, list):
                return obj
            if ok and isinstance(obj, dict):
                return list(obj.values()) if obj else []
        except Exception:
            pass
        return []

    async def _fetch_sub_link(self, email: str) -> Optional[str]:
        try:
            # Get client to find subId
            resp = await self._request("GET", f"/panel/api/clients/get/{email}")
            ok, obj, _ = self._unwrap(resp)
            if ok and isinstance(obj, dict):
                sub_id = obj.get("subId") or obj.get("subscriptionId")
                if sub_id:
                    # Subscription base is configured in panel settings; try common pattern
                    return f"{self.base_url}/sub/{sub_id}"
        except Exception:
            pass
        return None

    async def get_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("GET", f"/panel/api/clients/get/{username}")
            ok, obj, msg = self._unwrap(resp)
            if ok and isinstance(obj, dict):
                total = obj.get("totalGB") or 0
                used = obj.get("traffic") or obj.get("up") or 0
                exp_ms = obj.get("expiryTime") or 0
                links = await self._fetch_links(username)
                sub = await self._fetch_sub_link(username)
                user = PanelUser(
                    username=obj.get("email", username),
                    status="active" if obj.get("enable", True) else "disabled",
                    data_limit=int(total),
                    used_traffic=int(used),
                    expire_at=int(exp_ms / 1000) if exp_ms else None,
                    subscription_url=sub,
                    links=links,
                    raw=obj,
                )
                return PanelResult(success=True, user=user)
            return PanelResult(success=False, message=f"یوزر یافت نشد: {msg}")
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
            cur = await self.get_user(username)
            payload: dict = {}
            if traffic_gb is not None:
                payload["totalGB"] = int(traffic_gb * 1024 * 1024 * 1024) if traffic_gb > 0 else 0
            if status:
                payload["enable"] = (status == "active")
            if expire_ts is not None:
                payload["expiryTime"] = int(expire_ts * 1000) if expire_ts > 0 else 0
            elif days is not None:
                payload["expiryTime"] = int((time.time() + days * 86400) * 1000) if days > 0 else 0
            elif extend_days and cur.success and cur.user:
                base = max(cur.user.expire_at or 0, int(time.time()))
                payload["expiryTime"] = int((base + extend_days * 86400) * 1000)

            if not payload:
                return PanelResult(success=True, message="تغییری اعمال نشد", user=cur.user)

            resp = await self._request("POST", f"/panel/api/clients/update/{username}", json=payload)
            ok, obj, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, message="به‌روزرسانی شد ✅", user=(await self.get_user(username)).user)
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:300]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def delete_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("POST", f"/panel/api/clients/del/{username}")
            ok, _, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, message="حذف شد ✅")
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def reset_traffic(self, username: str) -> PanelResult:
        try:
            resp = await self._request("POST", f"/panel/api/clients/resetTraffic/{username}")
            ok, _, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, message="مصرف ریست شد ✅")
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_users(self, limit: int = 50, offset: int = 0) -> PanelResult:
        try:
            resp = await self._request("GET", "/panel/api/clients/list")
            ok, obj, msg = self._unwrap(resp)
            if ok and isinstance(obj, list):
                users = []
                for c in obj[offset:offset + limit]:
                    if isinstance(c, dict):
                        users.append(PanelUser(
                            username=c.get("email", ""),
                            status="active" if c.get("enable", True) else "disabled",
                            data_limit=int(c.get("totalGB") or 0),
                            used_traffic=int(c.get("traffic") or 0),
                            expire_at=int((c.get("expiryTime") or 0) / 1000) or None,
                            raw=c,
                        ))
                return PanelResult(success=True, data=users)
            return PanelResult(success=False, message=f"خطا: {msg}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_inbounds(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/panel/api/inbounds/list")
            ok, obj, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, data=obj)
            resp2 = await self._request("GET", "/inbounds/list")
            ok2, obj2, msg2 = self._unwrap(resp2)
            if ok2:
                return PanelResult(success=True, data=obj2)
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))

    async def get_stats(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/panel/api/server/status")
            ok, obj, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, data=obj)
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}")
        except Exception as e:
            return PanelResult(success=False, message=str(e))
