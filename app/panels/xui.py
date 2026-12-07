"""
TinTin VPN Bot - 3x-ui / Alireza x-ui Adapter

Verified against MHSanaei/3x-ui OpenAPI + Go controllers:
  Auth:
    - Bearer API token: Authorization: Bearer <token> (CSRF not required)
    - Cookie login: POST {base}/login (form or JSON) -> session cookie
      + GET {base}/csrf-token -> X-CSRF-Token header on unsafe methods (3x-ui v2.7+/v3)
  Modern first-class clients API:
    GET  /panel/api/inbounds/list
    POST /panel/api/clients/add                 {"client": {...}, "inboundIds": [int,...]}
    GET  /panel/api/clients/get/{email}         -> flattened client + inboundIds + traffic{up,down,...}
    POST /panel/api/clients/update/{email}      partial client JSON
    POST /panel/api/clients/del/{email}
    POST /panel/api/clients/resetTraffic/{email}
    GET  /panel/api/clients/links/{email}       -> ["vless://...", ...]
    POST /panel/api/setting/all                 -> subURI, subPath, subPort, subCertFile...
  Legacy inbound-scoped API (3x-ui <=2.5 & alireza0/x-ui):
    GET  /panel/api/inbounds/getClientTraffics/{email}
    POST /panel/api/inbounds/addClient          {"id": inbound_id, "settings": "{\"clients\":[...]}"}
    POST /panel/api/inbounds/updateClient/{uuid}
    POST /panel/api/inbounds/{inboundId}/delClient/{uuid}
    POST /panel/api/inbounds/{inboundId}/resetClientTraffic/{email}
"""
import asyncio
import base64
import json
import logging
import secrets
import string
import time
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import httpx

from app.config import settings
from app.panels.base import GIB, PanelAdapter, PanelResult, PanelUser, parse_expire_ts
from app.panels.marzban import PanelAuthError, _detail_text, _error_kind
from app.utils.security import join_base_url, redact, register_secret

logger = logging.getLogger(__name__)

_ALNUM = string.ascii_lowercase + string.digits


def _rand_sub_id(length: int = 16) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(length))


