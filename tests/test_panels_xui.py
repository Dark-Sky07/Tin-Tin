import json
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.database import Order, Panel, Plan, SessionLocal, UserConfig, get_or_create_user
from app.panels.base import PanelResult, PanelUser
from app.panels.xui import XuiAdapter
from app.services.orders import provision_order, reconcile_orders
from app.services.sales import confirm_payment, create_pending_payment
from tests.helpers import license_env, temp_db


def _modern_inbounds():
    return [
        {
            "id": 1, "remark": "Reality-In", "enable": True, "protocol": "vless", "port": 443,
            "settings": json.dumps({"clients": []}),
            "streamSettings": json.dumps({
                "network": "tcp", "security": "reality",
                "realitySettings": {"serverNames": ["www.microsoft.com"], "shortIds": ["ab12"], "settings": {"publicKey": "PUBKEY", "fingerprint": "chrome"}},
            }),
        },
        {
            "id": 2, "remark": "Vision-In", "enable": True, "protocol": "vless", "port": 8443,
            "settings": json.dumps({"clients": []}),
            "streamSettings": json.dumps({"network": "tcp", "security": "xtls"}),
        },
        {
            "id": 3, "remark": "Disabled-In", "enable": False, "protocol": "vless", "port": 80,
            "settings": json.dumps({"clients": []}), "streamSettings": "{}",
        },
    ]


