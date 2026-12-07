"""
TinTin VPN Bot - Marzban Family Adapter
Supports: Marzban (Gozargah), Pasarguard, Phoenix, Alireza (Marzban API forks).

Verified against upstream sources:
  - Marzban:    POST /api/admin/token (OAuth2 form), /api/user, /api/user/{u}/reset_data_usage,
                /api/user/{u}/revoke_sub, /api/inbounds, /api/system; proxies + inbounds{proto:[tag]}.
  - Pasarguard: POST /api/admin/token, Bearer or X-Api-Key; group_ids[] + proxy_settings;
                POST /api/user/{u}/reset; GET /api/groups; expire may be int OR ISO-8601 datetime.
"""
import asyncio
import logging
import time
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.config import settings
from app.panels.base import GIB, PanelAdapter, PanelResult, PanelUser, extract_sub_token, parse_expire_ts
from app.utils.security import join_base_url, redact, register_secret

logger = logging.getLogger(__name__)

MARZBAN_PROTOCOLS = ("vless", "vmess", "trojan", "shadowsocks")
PASARGUARD_FLAVORS = {"pasarguard", "pasar_guard"}


def _error_kind(status_code: int) -> str:
    if status_code in (401, 403):
        return "auth"
    if status_code == 404:
        return "not_found"
    if status_code == 409:
        return "conflict"
    if status_code in (400, 405, 422):
        return "bad_request"
    return "network"


def _detail_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and "detail" in data:
            d = data["detail"]
            if isinstance(d, list):
                return "; ".join(str(x.get("msg", x)) if isinstance(x, dict) else str(x) for x in d)
            return str(d)
    except Exception:
        # Body was not the expected JSON shape - fall back to the raw text below.
        pass
    return resp.text[:250]


