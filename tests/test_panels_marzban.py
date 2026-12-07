import time
import unittest
from unittest.mock import AsyncMock

import httpx

from app.database import Panel, Plan, SessionLocal, get_or_create_user
from app.panels.base import PanelResult
from app.panels.manager import PanelManager
from app.panels.marzban import MarzbanAdapter
from tests.helpers import license_env, temp_db


class MarzbanAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_base_path_preserved_and_token_refresh_on_401(self):
        seen = []
        token_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal token_calls
            seen.append(str(request.url))
            assert request.url.path.startswith("/dashboard/api/"), f"base path lost: {request.url}"
            if request.url.path == "/dashboard/api/admin/token":
                token_calls += 1
                assert b"username=admin" in request.content and b"password=secret" in request.content
                return httpx.Response(200, json={"access_token": f"tok-{token_calls}"})
            if request.url.path == "/dashboard/api/system":
                auth = request.headers.get("Authorization")
                if auth == "Bearer stale-token":
                    return httpx.Response(401, json={"detail": "Token expired"})
                if auth == "Bearer tok-1":
                    return httpx.Response(200, json={"users_total": 12, "version": "0.8.4"})
            return httpx.Response(404)

        ad = MarzbanAdapter("https://panel.example:8443/dashboard/", "admin", "secret", transport=httpx.MockTransport(handler))
        try:
            ad._token = "stale-token"  # simulate cached token now expired
            res = await ad.test_connection()
            self.assertTrue(res.success, res.message)
            self.assertEqual(token_calls, 1)
        finally:
            await ad.close()

    async def test_create_user_maps_live_inbounds_and_subscription_override(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/api/inbounds"):
                return httpx.Response(200, json={
                    "vless": [{"tag": "VLESS-WS", "protocol": "vless"}, {"tag": "VLESS-REALITY", "protocol": "vless"}],
                    "trojan": [{"tag": "TROJAN-TLS", "protocol": "trojan"}],
                    "shadowsocks": [{"tag": "SS", "protocol": "shadowsocks"}],
                })
            if request.url.path.endswith("/api/user") and request.method == "POST":
                import json
                captured.update(json.loads(request.content))
                return httpx.Response(200, json={
                    "username": captured["username"], "status": "active",
                    "data_limit": captured["data_limit"], "used_traffic": 0,
                    "expire": captured["expire"],
                    "subscription_url": "/sub/internal-token-abc?format=json&v=2",
                    "links": ["vless://uuid@h:443?type=ws&security=tls#x"],
                })
            return httpx.Response(404)

        ad = MarzbanAdapter(
            "https://panel.example", api_token="jwt",
            subscription_base_url="https://cdn.example.com/sub",
            transport=httpx.MockTransport(handler),
        )
        try:
            before = int(time.time())
            res = await ad.create_user("u_test", traffic_gb=50, days=30, protocol="vless", inbound_ids=["VLESS-REALITY", "TROJAN-TLS"])
            self.assertTrue(res.success, res.message)
            self.assertEqual(captured["data_limit"], 50 * 1024**3)
            self.assertGreaterEqual(captured["expire"], before + 30 * 86400)
            self.assertEqual(captured["inbounds"], {"vless": ["VLESS-REALITY"], "trojan": ["TROJAN-TLS"]})
            self.assertNotIn("shadowsocks", captured["proxies"])
            self.assertEqual(res.user.subscription_url, "https://cdn.example.com/sub/internal-token-abc")
        finally:
            await ad.close()

    async def test_conflict_and_ambiguous_classification(self):
        def conflict_handler(request):
            return httpx.Response(409, json={"detail": "User already exists"})

        ad = MarzbanAdapter("https://p.example", api_token="t", transport=httpx.MockTransport(conflict_handler))
        try:
            r = await ad.create_user("dup", 10, 30)
            self.assertFalse(r.success)
            self.assertEqual(r.error_kind, "conflict")
        finally:
            await ad.close()

        def timeout_handler(request):
            if request.url.path.endswith("/api/inbounds"):
                return httpx.Response(200, json={})
            raise httpx.ReadTimeout("timed out", request=request)

        ad2 = MarzbanAdapter("https://p.example", api_token="t", transport=httpx.MockTransport(timeout_handler))
        try:
            r2 = await ad2.create_user("u", 10, 30)
            self.assertFalse(r2.success)
            self.assertEqual(r2.error_kind, "ambiguous")
        finally:
            await ad2.close()


class PasarguardAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_pasarguard_groups_iso_expire_reset_and_x_api_key(self):
        seen_auth = []
        created = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path != "/api/admin/token":
                seen_auth.append((path, request.headers.get("Authorization"), request.headers.get("X-Api-Key")))
                # First Bearer static key rejected -> must retry with X-Api-Key
                if request.headers.get("Authorization") == "Bearer pg-key" and not request.headers.get("X-Api-Key"):
                    return httpx.Response(401, json={"detail": "use x-api-key"})
            if path == "/api/groups":
                return httpx.Response(200, json={"groups": [{"id": 3, "name": "g3"}, {"id": 7, "name": "g7"}]})
            if path == "/api/user" and request.method == "POST":
                import json
                created.update(json.loads(request.content))
                return httpx.Response(201, json={
                    "id": 55, "username": created["username"], "status": "active",
                    "used_traffic": 1024, "data_limit": created["data_limit"],
                    "expire": "2030-01-02T03:04:05Z",
                    "subscription_url": "https://pg.example/sub/pg-tok-1",
                })
            if path == "/api/user/u_pg/reset" and request.method == "POST":
                return httpx.Response(200, json={
                    "id": 55, "username": "u_pg", "status": "active", "used_traffic": 0,
                    "data_limit": created["data_limit"], "expire": "2030-01-02T03:04:05Z",
                    "subscription_url": "https://pg.example/sub/pg-tok-1",
                })
            if path == "/api/user/u_pg/reset_data_usage":
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(404)

        ad = MarzbanAdapter("https://pg.example", api_token="pg-key", flavor="pasarguard", transport=httpx.MockTransport(handler))
        try:
            res = await ad.create_user("u_pg", traffic_gb=20, days=30)
            self.assertTrue(res.success, res.message)
            self.assertEqual(created["group_ids"], [3, 7])
            self.assertNotIn("proxies", created)
            self.assertNotIn("inbounds", created)
            import calendar
            expected_ts = calendar.timegm((2030, 1, 2, 3, 4, 5))
            self.assertEqual(res.user.expire_at, expected_ts)
            rr = await ad.reset_traffic("u_pg")
            self.assertTrue(rr.success, rr.message)
            self.assertEqual(rr.user.used_traffic, 0)
        finally:
            await ad.close()

    async def test_pasarguard_without_groups_fails_cleanly_before_post(self):
        def handler(request):
            if request.url.path == "/api/groups":
                return httpx.Response(200, json={"groups": []})
            raise AssertionError(f"Unexpected mutation request: {request.method} {request.url}")

        ad = MarzbanAdapter("https://pg.example", api_token="k", flavor="pasarguard", transport=httpx.MockTransport(handler))
        try:
            res = await ad.create_user("u_pg", 10, 30)
            self.assertFalse(res.success)
            self.assertEqual(res.error_kind, "bad_request")
        finally:
            await ad.close()


class PanelManagerFailoverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._db = temp_db()
        self._db.__enter__()
        self._lic = license_env(vip=True)
        self._lic.__enter__()
        get_or_create_user(1, "a", "A")
        db = SessionLocal()
        try:
            p1 = Panel(name="p1", panel_type="marzban", base_url="https://p1", priority=1, is_active=True)
            p2 = Panel(name="p2", panel_type="xui", base_url="https://p2", priority=2, is_active=True)
            db.add_all([p1, p2])
            db.add(Plan(name="pl", price=1000, days=30, traffic_gb=10))
            db.commit()
            self.plan_id = db.query(Plan).first().id
            self.p1_id, self.p2_id = p1.id, p2.id
        finally:
            db.close()

    def tearDown(self):
        self._lic.__exit__(None, None, None)
        self._db.__exit__(None, None, None)

    async def test_ambiguous_error_stops_failover(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        a1 = SimpleNamespace(create_user=AsyncMock(return_value=PanelResult(False, "timeout", error_kind="ambiguous")), close=AsyncMock())
        a2 = SimpleNamespace(create_user=AsyncMock(), close=AsyncMock())
        attempts = []
        with patch("app.panels.manager.get_adapter", side_effect=[a1, a2]):
            panel, res = await PanelManager.create_user_on_best_panel(self.plan_id, "u1", 10, 30, on_attempt=attempts.append)
        self.assertFalse(res.success)
        self.assertEqual(panel.id, self.p1_id)
        self.assertEqual(attempts, [self.p1_id])
        a2.create_user.assert_not_called()

    async def test_auth_error_fails_over_in_vip_but_free_uses_one_panel(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from app.panels.base import PanelUser
        a1 = SimpleNamespace(create_user=AsyncMock(return_value=PanelResult(False, "bad creds", error_kind="auth")), close=AsyncMock())
        a2 = SimpleNamespace(create_user=AsyncMock(return_value=PanelResult(True, user=PanelUser("u1"))), close=AsyncMock())
        with patch("app.panels.manager.get_adapter", side_effect=[a1, a2]):
            panel, res = await PanelManager.create_user_on_best_panel(self.plan_id, "u1", 10, 30)
        self.assertTrue(res.success)
        self.assertEqual(panel.id, self.p2_id)

        self.assertEqual([p.id for p in PanelManager.get_panels_for_plan(self.plan_id)], [self.p1_id, self.p2_id])
        self._lic.__exit__(None, None, None)
        self._lic = license_env(vip=False)
        self._lic.__enter__()
        self.assertEqual([p.id for p in PanelManager.get_panels_for_plan(self.plan_id)], [self.p1_id])


if __name__ == "__main__":
    unittest.main()
