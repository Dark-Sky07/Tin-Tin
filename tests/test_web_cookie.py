"""Regression tests for the login cookie under the conditions a preview pane creates.

The panel is often shown in a *cross-site iframe* (a dashboard embedding it, a
preview pane, a portal). Browsers refuse `SameSite=Lax` cookies in that context,
so a successful login would bounce straight back to the login screen. These tests
pin the behaviour that makes the difference.
"""
import asyncio
import unittest
from http.cookies import SimpleCookie
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.config import settings
from app.database import set_setting
from app.web import admin as web_admin
from app.web import auth
from tests.helpers import license_env, temp_db


class LoginCookieContextTests(unittest.TestCase):
    USERNAME = "admin"
    PASSWORD = "Demo1234567"

    def setUp(self):
        self.ctx = temp_db()
        self.ctx.__enter__()
        self.lic = license_env(vip=True)
        self.lic.__enter__()
        set_setting("web_panel_enabled", "1")
        set_setting("web_username", self.USERNAME)
        set_setting("web_password_hash", auth.hash_password(self.PASSWORD))
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.run_until_complete(self._stop())
        self.loop.close()
        self.lic.__exit__(None, None, None)
        self.ctx.__exit__(None, None, None)

    async def _start(self):
        app = web.Application()
        web_admin.register(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def _stop(self):
        client = getattr(self, "client", None)
        if client is not None:
            await client.close()

    def _cookie(self, response):
        """Read the session cookie from the response headers (empty on deletion)."""
        raw = response.headers.get("Set-Cookie", "")
        self.assertIn(auth.COOKIE_NAME, raw, f"no session cookie in Set-Cookie: {raw!r}")
        jar = SimpleCookie()
        jar.load(raw)
        return jar[auth.COOKIE_NAME]

    def test_standalone_login_keeps_strict_lax_cookie(self):
        async def scenario():
            await self._start()
            resp = await self.client.post(
                "/admin/login",
                data={"username": self.USERNAME, "password": self.PASSWORD},
                allow_redirects=False,
            )
            self.assertEqual(resp.status, 302)
            cookie = self._cookie(resp)
            self.assertEqual(cookie["samesite"], "Lax", "a directly-served panel must stay strict")
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["path"], "/admin")
        self.loop.run_until_complete(scenario())

    def test_embedded_login_sends_a_cookie_cross_site_frames_accept(self):
        async def scenario():
            with patch.object(settings, "WEB_PANEL_EMBEDDABLE", True):
                await self._start()
                resp = await self.client.post(
                    "/admin/login",
                    data={"username": self.USERNAME, "password": self.PASSWORD},
                    allow_redirects=False,
                )
                self.assertEqual(resp.status, 302)
                cookie = self._cookie(resp)
                # SameSite=None is only honoured together with Secure.
                self.assertEqual(cookie["samesite"], "None")
                self.assertTrue(cookie["secure"], "SameSite=None without Secure is dropped by browsers")
                self.assertTrue(cookie["httponly"])
        self.loop.run_until_complete(scenario())

    def test_embedded_logout_clears_the_same_cookie_it_set(self):
        """Deleting with different attributes leaves a stale session behind."""
        async def scenario():
            with patch.object(settings, "WEB_PANEL_EMBEDDABLE", True):
                await self._start()
                login = await self.client.post(
                    "/admin/login",
                    data={"username": self.USERNAME, "password": self.PASSWORD},
                    allow_redirects=False,
                )
                issued = self._cookie(login)
                # The test client will not replay a Secure cookie over plain http, so
                # send the session explicitly — that is what a browser would do here.
                # A CSRF token belongs to its own session, so issue the pair together:
                # the test client will not replay a Secure cookie over plain http.
                token, session = auth.issue_session(self.USERNAME, auth.load_credentials()[1])
                out = await self.client.post(
                    "/admin/logout", data={"csrf": session.csrf},
                    headers={"Cookie": f"{auth.COOKIE_NAME}={token}"},
                    allow_redirects=False,
                )
                cleared = self._cookie(out)
                self.assertEqual(cleared["path"], issued["path"])
                self.assertEqual(cleared["samesite"], issued["samesite"])
                self.assertEqual(cleared["secure"], issued["secure"])
                self.assertEqual(cleared.value, "")
        self.loop.run_until_complete(scenario())

    def test_secure_flag_follows_forwarded_https(self):
        """Behind a TLS-terminating proxy the panel must still mark the cookie Secure."""
        async def scenario():
            await self._start()
            resp = await self.client.post(
                "/admin/login",
                data={"username": self.USERNAME, "password": self.PASSWORD},
                headers={"X-Forwarded-Proto": "https"},
                allow_redirects=False,
            )
            self.assertTrue(self._cookie(resp)["secure"])
        self.loop.run_until_complete(scenario())


if __name__ == "__main__":
    unittest.main()