class XuiAdapter(PanelAdapter):
    """Adapter for 3x-ui (modern + legacy) and Alireza x-ui."""

    def __init__(
        self,
        base_url: str,
        username: str = None,
        password: str = None,
        api_token: str = None,
        subscription_base_url: str = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float | None = None,
    ):
        super().__init__(base_url, username, password, api_token, subscription_base_url)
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
        self._logged_in = False
        self._csrf_token: Optional[str] = None
        self._auth_lock = asyncio.Lock()
        self._modern_api: Optional[bool] = None  # None=unknown, True=/clients/*, False=legacy /inbounds/*
        self._settings_cache: tuple[float, dict] | None = None
        self._inbounds_cache: tuple[float, list[dict]] | None = None

    async def close(self):
        await self._client.aclose()

    def _url(self, path: str) -> str:
        return join_base_url(self.base_url, path)

    async def _login_locked(self) -> bool:
        if self.api_token:
            self._logged_in = True
            return True
        if not self.username or not self.password:
            return False
        # Form-encoded first (Gin ShouldBind on /login historically used form tags), JSON fallback.
        for mode in ("form", "json"):
            try:
                if mode == "form":
                    resp = await self._client.post(self._url("/login"), data={"username": self.username, "password": self.password})
                else:
                    resp = await self._client.post(
                        self._url("/login"), json={"username": self.username, "password": self.password},
                        headers={"Content-Type": "application/json"},
                    )
            except Exception as e:
                logger.warning("3x-ui login network error (%s): %s", self.base_url, redact(e))
                return False
            ok, _, msg = self._unwrap(resp)
            if resp.status_code == 200 and ok:
                self._logged_in = True
                self._csrf_token = None
                return True
        logger.warning("3x-ui login failed (%s): HTTP %s", self.base_url, resp.status_code)
        return False

    async def _ensure_login(self) -> bool:
        if self._logged_in:
            return True
        async with self._auth_lock:
            if self._logged_in:
                return True
            return await self._login_locked()

    async def _get_csrf(self, force: bool = False) -> Optional[str]:
        if self.api_token:
            return None
        if self._csrf_token and not force:
            return self._csrf_token
        try:
            resp = await self._client.get(self._url("/csrf-token"))
            if resp.status_code == 404:
                return None  # older 3x-ui without CSRF endpoint
            ok, obj, _ = self._unwrap(resp)
            if resp.status_code == 200 and ok:
                if isinstance(obj, str):
                    self._csrf_token = obj
                elif isinstance(obj, dict):
                    self._csrf_token = obj.get("token") or obj.get("csrfToken") or obj.get("csrf_token")
        except Exception:
            # Body was not the token envelope; _csrf_token simply stays empty.
            pass
        return self._csrf_token

    async def _headers(self, method: str, force_csrf: bool = False) -> dict[str, str]:
        h: dict[str, str] = {}
        if self.api_token:
            h["Authorization"] = f"Bearer {self.api_token}"
        elif method.upper() not in ("GET", "HEAD", "OPTIONS"):
            tok = await self._get_csrf(force=force_csrf)
            if tok:
                h["X-CSRF-Token"] = tok
        return h

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        if not await self._ensure_login():
            raise PanelAuthError("لاگین 3x-ui ناموفق بود (یوزر/پسورد یا توکن اشتباه است).")
        extra_headers = kwargs.pop("headers", None) or {}
        has_body = any(k in kwargs for k in ("json", "data", "content"))
        if has_body and "Content-Type" not in extra_headers:
            extra_headers["Content-Type"] = "application/json"
        url = self._url(path)
        headers = {**await self._headers(method), **extra_headers}
        resp = await self._client.request(method, url, headers=headers, **kwargs)
        if not self.api_token and resp.status_code in (401, 403):
            # Session expired or CSRF rejected -> re-login + re-mint CSRF once.
            self._logged_in = False
            self._csrf_token = None
            if not await self._ensure_login():
                raise PanelAuthError("احراز هویت مجدد 3x-ui ناموفق بود.")
            headers = {**await self._headers(method, force_csrf=True), **extra_headers}
            resp = await self._client.request(method, url, headers=headers, **kwargs)
        return resp

    def _unwrap(self, resp: httpx.Response) -> tuple[bool, Any, str]:
        try:
            data = resp.json()
        except Exception:
            return False, None, resp.text[:200]
        if isinstance(data, dict) and "success" in data:
            return bool(data.get("success")), data.get("obj"), str(data.get("msg") or "")
        return resp.status_code in (200, 201), data, ""

    @staticmethod
    def _wrap_exc(e: Exception, mutating: bool = False) -> PanelResult:
        if isinstance(e, PanelAuthError):
            return PanelResult(success=False, message=str(e), error_kind="auth")
        return PanelResult(
            success=False, message=f"خطای ارتباط با 3x-ui: {redact(e)}",
            error_kind="ambiguous" if mutating else "network",
        )

    # ── Settings & subscription URL ─────────────────────────

    async def _get_panel_settings(self) -> dict:
        now = time.monotonic()
        if self._settings_cache and now - self._settings_cache[0] < 300:
            return self._settings_cache[1]
        data: dict = {}
        try:
            resp = await self._request("POST", "/panel/api/setting/all", json={})
            ok, obj, _ = self._unwrap(resp)
            if ok and isinstance(obj, dict):
                data = obj
                self._settings_cache = (now, data)
        except Exception:
            # Caching is optional - the caller uses the returned data either way.
            pass
        return data

    def _build_sub_url(self, sub_id: Optional[str], panel_settings: dict | None = None) -> Optional[str]:
        if not sub_id:
            return None
        if self.subscription_base_url:
            if "{sub_id}" in self.subscription_base_url or "{token}" in self.subscription_base_url:
                return self.subscription_base_url.replace("{sub_id}", sub_id).replace("{token}", sub_id)
            return join_base_url(self.subscription_base_url, sub_id)
        st = panel_settings or {}
        sub_uri = (st.get("subURI") or "").strip()
        sub_path = (st.get("subPath") or "/sub/").strip()
        if not sub_path.startswith("/"):
            sub_path = "/" + sub_path
        if not sub_path.endswith("/"):
            sub_path += "/"
        if sub_uri:
            # 3x-ui GetPanelSubscriptionLinks returns subURI already ending with subPath.
            return join_base_url(sub_uri, sub_id)
        # Derive from panel public host + subPort when subURI is empty
        parts = urlsplit(self.base_url)
        host = parts.hostname or ""
        if not host:
            return None
        try:
            sub_port = int(st.get("subPort") or 2096)
        except (TypeError, ValueError):
            sub_port = 2096
        use_tls = bool(st.get("subCertFile")) or sub_port in (443, 8443, 2096)
        scheme = "https" if use_tls else "http"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = host if sub_port in ((443 if use_tls else 80),) else f"{host}:{sub_port}"
        return f"{scheme}://{netloc}{sub_path}{sub_id}"

    # ── Inbounds & links ────────────────────────────────────

    async def _list_inbounds(self, force: bool = False) -> list[dict]:
        now = time.monotonic()
        if not force and self._inbounds_cache and now - self._inbounds_cache[0] < 60:
            return self._inbounds_cache[1]
        resp = await self._request("GET", "/panel/api/inbounds/list")
        ok, obj, _ = self._unwrap(resp)
        if not ok or not isinstance(obj, list):
            raise RuntimeError(f"دریافت اینباندها ناموفق بود (HTTP {resp.status_code})")
        self._inbounds_cache = (now, obj)
        return obj

    async def _target_inbounds(self, protocol: str, inbound_ids: Optional[list]) -> list[dict]:
        inbounds = await self._list_inbounds()
        selected: list[dict] = []
        wanted = {int(x) for x in inbound_ids if str(x).lstrip("-").isdigit()} if inbound_ids else None
        proto_filter = (protocol or "").lower()
        for ib in inbounds:
            if not isinstance(ib, dict):
                continue
            if not ib.get("enable", True):
                continue
            iid = ib.get("id")
            if wanted is not None:
                if iid not in wanted:
                    continue
            elif proto_filter in ("vless", "vmess", "trojan", "shadowsocks"):
                if (ib.get("protocol") or "").lower() != proto_filter:
                    continue
            selected.append(ib)
        if not selected and wanted is not None:
            # Retry once with fresh list in case cache was stale
            inbounds = await self._list_inbounds(force=True)
            selected = [ib for ib in inbounds if isinstance(ib, dict) and ib.get("enable", True) and ib.get("id") in wanted]
        return selected

    @staticmethod
    def _needs_vision_flow(inbounds: list[dict]) -> bool:
        for ib in inbounds:
            if (ib.get("protocol") or "").lower() != "vless":
                continue
            try:
                ss = json.loads(ib.get("streamSettings") or "{}")
            except Exception:
                ss = ib.get("streamSettings") if isinstance(ib.get("streamSettings"), dict) else {}
            if ss.get("security") == "xtls" and (ss.get("network") or "tcp") in ("tcp", "kcp", "raw"):
                return True
        return False

    async def _fetch_links(self, email: str) -> list[str]:
        try:
            resp = await self._request("GET", f"/panel/api/clients/links/{quote(email, safe='')}")
            ok, obj, _ = self._unwrap(resp)
            if ok:
                if isinstance(obj, list):
                    return [str(x) for x in obj if x]
                if isinstance(obj, dict):
                    val = obj.get("links")
                    if isinstance(val, list):
                        return [str(x) for x in val if x]
        except Exception:
            # No subscription links on this inbound.
            pass
        return []

    def _build_links_from_inbounds(self, client: dict, inbounds: list[dict]) -> list[str]:
        """Fallback share-link builder when /clients/links/{email} is unavailable (legacy 3x-ui / x-ui)."""
        parts = urlsplit(self.subscription_base_url or self.base_url)
        req_host = parts.hostname or "127.0.0.1"
        links: list[str] = []
        for ib in inbounds:
            proto = (ib.get("protocol") or "").lower()
            port = ib.get("port")
            remark = quote(str(ib.get("remark") or client.get("email", "")), safe="")
            try:
                ss = json.loads(ib.get("streamSettings") or "{}")
            except Exception:
                ss = ib.get("streamSettings") if isinstance(ib.get("streamSettings"), dict) else {}
            network = ss.get("network") or "tcp"
            security = ss.get("security") or "none"
            host = req_host
            external = ib.get("externalProxy")
            if isinstance(external, list) and external:
                ep = external[0]
                if isinstance(ep, dict) and ep.get("force"):
                    host = ep.get("dest") or host
                    port = ep.get("port") or port
            query = [f"type={network}"]
            if security and security != "none":
                query.append(f"security={security}")
            if proto == "vless":
                flow = client.get("flow") or ""
                if flow and security == "xtls":
                    query.append(f"flow={flow}")
                if security == "tls":
                    tls_s = ss.get("tlsSettings") or {}
                    if tls_s.get("serverName"):
                        query.append(f"sni={tls_s['serverName']}")
                    alpn = tls_s.get("alpn")
                    if alpn:
                        query.append("alpn=" + quote(",".join(alpn)))
                    fp = (tls_s.get("settings") or {}).get("fingerprint")
                    if fp:
                        query.append(f"fp={fp}")
                elif security == "reality":
                    rs = ss.get("realitySettings") or {}
                    rset = rs.get("settings") or {}
                    snames = rs.get("serverNames") or []
                    if snames:
                        query.append(f"sni={snames[0]}")
                    if rset.get("publicKey"):
                        query.append(f"pbk={rset['publicKey']}")
                    if rset.get("fingerprint"):
                        query.append(f"fp={rset['fingerprint']}")
                    sids = rs.get("shortIds") or []
                    if sids:
                        query.append(f"sid={sids[0]}")
                    if rset.get("spiderX"):
                        query.append("spx=" + quote(rset["spiderX"]))
                if network == "ws":
                    ws = ss.get("wsSettings") or {}
                    query.append("path=" + quote(ws.get("path") or "/"))
                    wsh = (ws.get("headers") or {}).get("Host") or ws.get("host")
                    if wsh:
                        query.append(f"host={wsh}")
                elif network == "grpc":
                    gr = ss.get("grpcSettings") or {}
                    if gr.get("serviceName"):
                        query.append(f"serviceName={gr['serviceName']}")
                uid = client.get("id") or ""
                if uid:
                    links.append(f"vless://{uid}@{host}:{port}?{'&'.join(query)}#{remark}")
            elif proto == "trojan":
                pwd = client.get("password") or client.get("id") or ""
                if pwd:
                    links.append(f"trojan://{quote(pwd, safe='')}@{host}:{port}?{'&'.join(query)}#{remark}")
            elif proto == "vmess":
                vmess_obj = {
                    "v": "2", "ps": str(ib.get("remark") or client.get("email", "")),
                    "add": host, "port": str(port), "id": client.get("id") or "",
                    "aid": str(client.get("alterId") or 0), "scy": client.get("security") or "auto",
                    "net": network, "type": "none",
                    "host": ((ss.get("wsSettings") or {}).get("headers") or {}).get("Host", ""),
                    "path": (ss.get("wsSettings") or {}).get("path", "/"),
                    "tls": "tls" if security in ("tls", "reality", "xtls") else "",
                    "sni": (ss.get("tlsSettings") or {}).get("serverName", ""),
                }
                encoded = base64.b64encode(json.dumps(vmess_obj, ensure_ascii=False).encode("utf-8")).decode("ascii")
                links.append(f"vmess://{encoded}")
        return links

    # ── Parsing ─────────────────────────────────────────────

    def _parse_modern_client(self, obj: dict, email: str, links: list[str] | None = None, st: dict | None = None) -> PanelUser:
        # Modern 3x-ui flattens ClientRecord; tolerate {"client": {...}, "traffic": {...}} too.
        inner = obj.get("client") if isinstance(obj.get("client"), dict) else obj
        traffic = obj.get("traffic") if isinstance(obj.get("traffic"), dict) else {}
        up = int(traffic.get("up") or traffic.get("Up") or inner.get("up") or 0)
        down = int(traffic.get("down") or traffic.get("Down") or inner.get("down") or 0)
        total = int(inner.get("totalGB") or traffic.get("total") or inner.get("total") or 0)
        exp_ms = inner.get("expiryTime") if inner.get("expiryTime") is not None else traffic.get("expiryTime")
        exp_ts = parse_expire_ts(exp_ms)
        if exp_ms and isinstance(exp_ms, (int, float)) and 0 < exp_ms < 10_000_000_000:
            exp_ts = int(exp_ms // 1000)
        enable = bool(inner.get("enable", traffic.get("enable", True)))
        used = up + down
        now_s = int(time.time())
        if not enable:
            if exp_ts and exp_ts <= now_s:
                status = "expired"
            elif total > 0 and used >= total:
                status = "limited"
            else:
                status = "disabled"
        else:
            status = "active"
        sub_id = inner.get("subId") or inner.get("subscriptionId")
        return PanelUser(
            username=inner.get("email") or email,
            status=status,
            data_limit=total,
            used_traffic=used,
            expire_at=exp_ts,
            subscription_url=self._build_sub_url(sub_id, st),
            links=links or [],
            client_id=inner.get("id") or inner.get("password"),
            sub_id=sub_id,
            raw=obj,
        )

    # ── Public API ──────────────────────────────────────────

    async def test_connection(self) -> PanelResult:
        try:
            if not await self._ensure_login():
                return PanelResult(success=False, message="لاگین 3x-ui ناموفق بود (یوزر/پسورد یا توکن اشتباه است)", error_kind="auth")
            inbounds = await self._list_inbounds(force=True)
            # Detect modern vs legacy clients endpoint without mutating anything.
            r = await self._request("GET", "/panel/api/clients/list")
            if r.status_code != 404:
                ok, _, _ = self._unwrap(r)
                if ok or r.status_code == 200:
                    self._modern_api = True
            return PanelResult(success=True, message=f"اتصال موفق ✅ ({len(inbounds)} اینباند فعال/ثبت‌شده)", data={"inbounds": len(inbounds)})
        except Exception as e:
            return self._wrap_exc(e)

    async def _detect_modern(self, email: str = "__tintin_probe__") -> bool:
        if self._modern_api is not None:
            return self._modern_api
        resp = await self._request("GET", f"/panel/api/clients/get/{quote(email, safe='')}")
        if resp.status_code == 404:
            self._modern_api = False
        else:
            # 3x-ui modern returns HTTP 200 with success:false when client not found
            self._modern_api = True
        return self._modern_api

    async def create_user(
        self,
        username: str,
        traffic_gb: float = 0,
        days: int = 0,
        protocol: str = "vless",
        inbound_ids: Optional[list] = None,
    ) -> PanelResult:
        total_bytes = int(traffic_gb * GIB) if traffic_gb and traffic_gb > 0 else 0
        expiry_ms = int((time.time() + days * 86400) * 1000) if days and days > 0 else 0
        try:
            targets = await self._target_inbounds(protocol, inbound_ids)
            if not targets:
                return PanelResult(
                    success=False,
                    message="هیچ اینباند فعالی مطابق پروتکل/فیلتر پلن در 3x-ui یافت نشد.",
                    error_kind="bad_request",
                )
            modern = await self._detect_modern(username)
            flow = "xtls-rprx-vision" if self._needs_vision_flow(targets) else ""
            sub_id = _rand_sub_id(16)
            client: dict[str, Any] = {
                "id": str(__import__("uuid").uuid4()),
                "email": username,
                "enable": True,
                "totalGB": total_bytes,
                "expiryTime": expiry_ms,
                "limitIp": 0,
                "subId": sub_id,
                "reset": 0,
                "tgId": 0,
            }
            if flow:
                client["flow"] = flow
            # If only trojan inbounds exist, 3x-ui uses password; provide both.
            if any((ib.get("protocol") or "").lower() == "trojan" for ib in targets):
                client["password"] = secrets.token_hex(12)
        except Exception as e:
            return self._wrap_exc(e, mutating=False)

        target_ids = [int(ib["id"]) for ib in targets]
        if modern:
            try:
                resp = await self._request("POST", "/panel/api/clients/add", json={"client": client, "inboundIds": target_ids})
            except Exception as e:
                return self._wrap_exc(e, mutating=True)
            ok, obj, msg = self._unwrap(resp)
            if not ok:
                low = (msg or "").lower()
                kind = "conflict" if ("exist" in low or "duplicate" in low or "تکراری" in low) else (
                    "bad_request" if resp.status_code in (400, 422) else "network"
                )
                return PanelResult(success=False, message=f"خطای ساخت کاربر 3x-ui: {msg or _detail_text(resp)}", error_kind=kind)
        else:
            # Legacy: add to each inbound individually.
            # Preflight duplicate check to avoid partial creation when email already exists.
            pre = await self.get_user(username)
            if pre.success and pre.user:
                return PanelResult(success=False, message="کاربری با این نام از قبل در 3x-ui وجود دارد.", error_kind="conflict")
            added: list[int] = []
            last_msg = ""
            for iid in target_ids:
                body = {"id": iid, "settings": json.dumps({"clients": [client]})}
                try:
                    resp = await self._request("POST", "/panel/api/inbounds/addClient", json=body)
                except Exception as e:
                    res = self._wrap_exc(e, mutating=True)
                    res.message = f"پس از افزودن به {len(added)} اینباند خطا رخ داد: {res.message}"
                    return res
                ok, _, msg = self._unwrap(resp)
                if ok:
                    added.append(iid)
                else:
                    last_msg = msg or _detail_text(resp)
                    break
            if len(added) != len(target_ids):
                # Compensate partial legacy creation immediately so we never leave half-attached clients.
                if added:
                    await self._legacy_delete(username, added)
                return PanelResult(success=False, message=f"افزودن به اینباند ناموفق بود: {last_msg}", error_kind="bad_request")

        st = await self._get_panel_settings()
        links = await self._fetch_links(username) or self._build_links_from_inbounds(client, targets)
        user = PanelUser(
            username=username, status="active", data_limit=total_bytes, used_traffic=0,
            expire_at=int(expiry_ms // 1000) if expiry_ms else None,
            subscription_url=self._build_sub_url(sub_id, st), links=links,
            client_id=client.get("id"), sub_id=sub_id, raw={"client": client, "inboundIds": target_ids},
        )
        return PanelResult(success=True, message="یوزر ساخته شد ✅", user=user)

    async def get_user(self, username: str) -> PanelResult:
        email_q = quote(username, safe="")
        try:
            modern = await self._detect_modern(username)
            if modern:
                resp = await self._request("GET", f"/panel/api/clients/get/{email_q}")
                ok, obj, msg = self._unwrap(resp)
                if ok and isinstance(obj, dict) and obj:
                    st = await self._get_panel_settings()
                    links = await self._fetch_links(username)
                    return PanelResult(success=True, user=self._parse_modern_client(obj, username, links, st))
                if resp.status_code == 404:
                    self._modern_api = False
                    modern = False
                else:
                    return PanelResult(success=False, message=f"کاربر در 3x-ui یافت نشد: {msg or 'not found'}", error_kind="not_found")
            if not modern:
                return await self._legacy_get(username)
            return PanelResult(success=False, message="کاربر یافت نشد", error_kind="not_found")
        except Exception as e:
            return self._wrap_exc(e)

    async def _legacy_get(self, username: str) -> PanelResult:
        inbounds = await self._list_inbounds(force=True)
        matches: list[tuple[dict, dict]] = []
        for ib in inbounds:
            try:
                s = json.loads(ib.get("settings") or "{}")
            except Exception as exc:
                logger.warning("inbound %s has unparseable settings: %s", ib.get("id"), exc)
                continue
            for cl in s.get("clients") or []:
                if isinstance(cl, dict) and cl.get("email") == username:
                    matches.append((ib, cl))
        if not matches:
            return PanelResult(success=False, message="کاربر در 3x-ui یافت نشد (404)", error_kind="not_found")
        # Fetch traffic counters (3x-ui getClientTraffics returns first match or list)
        up = down = 0
        total = 0
        exp_ms = 0
        enable = any(cl.get("enable", True) for _, cl in matches)
        try:
            r = await self._request("GET", f"/panel/api/inbounds/getClientTraffics/{quote(username, safe='')}")
            ok, obj, _ = self._unwrap(r)
            items = obj if isinstance(obj, list) else ([obj] if isinstance(obj, dict) else [])
            if items:
                up = sum(int(t.get("up") or 0) for t in items)
                down = sum(int(t.get("down") or 0) for t in items)
                total = max(int(t.get("total") or 0) for t in items)
                exp_ms = max(int(t.get("expiryTime") or 0) for t in items)
                enable = any(bool(t.get("enable", True)) for t in items)
        except Exception as exc:
            logger.warning("3x-ui traffic record for %s unreadable: %s", username, exc)
        if not total:
            total = max(int(cl.get("totalGB") or 0) for _, cl in matches)
        if not exp_ms:
            exp_ms = max(int(cl.get("expiryTime") or 0) for _, cl in matches)
        first_ib, first_cl = matches[0]
        exp_ts = int(exp_ms // 1000) if exp_ms > 0 else None
        used = up + down
        if not enable:
            status = "expired" if (exp_ts and exp_ts <= int(time.time())) else ("limited" if (total > 0 and used >= total) else "disabled")
        else:
            status = "active"
        st = await self._get_panel_settings()
        sub_id = first_cl.get("subId") or first_cl.get("subscriptionId")
        links = await self._fetch_links(username) or self._build_links_from_inbounds(first_cl, [ib for ib, _ in matches])
        user = PanelUser(
            username=username, status=status, data_limit=total, used_traffic=used, expire_at=exp_ts,
            subscription_url=self._build_sub_url(sub_id, st), links=links,
            client_id=first_cl.get("id") or first_cl.get("password"), sub_id=sub_id,
            raw={"inbound_ids": [ib["id"] for ib, _ in matches], "client": first_cl},
        )
        return PanelResult(success=True, user=user)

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
            payload["totalGB"] = int(traffic_gb * GIB) if traffic_gb > 0 else 0
        if status:
            payload["enable"] = status in ("active", "on_hold")
        if expire_ts is not None:
            payload["expiryTime"] = int(expire_ts * 1000) if expire_ts > 0 else 0
        elif days is not None:
            payload["expiryTime"] = int((time.time() + days * 86400) * 1000) if days > 0 else 0
        elif extend_days:
            base = max(cur.user.expire_at or 0, int(time.time()))
            payload["expiryTime"] = int((base + extend_days * 86400) * 1000)
        if not payload:
            return PanelResult(success=True, message="تغییری اعمال نشد", user=cur.user)

        try:
            if self._modern_api:
                resp = await self._request("POST", f"/panel/api/clients/update/{quote(username, safe='')}", json=payload)
                ok, _, msg = self._unwrap(resp)
                if not ok:
                    return PanelResult(success=False, message=f"خطای بروزرسانی 3x-ui: {msg or _detail_text(resp)}", error_kind=_error_kind(resp.status_code))
            else:
                inbounds = await self._list_inbounds(force=True)
                target_set = set((cur.user.raw or {}).get("inbound_ids") or [])
                for ib in inbounds:
                    if ib.get("id") not in target_set:
                        continue
                    try:
                        s = json.loads(ib.get("settings") or "{}")
                    except Exception as exc:
                        logger.warning("inbound %s has unparseable settings: %s", ib.get("id"), exc)
                        continue
                    for cl in s.get("clients") or []:
                        if isinstance(cl, dict) and cl.get("email") == username:
                            updated = {**cl, **payload}
                            if "totalGB" not in cl and "totalGB" in payload:
                                updated["totalGB"] = payload["totalGB"]
                            cid = cl.get("id") or cl.get("password")
                            r = await self._request(
                                "POST", f"/panel/api/inbounds/updateClient/{quote(str(cid), safe='')}",
                                json={"id": ib["id"], "settings": json.dumps({"clients": [updated]})},
                            )
                            ok, _, msg = self._unwrap(r)
                            if not ok:
                                return PanelResult(success=False, message=f"خطای بروزرسانی اینباند: {msg}", error_kind="bad_request")
        except Exception as e:
            return self._wrap_exc(e, mutating=True)
        refreshed = await self.get_user(username)
        return PanelResult(success=True, message="به‌روزرسانی شد ✅", user=refreshed.user or cur.user)

    async def _legacy_delete(self, username: str, inbound_ids: list[int] | None = None) -> None:
        inbounds = await self._list_inbounds(force=True)
        for ib in inbounds:
            if inbound_ids is not None and ib.get("id") not in inbound_ids:
                continue
            try:
                s = json.loads(ib.get("settings") or "{}")
            except Exception as exc:
                logger.warning("inbound %s has unparseable settings: %s", ib.get("id"), exc)
                continue
            for cl in s.get("clients") or []:
                if isinstance(cl, dict) and cl.get("email") == username:
                    cid = cl.get("id") or cl.get("password")
                    try:
                        await self._request("POST", f"/panel/api/inbounds/{ib['id']}/delClient/{quote(str(cid), safe='')}", json={})
                    except Exception:
                        logger.warning("Legacy 3x-ui compensation delete failed for %s on inbound %s", username, ib.get("id"))

    async def delete_user(self, username: str) -> PanelResult:
        try:
            if await self._detect_modern(username):
                resp = await self._request("POST", f"/panel/api/clients/del/{quote(username, safe='')}", json={})
                ok, _, msg = self._unwrap(resp)
                if ok:
                    return PanelResult(success=True, message="حذف شد ✅")
                return PanelResult(success=False, message=f"خطای حذف: {msg or _detail_text(resp)}", error_kind=_error_kind(resp.status_code))
            cur = await self._legacy_get(username)
            if not cur.success:
                return PanelResult(success=True, message="کاربر از قبل وجود نداشت ✅")
            await self._legacy_delete(username)
            return PanelResult(success=True, message="حذف شد ✅")
        except Exception as e:
            return self._wrap_exc(e, mutating=True)

    async def reset_traffic(self, username: str) -> PanelResult:
        try:
            if await self._detect_modern(username):
                resp = await self._request("POST", f"/panel/api/clients/resetTraffic/{quote(username, safe='')}", json={})
                ok, _, msg = self._unwrap(resp)
                if ok:
                    return PanelResult(success=True, message="مصرف ریست شد ✅")
                if resp.status_code == 404:
                    self._modern_api = False
                else:
                    return PanelResult(success=False, message=f"خطای ریست مصرف: {msg or _detail_text(resp)}", error_kind=_error_kind(resp.status_code))
            cur = await self._legacy_get(username)
            if not cur.success:
                return cur
            for iid in (cur.user.raw or {}).get("inbound_ids") or []:
                r = await self._request("POST", f"/panel/api/inbounds/{iid}/resetClientTraffic/{quote(username, safe='')}", json={})
                ok, _, msg = self._unwrap(r)
                if not ok:
                    return PanelResult(success=False, message=f"خطای ریست مصرف: {msg}", error_kind="bad_request")
            return PanelResult(success=True, message="مصرف ریست شد ✅")
        except Exception as e:
            return self._wrap_exc(e, mutating=True)

    async def revoke_subscription(self, username: str) -> PanelResult:
        new_sub = _rand_sub_id(16)
        try:
            cur = await self.get_user(username)
            if not cur.success or not cur.user:
                return cur
            if self._modern_api:
                r = await self._request("POST", f"/panel/api/clients/update/{quote(username, safe='')}", json={"subId": new_sub})
                ok, _, msg = self._unwrap(r)
                if not ok:
                    return PanelResult(success=False, message=f"ابطال لینک ناموفق بود: {msg}", error_kind="bad_request")
            else:
                inbounds = await self._list_inbounds(force=True)
                target_set = set((cur.user.raw or {}).get("inbound_ids") or [])
                for ib in inbounds:
                    if ib.get("id") not in target_set:
                        continue
                    s = json.loads(ib.get("settings") or "{}")
                    for cl in s.get("clients") or []:
                        if cl.get("email") == username:
                            cl["subId"] = new_sub
                            cid = cl.get("id") or cl.get("password")
                            await self._request(
                                "POST", f"/panel/api/inbounds/updateClient/{quote(str(cid), safe='')}",
                                json={"id": ib["id"], "settings": json.dumps({"clients": [cl]})},
                            )
            refreshed = await self.get_user(username)
            return PanelResult(success=True, message="لینک سابسکریپشن جدید صادر شد ✅", user=refreshed.user)
        except Exception as e:
            return self._wrap_exc(e, mutating=True)

    async def get_users(self, limit: int = 50, offset: int = 0) -> PanelResult:
        try:
            if await self._detect_modern():
                resp = await self._request("GET", "/panel/api/clients/list")
                ok, obj, msg = self._unwrap(resp)
                if ok and isinstance(obj, list):
                    st = await self._get_panel_settings()
                    users = [self._parse_modern_client(c, c.get("email", ""), st=st) for c in obj[offset:offset + limit] if isinstance(c, dict)]
                    return PanelResult(success=True, data=users)
                return PanelResult(success=False, message=f"خطا: {msg}", error_kind=_error_kind(resp.status_code))
            # Legacy fallback: aggregate from inbounds
            inbounds = await self._list_inbounds(force=True)
            seen: dict[str, dict] = {}
            for ib in inbounds:
                s = json.loads(ib.get("settings") or "{}")
                for cl in s.get("clients") or []:
                    em = cl.get("email")
                    if em and em not in seen:
                        seen[em] = cl
            users = [
                PanelUser(
                    username=em, status="active" if cl.get("enable", True) else "disabled",
                    data_limit=int(cl.get("totalGB") or 0),
                    expire_at=int((cl.get("expiryTime") or 0) // 1000) or None, raw=cl,
                )
                for em, cl in list(seen.items())[offset:offset + limit]
            ]
            return PanelResult(success=True, data=users)
        except Exception as e:
            return self._wrap_exc(e)

    async def get_inbounds(self) -> PanelResult:
        try:
            return PanelResult(success=True, data=await self._list_inbounds(force=True))
        except Exception as e:
            return self._wrap_exc(e)

    async def get_stats(self) -> PanelResult:
        try:
            resp = await self._request("GET", "/panel/api/server/status")
            ok, obj, msg = self._unwrap(resp)
            if ok:
                return PanelResult(success=True, data=obj)
            return PanelResult(success=False, message=f"خطا: {msg or resp.text[:200]}", error_kind=_error_kind(resp.status_code))
        except Exception as e:
            return self._wrap_exc(e)
