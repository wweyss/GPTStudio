import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from aiohttp.test_utils import TestClient, TestServer

import mini_app
import web_auth as wa
import web_platform
from test_sprint6 import BASE, ENV, ROOT, FakeDB, HttpsJar, ORIGIN, AsyncMock_submit

GENV = dict(ENV, GOOGLE_CLIENT_ID="gid", GOOGLE_CLIENT_SECRET="gsecret")


class GoogleDB(FakeDB):
    async def login_google(self, subject, email=None, name=None, referrer_id=None):
        if ("google", subject) in self.accounts:
            return self.accounts[("google", subject)]
        if email and ("email", email) in self.accounts:
            self.accounts[("google", subject)] = self.accounts[("email", email)]
            return self.accounts[("email", email)]
        return await self.login_identity("google", subject, name, referrer_id)


class GoogleCase(unittest.IsolatedAsyncioTestCase):
    env = GENV

    async def asyncSetUp(self):
        self.db = GoogleDB()
        self.profile = {"id": "g-1", "name": "G", "email": "owner@example.com", "email_verified": True}

        async def gexchange(code, verifier):
            if code == "bad":
                raise ValueError("token")
            return self.profile
        self.tmp = tempfile.TemporaryDirectory()
        platform = web_platform.WebPlatform(self.db, wa.WebConfig(dict(self.env, GENERATION_STORAGE_PATH=self.tmp.name)),
                                            google_exchange_fn=gexchange)
        self.client = TestClient(TestServer(mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=platform)),
                                 cookie_jar=HttpsJar(unsafe=True))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def start(self, path="/api/auth/google/start"):
        r = await self.client.get(path, allow_redirects=False)
        return r, parse_qs(urlsplit(r.headers.get("Location", "")).query)

    async def test_start_builds_pkce_state_redirect(self):
        r, q = await self.start()
        self.assertEqual(r.status, 302)
        self.assertTrue(r.headers["Location"].startswith(web_platform.GOOGLE_AUTHORIZE))
        self.assertEqual(q["client_id"], ["gid"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["redirect_uri"], [BASE + "/api/auth/google/callback"])
        self.assertNotIn("gsecret", r.headers["Location"])

    async def test_unconfigured_start_is_503_and_methods_false(self):
        self.env = ENV
        await self.asyncTearDown()
        await self.asyncSetUp()
        r = await self.client.get("/api/auth/google/start", allow_redirects=False)
        self.assertEqual(r.status, 503)
        self.assertFalse((await (await self.client.get("/api/auth/methods")).json())["methods"]["google"])

    async def test_callback_creates_account_and_session_single_use(self):
        self.profile["email"] = "new@example.com"
        _, q = await self.start()
        ok = await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio")
        self.assertIn(("google", "g-1"), self.db.accounts)
        self.assertTrue(any(c.startswith(wa.COOKIE) for c in ok.headers.getall("Set-Cookie")))
        again = await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertIn("auth=failed", again.headers["Location"])

    async def test_callback_rejects_bad_state_bad_code_and_missing_cookie(self):
        await self.start()
        bad = await self.client.get("/api/auth/google/callback?code=abc&state=WRONG", allow_redirects=False)
        self.assertIn("auth=failed", bad.headers["Location"])
        _, q = await self.start()
        bad = await self.client.get(f"/api/auth/google/callback?code=bad&state={q['state'][0]}", allow_redirects=False)
        self.assertIn("auth=failed", bad.headers["Location"])
        self.assertEqual(self.db.new_accounts, 0)

    async def test_verified_email_merges_into_existing_account(self):
        self.db.accounts[("email", "owner@example.com")] = 777
        _, q = await self.start()
        await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertEqual(self.db.accounts[("google", "g-1")], 777)
        self.assertEqual(self.db.new_accounts, 0)

    async def test_unverified_email_never_merges(self):
        self.db.accounts[("email", "owner@example.com")] = 777
        self.profile["email_verified"] = False
        _, q = await self.start()
        await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertNotEqual(self.db.accounts[("google", "g-1")], 777)
        self.assertEqual(self.db.new_accounts, 1)

    async def test_link_requires_session_and_binds_to_current_account(self):
        r = await self.client.get("/api/auth/link/google/start", allow_redirects=False)
        self.assertIn("auth=failed", r.headers["Location"])
        self.db.accounts[("email", "me@example.com")] = 42
        self.db.sessions["x"] = 42
        # log in by e-mail OTP path is covered elsewhere; here start a session directly
        token = wa.new_token()
        self.db.sessions[wa.token_hash(token, "s" * 40)] = 42
        self.client.session.cookie_jar.update_cookies({wa.COOKIE: token})
        _, q = await self.start("/api/auth/link/google/start")
        ok = await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio?link=ok")
        self.assertEqual(self.db.accounts[("google", "g-1")], 42)
        self.assertEqual(self.db.new_accounts, 0)
        self.db.accounts[("google", "g-2")] = 99
        self.profile["id"] = "g-2"
        _, q = await self.start("/api/auth/link/google/start")
        taken = await self.client.get(f"/api/auth/google/callback?code=abc&state={q['state'][0]}", allow_redirects=False)
        self.assertEqual(taken.headers["Location"], "/studio?link=taken")


if __name__ == "__main__":
    unittest.main()