class MarzbanAdapter(PanelAdapter):
    """Adapter for Marzban / Pasarguard / Phoenix / Alireza."""

    def __init__(
        self,
        base_url: str,
        username: str = None,
        password: str = None,
        api_token: str = None,
        subscription_base_url: str = None,
        flavor: str = "marzban",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float | None = None,
    ):
        super().__init__(base_url, username, password, api_token, subscription_base_url)
        self.flavor = (flavor or "marzban").lower()
        self.is_pasarguard = self.flavor in PASARGUARD_FLAVORS
        self._token: Optional[str] = self.api_token
        self._use_x_api_key = False
        self._auth_lock = asyncio.Lock()
        self._inbounds_cache: tuple[float, Any] | None = None
        self._groups_cache: tuple[float, list[int]] | None = None
        if self.password:
            register_secret(self.password)
        if self.api_token:
            register_secret(self.api_token)
        self._client = httpx.AsyncClient(
            timeout=timeout or settings.PANEL_TIMEOUT or 20.0,
            verify=True,
            headers={"Accept": "application/json"},
            transport=transport,
            follow_redirects=False,
        )

    async def close(self):
        await self._client.aclose()

    def _url(self, path: str) -> str:
        return join_base_url(self.base_url, path)

    async def _authenticate(self) -> bool:
        if self._token:
            return True
        async with self._auth_lock:
            if self._token:
                return True
            if not self.username or not self.password:
                return False
            try:
                resp = await self._client.post(
                    self._url("/api/admin/token"),
                    data={"username": self.username, "password": self.password},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    self._token = data.get("access_token")
                    return bool(self._token)
                logger.warning("Marzban auth failed (%s): HTTP %s", self.base_url, resp.status_code)
                return False
            except Exception as e:
                logger.warning("Marzban auth error (%s): %s", self.base_url, redact(e))
                return False

    def _auth_headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._token:
            if self._use_x_api_key:
                h["X-Api-Key"] = self._token
            else:
                h["Authorization"] = f"Bearer {self._token}"
        return h

    async def _raw_request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Single authenticated request with one 401 re-auth retry (never retries POST mutations on network error)."""
        if not self._token and not await self._authenticate():
            raise PanelAuthError("احراز هویت پنل ناموفق بود (نام کاربری/رمز یا توکن اشتباه است).")
        extra_headers = kwargs.pop("headers", None) or {}
        headers = {**self._auth_headers(), **extra_headers}
        url = self._url(path)
        resp = await self._client.request(method, url, headers=headers, **kwargs)
        if resp.status_code == 401:
            # Pasarguard static API keys can use X-Api-Key instead of Bearer.
            if self.api_token and self.is_pasarguard and not self._use_x_api_key:
                self._use_x_api_key = True
                headers = {**self._auth_headers(), **extra_headers}
                resp = await self._client.request(method, url, headers=headers, **kwargs)
            if resp.status_code == 401 and self.username and self.password and not self.api_token:
                self._token = None
                if not await self._authenticate():
                    raise PanelAuthError("احراز هویت مجدد پنل ناموفق بود.")
                headers = {**self._auth_headers(), **extra_headers}
                resp = await self._client.request(method, url, headers=headers, **kwargs)
        return resp

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        return await self._raw_request(method, path, **kwargs)

    @staticmethod
    def _wrap_exc(e: Exception, mutating: bool = False) -> PanelResult:
        if isinstance(e, PanelAuthError):
            return PanelResult(success=False, message=str(e), error_kind="auth")
        kind = "ambiguous" if mutating else "network"
        return PanelResult(success=False, message=f"خطای ارتباط با پنل: {redact(e)}", error_kind=kind)

    def _parse_user(self, data: dict) -> PanelUser:
        username = data.get("username", "")
        status = data.get("status") or "active"
        data_limit = data.get("data_limit") or 0
        used = data.get("used_traffic") or data.get("data_limit_used") or 0
        expire = parse_expire_ts(data.get("expire"))
        sub_url = data.get("subscription_url") or None
        token = data.get("token")
        if not sub_url and token:
            sub_url = f"{self.base_url}/sub/{token}"
        elif sub_url and sub_url.startswith("/"):
            sub_url = join_base_url(self.base_url, sub_url)
        if not token and sub_url:
            token = extract_sub_token(sub_url)
        sub_url = self.apply_subscription_override(sub_url, token)
        links = data.get("links") or data.get("subscription_links") or []
        return PanelUser(
            username=username,
            status=status,
            data_limit=int(data_limit or 0),
            used_traffic=int(used or 0),
            expire_at=expire,
            subscription_url=sub_url,
            links=[str(x) for x in links] if isinstance(links, list) else [],
            raw=data,
        )

    async def test_connection(self) -> PanelResult:
        try:
            if not await self._authenticate():
                return PanelResult(success=False, message="احراز هویت ناموفق بود (یوزر/پسورد یا توکن اشتباه است)", error_kind="auth")
            resp = await self._request("GET", "/api/system")
            if resp.status_code == 200:
                return PanelResult(success=True, message="اتصال موفق ✅", data=resp.json())
            resp2 = await self._request("GET", "/api/users", params={"limit": 1, "offset": 0})
            if resp2.status_code == 200:
                return PanelResult(success=True, message="اتصال موفق ✅")
            return PanelResult(
                success=False, message=f"خطای {resp.status_code}: {_detail_text(resp)}",
                error_kind=_error_kind(resp.status_code),
            )
        except Exception as e:
            return self._wrap_exc(e)

    async def _marzban_proxy_payload(self, protocol: str, inbound_ids: Optional[list]) -> tuple[dict, dict]:
        """Build proxies + inbounds from live panel inbounds so enabled protocols always match real inbounds."""
        now = time.monotonic()
        inbounds_data = None
        if self._inbounds_cache and now - self._inbounds_cache[0] < 120:
            inbounds_data = self._inbounds_cache[1]
        else:
            try:
                r = await self._request("GET", "/api/inbounds")
                if r.status_code == 200:
                    inbounds_data = r.json()
                    self._inbounds_cache = (now, inbounds_data)
            except Exception:
                inbounds_data = None

        requested_tags = {str(x) for x in inbound_ids} if inbound_ids else None
        proxies: dict[str, dict] = {}
        inbounds_map: dict[str, list[str]] = {}
        if isinstance(inbounds_data, dict) and inbounds_data:
            for proto, items in inbounds_data.items():
                if proto not in MARZBAN_PROTOCOLS or not isinstance(items, list):
                    continue
                tags = []
                for item in items:
                    tag = str(item.get("tag", "")) if isinstance(item, dict) else str(item)
                    if not tag:
                        continue
                    if requested_tags is not None and tag not in requested_tags and str(item.get("id", "")) not in requested_tags:
                        continue
                    tags.append(tag)
                if tags:
                    inbounds_map[proto] = tags
                    proxies[proto] = {"method": "chacha20-ietf-poly1305"} if proto == "shadowsocks" else {}

        if not proxies:
            # Fallback when /api/inbounds is unavailable or filter matched nothing:
            # enable all standard protocols so at least one matches panel inbounds.
            for proto in MARZBAN_PROTOCOLS:
                proxies[proto] = {"method": "chacha20-ietf-poly1305"} if proto == "shadowsocks" else {}
            if requested_tags:
                proto_key = (protocol or "vless").lower()
                if proto_key not in MARZBAN_PROTOCOLS:
                    proto_key = "vless"
                inbounds_map[proto_key] = sorted(requested_tags)
        return proxies, inbounds_map

    async def _pasarguard_group_ids(self, inbound_ids: Optional[list]) -> list[int]:
        if inbound_ids:
            out = [int(x) for x in inbound_ids if str(x).isdigit()]
            if out:
                return out
        now = time.monotonic()
        if self._groups_cache and now - self._groups_cache[0] < 120:
            return self._groups_cache[1]
        r = await self._request("GET", "/api/groups", params={"limit": 200, "offset": 0})
        ids: list[int] = []
        if r.status_code == 200:
            data = r.json()
            groups = data.get("groups", data) if isinstance(data, dict) else data
            if isinstance(groups, list):
                ids = [int(g["id"]) for g in groups if isinstance(g, dict) and g.get("id") is not None]
        self._groups_cache = (now, ids)
        return ids

    async def create_user(
        self,
        username: str,
        traffic_gb: float = 0,
        days: int = 0,
        protocol: str = "vless",
        inbound_ids: Optional[list] = None,
    ) -> PanelResult:
        data_limit = int(traffic_gb * GIB) if traffic_gb and traffic_gb > 0 else 0
        expire = int(time.time() + days * 86400) if days and days > 0 else None
        try:
            if self.is_pasarguard:
                group_ids = await self._pasarguard_group_ids(inbound_ids)
                if not group_ids:
                    return PanelResult(
                        success=False,
                        message="هیچ گروهی (group) در پاسارگارد یافت نشد؛ ابتدا در پنل یک Group بسازید.",
                        error_kind="bad_request",
                    )
                payload: dict[str, Any] = {
                    "username": username, "group_ids": group_ids,
                    "data_limit": data_limit, "expire": expire, "status": "active",
                }
            else:
                proxies, inbounds_map = await self._marzban_proxy_payload(protocol, inbound_ids)
                payload = {
                    "username": username, "proxies": proxies, "data_limit": data_limit,
                    "expire": expire, "status": "active",
                }
                if inbounds_map:
                    payload["inbounds"] = inbounds_map
        except Exception as e:
            # Pre-flight failed before POST /api/user -> NOT ambiguous
            return self._wrap_exc(e, mutating=False)

        try:
            resp = await self._request("POST", "/api/user", json=payload)
        except Exception as e:
            return self._wrap_exc(e, mutating=True)

        if resp.status_code in (200, 201):
            user = self._parse_user(resp.json())
            return PanelResult(success=True, message="یوزر ساخته شد ✅", user=user)
        return PanelResult(
            success=False,
            message=f"خطای پنل ({resp.status_code}): {_detail_text(resp)}",
            error_kind=_error_kind(resp.status_code),
        )

    async def get_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("GET", f"/api/user/{quote(username, safe='')}")
            if resp.status_code == 200:
                return PanelResult(success=True, user=self._parse_user(resp.json()))
            return PanelResult(
                success=False,
                message=f"یوزر یافت نشد ({resp.status_code})" if resp.status_code == 404 else f"خطای {resp.status_code}: {_detail_text(resp)}",
                error_kind=_error_kind(resp.status_code),
            )
        except Exception as e:
            return self._wrap_exc(e)

    async def update_user(
        self,
        username: str,
        traffic_gb: Optional[float] = None,
        days: Optional[int] = None,
        status: Optional[str] = None,
        extend_days: Optional[int] = None,
        expire_ts: Optional[int] = None,
    ) -> PanelResult:
        cur = await self.get_user(username)
        if not cur.success or not cur.user:
            return cur

        payload: dict[str, Any] = {}
        if traffic_gb is not None:
            payload["data_limit"] = int(traffic_gb * GIB) if traffic_gb > 0 else 0
        if status:
            allowed = ("active", "disabled", "on_hold") if self.is_pasarguard else ("active", "disabled", "on_hold", "limited", "expired")
            if status in allowed:
                payload["status"] = status
        if expire_ts is not None:
            payload["expire"] = int(expire_ts) if expire_ts > 0 else None
        elif days is not None:
            payload["expire"] = int(time.time() + days * 86400) if days > 0 else None
        elif extend_days:
            base = max(cur.user.expire_at or 0, int(time.time()))
            payload["expire"] = base + extend_days * 86400
        if status == "active" and not self.is_pasarguard:
            # Clear Marzban on_hold fields when reactivating
            payload.setdefault("on_hold_expire_duration", None)
            payload.setdefault("on_hold_timeout", None)

        if not payload:
            return PanelResult(success=True, message="تغییری اعمال نشد", user=cur.user)

        try:
            resp = await self._request("PUT", f"/api/user/{quote(username, safe='')}", json=payload)
        except Exception as e:
            return self._wrap_exc(e, mutating=True)
        if resp.status_code == 200:
            return PanelResult(success=True, message="به‌روزرسانی شد ✅", user=self._parse_user(resp.json()))
        return PanelResult(success=False, message=f"خطای {resp.status_code}: {_detail_text(resp)}", error_kind=_error_kind(resp.status_code))

    async def delete_user(self, username: str) -> PanelResult:
        try:
            resp = await self._request("DELETE", f"/api/user/{quote(username, safe='')}")
        except Exception as e:
            return self._wrap_exc(e, mutating=True)
        if resp.status_code in (200, 204):
            return PanelResult(success=True, message="حذف شد ✅")
        return PanelResult(success=False, message=f"خطای {resp.status_code}: {_detail_text(resp)}", error_kind=_error_kind(resp.status_code))

    async def reset_traffic(self, username: str) -> PanelResult:
        u = quote(username, safe="")
        paths = [f"/api/user/{u}/reset", f"/api/user/{u}/reset_data_usage"] if self.is_pasarguard else [
            f"/api/user/{u}/reset_data_usage", f"/api/user/{u}/reset",
        ]
        last_resp = None
        try:
            for path in paths:
                resp = await self._request("POST", path)
                last_resp = resp
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                        user = self._parse_user(data) if isinstance(data, dict) and "username" in data else None
                    except Exception:
                        user = None
                    return PanelResult(success=True, message="مصرف ریست شد ✅", user=user)
                if resp.status_code not in (404, 405):
                    break
            return PanelResult(
                success=False,
                message=f"خطای {last_resp.status_code}: {_detail_text(last_resp)}" if last_resp is not None else "خطای ریست مصرف",
                error_kind=_error_kind(last_resp.status_code) if last_resp is not None else "network",
            )
        except Exception as e:
            return self._wrap_exc(e, mutating=True)

    async def revoke_subscription(self, username: str) -> PanelResult:
        try:
            resp = await self._request("POST", f"/api/user/{quote(username, safe='')}/revoke_sub")
        except Exception as e:
            return self._wrap_exc(e, mutating=True)
        if resp.status_code == 200:
            data = resp.json()
            return PanelResult(success=True, message="لینک سابسکریپشن جدید صادر شد ✅", user=self._parse_user(data) if isinstance(data, dict) else None)
        return PanelResult(success=False, message=f"خطای {resp.status_code}: {_detail_text(resp)}", error_kind=_error_kind(resp.status_code))

    async def get_users(self, limit: int = 50, offset: int = 0) -> PanelResult:
        try:
            resp = await self._request("GET", "/api/users", params={"limit": limit, "offset": offset})
            if resp.status_code == 200:
                data = resp.json()
                users = data.get("users", data) if isinstance(data, dict) else data
                parsed = [self._parse_user(u) for u in users] if isinstance(users, list) else []
                return PanelResult(success=True, data=parsed)
            return PanelResult(success=False, message=f"خطای {resp.status_code}", error_kind=_error_kind(resp.status_code))
        except Exception as e:
            return self._wrap_exc(e)

    async def get_inbounds(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/api/inbounds")
            if resp.status_code == 200:
                return PanelResult(success=True, data=resp.json())
            if self.is_pasarguard:
                # Pasarguard exposes inbounds under groups/core settings
                r2 = await self._request("GET", "/api/groups", params={"limit": 200})
                if r2.status_code == 200:
                    return PanelResult(success=True, data=r2.json())
            return PanelResult(success=False, message=f"خطای {resp.status_code}: {_detail_text(resp)}", error_kind=_error_kind(resp.status_code))
        except Exception as e:
            return self._wrap_exc(e)

    async def get_stats(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/api/system")
            if resp.status_code == 200:
                return PanelResult(success=True, data=resp.json())
            return PanelResult(success=False, message=f"خطای {resp.status_code}", error_kind=_error_kind(resp.status_code))
        except Exception as e:
            return self._wrap_exc(e)


class PanelAuthError(Exception):
    pass