class XuiModernTests(unittest.IsolatedAsyncioTestCase):
    async def test_cookie_login_csrf_and_create_payload_shape(self):
        state = {"csrf": "csrf-1", "clients": {}, "posts": []}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            assert path.startswith("/secret/"), f"webBasePath lost: {path}"
            rel = path[len("/secret"):]
            if rel == "/login":
                assert b"username=admin" in request.content
                return httpx.Response(200, json={"success": True, "msg": "", "obj": None}, headers={"set-cookie": "3x-ui=sess1; Path=/"})
            if rel == "/csrf-token":
                return httpx.Response(200, json={"success": True, "msg": "", "obj": state["csrf"]})
            if request.method in ("POST", "PUT", "DELETE"):
                if request.headers.get("X-CSRF-Token") != state["csrf"]:
                    return httpx.Response(403, json={"success": False, "msg": "CSRF mismatch"})
                state["posts"].append((rel, request.headers.get("X-CSRF-Token")))
            if rel == "/panel/api/inbounds/list":
                return httpx.Response(200, json={"success": True, "msg": "", "obj": _modern_inbounds()})
            if rel == "/panel/api/clients/add":
                body = json.loads(request.content)
                assert "client" in body and "inboundIds" in body, "must use {client, inboundIds} schema"
                cl = body["client"]
                cl["up"] = 0
                cl["down"] = 0
                state["clients"][cl["email"]] = {**cl, "inboundIds": body["inboundIds"], "traffic": {"up": 0, "down": 0, "total": cl["totalGB"]}}
                return httpx.Response(200, json={"success": True, "msg": "Added", "obj": None})
            if rel.startswith("/panel/api/clients/links/"):
                em = rel.rsplit("/", 1)[1]
                return httpx.Response(200, json={"success": True, "obj": [f"vless://uuid@vpn.example:443?type=tcp&security=reality#{em}"]})
            if rel == "/panel/api/setting/all":
                return httpx.Response(200, json={"success": True, "obj": {"subURI": "https://sub.example.com/mysub/", "subPath": "/mysub/", "subPort": 2096}})
            if rel.startswith("/panel/api/clients/get/"):
                em = rel.rsplit("/", 1)[1]
                if em not in state["clients"]:
                    return httpx.Response(200, json={"success": False, "msg": "record not found", "obj": None})
                return httpx.Response(200, json={"success": True, "obj": state["clients"][em]})
            return httpx.Response(404, json={"success": False, "msg": "not found"})

        ad = XuiAdapter("https://panel.example:2053/secret/", "admin", "pw", transport=httpx.MockTransport(handler))
        try:
            res = await ad.create_user("buyer_1", traffic_gb=50, days=30, protocol="vless")
            self.assertTrue(res.success, res.message)
            u = res.user
            self.assertEqual(u.data_limit, 50 * 1024**3)
            self.assertEqual(u.raw["inboundIds"], [1, 2])
            self.assertEqual(u.raw["client"]["flow"], "xtls-rprx-vision", "Vision inbound present -> flow set")
            self.assertTrue(u.subscription_url.startswith("https://sub.example.com/mysub/"))
            self.assertEqual(len(u.links), 1)
            # Every POST carried the CSRF header
            self.assertTrue(all(h == "csrf-1" for _, h in state["posts"]))
        finally:
            await ad.close()

    async def test_bearer_token_skips_login_and_parses_depleted_status(self):
        now_ms = int(time.time() * 1000)

        def handler(request: httpx.Request) -> httpx.Response:
            rel = request.url.path.removeprefix("/abc")
            assert request.headers.get("Authorization") == "Bearer api-tok"
            if rel in ("/login", "/csrf-token"):
                raise AssertionError("Bearer auth must not call login/csrf")
            if rel == "/panel/api/inbounds/list":
                return httpx.Response(200, json={"success": True, "obj": _modern_inbounds()[:1]})
            if rel == "/panel/api/clients/get/limited_u":
                return httpx.Response(200, json={"success": True, "obj": {
                    "email": "limited_u", "enable": False, "totalGB": 1000, "expiryTime": now_ms + 86400_000,
                    "subId": "sub123", "inboundIds": [1], "traffic": {"up": 600, "down": 400, "total": 1000},
                }})
            if rel == "/panel/api/clients/get/expired_u":
                return httpx.Response(200, json={"success": True, "obj": {
                    "email": "expired_u", "enable": False, "totalGB": 1000, "expiryTime": now_ms - 1000,
                    "subId": "sub123", "inboundIds": [1], "traffic": {"up": 10, "down": 10, "total": 1000},
                }})
            if rel.startswith("/panel/api/clients/links/"):
                return httpx.Response(200, json={"success": True, "obj": []})
            if rel == "/panel/api/setting/all":
                return httpx.Response(200, json={"success": True, "obj": {"subURI": "", "subPath": "/s/", "subPort": 2096, "subCertFile": "/cert.pem"}})
            return httpx.Response(404)

        ad = XuiAdapter("https://vpn.example:2053/abc", api_token="api-tok", transport=httpx.MockTransport(handler))
        try:
            r1 = await ad.get_user("limited_u")
            self.assertTrue(r1.success)
            self.assertEqual(r1.user.status, "limited")
            self.assertEqual(r1.user.used_traffic, 1000)
            self.assertEqual(r1.user.subscription_url, "https://vpn.example:2096/s/sub123")
            r2 = await ad.get_user("expired_u")
            self.assertEqual(r2.user.status, "expired")
        finally:
            await ad.close()

    async def test_no_vision_flow_on_reality_only_inbounds(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            rel = request.url.path
            if rel == "/panel/api/inbounds/list":
                return httpx.Response(200, json={"success": True, "obj": _modern_inbounds()[:1]})
            if rel.startswith("/panel/api/clients/get/"):
                return httpx.Response(200, json={"success": False, "msg": "not found"})
            if rel == "/panel/api/clients/add":
                captured.update(json.loads(request.content))
                return httpx.Response(200, json={"success": True})
            if rel == "/panel/api/setting/all":
                return httpx.Response(200, json={"success": True, "obj": {}})
            if rel.startswith("/panel/api/clients/links/"):
                return httpx.Response(200, json={"success": True, "obj": []})
            return httpx.Response(404)

        ad = XuiAdapter("https://p.example", api_token="t", transport=httpx.MockTransport(handler))
        try:
            r = await ad.create_user("u1", 10, 30, protocol="vless")
            self.assertTrue(r.success, r.message)
            self.assertNotIn("flow", captured["client"], "Reality VLESS must NOT set xtls-rprx-vision flow")
        finally:
            await ad.close()


class XuiLegacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_add_get_update_reset_delete_and_partial_compensation(self):
        state = {"inbounds": _modern_inbounds()[:1], "deleted": [], "traffic_total": 10 * 1024**3}
        state["inbounds"][0]["streamSettings"] = json.dumps({
            "network": "ws", "security": "tls",
            "tlsSettings": {"serverName": "cdn.example"},
            "wsSettings": {"path": "/ws", "headers": {"Host": "cdn.example"}},
        })

        def save_ib(ib):
            state["inbounds"] = [ib if x["id"] == ib["id"] else x for x in state["inbounds"]]

        def handler(request: httpx.Request) -> httpx.Response:
            rel = request.url.path.removeprefix("/path")
            if rel.startswith("/panel/api/clients/"):
                return httpx.Response(404, text="404 page not found")  # legacy panel has no /clients/*
            if rel == "/panel/api/inbounds/list":
                return httpx.Response(200, json={"success": True, "obj": state["inbounds"]})
            if rel == "/panel/api/inbounds/addClient":
                body = json.loads(request.content)
                ib = next(x for x in state["inbounds"] if x["id"] == body["id"])
                s = json.loads(ib["settings"])
                s["clients"].extend(json.loads(body["settings"])["clients"])
                ib["settings"] = json.dumps(s)
                return httpx.Response(200, json={"success": True})
            if rel == "/panel/api/inbounds/getClientTraffics/leg_u":
                return httpx.Response(200, json={"success": True, "obj": {
                    "email": "leg_u", "enable": True, "up": 100, "down": 250, "total": state["traffic_total"],
                    "expiryTime": 1_900_000_000_000,
                }})
            if rel.startswith("/panel/api/inbounds/updateClient/"):
                body = json.loads(request.content)
                ib = next(x for x in state["inbounds"] if x["id"] == body["id"])
                s = json.loads(ib["settings"])
                new_cl = json.loads(body["settings"])["clients"][0]
                state["traffic_total"] = int(new_cl.get("totalGB") or 0)
                s["clients"] = [new_cl if c["email"] == new_cl["email"] else c for c in s["clients"]]
                ib["settings"] = json.dumps(s)
                return httpx.Response(200, json={"success": True})
            if rel == "/panel/api/inbounds/1/resetClientTraffic/leg_u":
                return httpx.Response(200, json={"success": True})
            if "/delClient/" in rel:
                iid, uid = rel.split("/delClient/")
                iid = int(iid.rsplit("/", 1)[1])
                state["deleted"].append((iid, uid))
                ib = next(x for x in state["inbounds"] if x["id"] == iid)
                s = json.loads(ib["settings"])
                s["clients"] = [c for c in s["clients"] if c["id"] != uid]
                ib["settings"] = json.dumps(s)
                return httpx.Response(200, json={"success": True})
            if rel == "/panel/api/setting/all":
                return httpx.Response(200, json={"success": True, "obj": {"subURI": "https://sub.example/x/"}})
            return httpx.Response(404)

        ad = XuiAdapter("https://legacy.example:54321/path", api_token="t", transport=httpx.MockTransport(handler))
        try:
            r = await ad.create_user("leg_u", traffic_gb=10, days=30, protocol="vless", inbound_ids=[1])
            self.assertTrue(r.success, r.message)
            self.assertFalse(ad._modern_api)
            self.assertEqual(len(r.user.links), 1)
            self.assertIn("vless://", r.user.links[0])
            self.assertIn("security=tls", r.user.links[0])
            self.assertEqual(r.user.subscription_url, "https://sub.example/x/" + r.user.sub_id)

            g = await ad.get_user("leg_u")
            self.assertTrue(g.success, g.message)
            self.assertEqual(g.user.used_traffic, 350)
            self.assertEqual(g.user.expire_at, 1_900_000_000)

            up = await ad.update_user("leg_u", traffic_gb=25, extend_days=10)
            self.assertTrue(up.success, up.message)
            self.assertEqual(up.user.data_limit, 25 * 1024**3)

            rs = await ad.reset_traffic("leg_u")
            self.assertTrue(rs.success, rs.message)
            dl = await ad.delete_user("leg_u")
            self.assertTrue(dl.success, dl.message)
            self.assertEqual(len(state["deleted"]), 1)
        finally:
            await ad.close()


    async def test_legacy_partial_add_failure_compensates_added_inbound(self):
        calls = []
        added_on_1 = []

        def handler(request: httpx.Request) -> httpx.Response:
            rel = request.url.path
            if rel.startswith("/panel/api/clients/"):
                return httpx.Response(404)
            if rel == "/panel/api/inbounds/list":
                ibs = _modern_inbounds()[:2]
                for ib in ibs:
                    clients = added_on_1 if (ib["id"] == 1 and "compensated" not in calls) else []
                    ib["settings"] = json.dumps({"clients": clients})
                return httpx.Response(200, json={"success": True, "obj": ibs})
            if rel == "/panel/api/inbounds/addClient":
                body = json.loads(request.content)
                calls.append(f"add:{body['id']}")
                if body["id"] == 2:
                    return httpx.Response(200, json={"success": False, "msg": "Duplicate email"})
                added_on_1.extend(json.loads(body["settings"])["clients"])
                return httpx.Response(200, json={"success": True})
            if "/delClient/" in rel:
                calls.append("compensated")
                added_on_1.clear()
                return httpx.Response(200, json={"success": True})
            return httpx.Response(404)

        ad = XuiAdapter("https://l.example", api_token="t", transport=httpx.MockTransport(handler))
        try:
            r = await ad.create_user("half_u", 10, 30, inbound_ids=[1, 2])
            self.assertFalse(r.success)
            self.assertIn("compensated", calls, "partially added client on inbound 1 must be rolled back")
        finally:
            await ad.close()


class TimeoutRecoveryE2ETests(unittest.IsolatedAsyncioTestCase):
    async def test_create_timeout_recovers_from_same_panel_without_duplicate(self):
        with temp_db(), license_env(vip=True):
            get_or_create_user(9001, "u", "U")
            db = SessionLocal()
            try:
                p1 = Panel(name="p1", panel_type="marzban", base_url="https://p1", priority=1, is_active=True)
                p2 = Panel(name="p2", panel_type="marzban", base_url="https://p2", priority=2, is_active=True)
                db.add_all([p1, p2, Plan(name="pl", price=50_000, days=30, traffic_gb=10)])
                db.commit()
                plan_id = db.query(Plan).first().id
                p1_id = p1.id
            finally:
                db.close()
            pid = create_pending_payment(9001, "zarinpal", 50_000, {"plan_id": plan_id})
            settle = confirm_payment(pid, ref_number="ref-t")
            oid = settle.order_id

            # Attempt 1: panel times out AFTER actually creating the user server-side.
            pu = PanelUser(username="pending", status="active", data_limit=10 * 1024**3, expire_at=1_900_000_000, subscription_url="https://s/1")
            a1 = type("A", (), {"create_user": AsyncMock(return_value=PanelResult(False, "ReadTimeout", error_kind="ambiguous")), "close": AsyncMock()})()
            with patch("app.panels.manager.get_adapter", return_value=a1):
                r1 = await provision_order(oid)
            self.assertFalse(r1.ok)
            db = SessionLocal()
            try:
                o = db.get(Order, oid)
                self.assertEqual(o.status, "provisioning")
                self.assertEqual(o.panel_id, p1_id)
                username = o.panel_username
                # Age the order so reconciler picks it up
                from datetime import datetime, timedelta
                o.updated_at = datetime.utcnow() - timedelta(minutes=5)
                db.commit()
            finally:
                db.close()

            pu.username = username
            create_again = AsyncMock()
            a_recover = type("A", (), {
                "get_user": AsyncMock(return_value=PanelResult(True, user=pu)),
                "create_user": create_again,
                "close": AsyncMock(),
            })()
            bot = AsyncMock()
            with patch("app.panels.manager.get_adapter", return_value=a_recover), patch("app.utils.qr.make_qr", return_value=None):
                stats = await reconcile_orders(bot=bot)
            create_again.assert_not_called()
            self.assertEqual(stats["recovered"], 1)
            self.assertEqual(stats["delivered"], 1)
            db = SessionLocal()
            try:
                self.assertEqual(db.query(UserConfig).count(), 1)
                self.assertEqual(db.get(Order, oid).status, "active")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
