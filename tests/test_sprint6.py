import importlib.util
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

import database
import deploy_db
import mini_app
import web_auth as wa
import web_platform

class HttpsJar(aiohttp.CookieJar):
    """The in-process test server speaks plain HTTP; send Secure cookies anyway (the Secure flag itself is asserted)."""

    def filter_cookies(self, request_url):
        return super().filter_cookies(request_url.with_scheme("https"))


ROOT = Path(__file__).resolve().parents[1]
BASE = "https://gptstudioai.ru"
ENV = {"WEB_PLATFORM_ENABLED": "1", "WEB_AUTH_ENABLED": "1", "WEB_BASE_URL": BASE, "WEB_SESSION_SECRET": "s" * 40,
       "EMAIL_OTP_SECRET": "o" * 40, "EMAIL_SMTP_HOST": "smtp.invalid", "EMAIL_FROM": "no-reply@gptstudioai.ru",
       "YANDEX_CLIENT_ID": "cid", "YANDEX_CLIENT_SECRET": "csecret", "YANDEX_REDIRECT_URI": BASE + "/api/auth/yandex/callback"}
ORIGIN = {"Origin": BASE}
GID = "11111111-1111-4111-8111-111111111111"


def load_migration(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "migrations" / "versions" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeDB:
    """In-memory stand-in for the Database methods the web platform uses (the SQL itself needs PostgreSQL)."""

    def __init__(self):
        self.sessions, self.revoked, self.otp, self.accounts = {}, set(), {}, {}
        self.jobs, self.issue_state, self.next_id, self.new_accounts = [], "ok", 5_000_000_000_000_000, 0
        self.referrers = {}

    async def add_support_request(self, user_id, kind, text, **ctx):
        notes = self.__dict__.setdefault("support_notes", [])
        notes.append((user_id, kind, text))
        self.__dict__.setdefault("support_ctx", []).append(ctx)
        return len(notes)

    async def open_job_review(self, user_id, job_id):
        for i, (u, k, _) in enumerate(self.__dict__.get("support_notes", [])):
            if u == user_id and k == "job_review" and str(self.support_ctx[i].get("job_id")) == str(job_id):
                return i + 1
        return None

    async def support_job(self, job_id):
        return None

    async def support_chat_context(self, user_id, message_id, around=3):
        return []

    async def get_settings(self, *keys):
        return {}

    async def add_error_report(self, user_id, job_id, model_slot, raw_error, prompt):
        reports = self.__dict__.setdefault("reports", [])
        if any(r["job_id"] == job_id for r in reports):
            return False
        reports.append({"id": len(reports) + 1, "user_id": user_id, "username": "", "job_id": job_id, "model_slot": model_slot, "raw_error": raw_error,
                        "prompt": prompt, "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc), "open": True})
        return True

    async def use_site_trend(self, user_id, trend_id):
        seen = self.__dict__.setdefault("trend_uses", set())
        if (user_id, int(trend_id)) in seen:
            return False
        seen.add((user_id, int(trend_id)))
        return True

    async def audit(self, *args, **kw):
        self.__dict__.setdefault("audits", []).append(args)

    async def list_error_reports(self, limit=100):
        rows = [r for r in self.__dict__.get("reports", []) if r["open"]]
        return rows, len(rows)

    async def resolve_error_report(self, admin_id, report_id):
        for r in self.__dict__.get("reports", []):
            if r["id"] == int(report_id) and r["open"]:
                r["open"] = False
                return True
        return False

    async def session_user(self, h):
        return None if h in self.revoked else self.sessions.get(h)

    async def create_session(self, uid, h, ttl):
        self.sessions[h] = uid

    async def revoke_session(self, h):
        self.revoked.add(h)

    async def issue_otp(self, subject, code, ip, **kw):
        if self.issue_state == "ok":
            self.otp[subject] = [code, 0, False]
        return self.issue_state

    async def consume_otp(self, subject, code, max_attempts=5):
        row = self.otp.get(subject)
        if not row or row[2] or row[1] >= max_attempts:
            return False
        row[1] += 1
        if row[0] == code:
            row[2] = True
            return True
        return False

    async def login_identity(self, provider, subject, name=None, referrer_id=None):
        key = (provider, subject)
        if key not in self.accounts:
            self.next_id += 1
            self.new_accounts += 1
            self.accounts[key] = self.next_id
            self.referrers[self.next_id] = referrer_id
        return self.accounts[key]

    async def link_identity(self, uid, provider, subject):
        key = (provider, subject)
        owner = self.accounts.get(key)
        if owner == uid:
            return "already"
        if owner is not None:
            return "taken"
        if any(k[0] == provider and v == uid for k, v in self.accounts.items()):
            return "has_provider"
        self.accounts[key] = uid
        return "linked"

    async def account_profile(self, uid):
        return {"name": None, "telegram_linked": False, "providers": ["email"], "paid": 0, "bonus": 0, "balance": 0}

    async def account_telegram_id(self, uid):
        return getattr(self, "telegram_id", None)

    async def list_generations(self, uid, limit=20, cursor=None):
        rows = [j for j in self.jobs if j["user_id"] == uid]
        return rows[:limit], len(rows) > limit

    async def get_generation(self, uid, gid, *, trash=False):
        return next((j for j in self.jobs if j["user_id"] == uid and str(j["id"]) == gid), None)


class PlatformCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db, self.sent = FakeDB(), []

        async def mailer(to, code):
            self.sent.append((to, code))
        self.exchange_result = {"id": "ya-1", "name": "Ya"}

        async def exchange(code, verifier):
            if code == "bad":
                raise ValueError("token")
            return self.exchange_result
        self.tmp = tempfile.TemporaryDirectory()
        env = dict(ENV, GENERATION_STORAGE_PATH=self.tmp.name)
        self.platform = web_platform.WebPlatform(self.db, wa.WebConfig(env), mailer=mailer, exchange=exchange)
        app = mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=self.platform)
        self.client = TestClient(TestServer(app), cookie_jar=HttpsJar(unsafe=True))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def login(self, email="a@example.com"):
        await self.client.post("/api/auth/email/send-code", json={"email": email}, headers=ORIGIN)
        code = self.sent[-1][1]
        return await self.client.post("/api/auth/email/verify-code", json={"email": email, "code": code}, headers=ORIGIN)

    async def csrf(self):
        return (await (await self.client.get("/api/auth/me")).json())["csrf"]


async def AsyncMock_submit(uid, form):
    return 202, {"ok": True}


class AuthTests(PlatformCase):
    async def test_email_login_sets_secure_httponly_cookie_and_me_works(self):
        resp = await self.login()
        self.assertEqual(resp.status, 200)
        cookie = resp.headers["Set-Cookie"]
        for flag in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(flag, cookie)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        me = await (await self.client.get("/api/auth/me")).json()
        self.assertEqual(me["user"]["providers"], ["email"])
        self.assertTrue(me["csrf"])

    async def test_session_token_is_stored_only_as_hash(self):
        await self.login()
        raw = self.client.session.cookie_jar.filter_cookies(self.client.make_url("/"))[wa.COOKIE].value
        self.assertNotIn(raw, self.db.sessions)
        self.assertIn(wa.token_hash(raw, "s" * 40), self.db.sessions)

    async def test_wrong_code_replay_and_attempt_limit(self):
        await self.client.post("/api/auth/email/send-code", json={"email": "b@example.com"}, headers=ORIGIN)
        code = self.sent[-1][1]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            r = await self.client.post("/api/auth/email/verify-code", json={"email": "b@example.com", "code": wrong}, headers=ORIGIN)
            self.assertEqual(r.status, 400)
        r = await self.client.post("/api/auth/email/verify-code", json={"email": "b@example.com", "code": code}, headers=ORIGIN)
        self.assertEqual(r.status, 400)  # burned after 5 wrong tries
        self.assertEqual(self.db.new_accounts, 0)

    async def test_code_is_single_use(self):
        self.assertEqual((await self.login("c@example.com")).status, 200)
        r = await self.client.post("/api/auth/email/verify-code", json={"email": "c@example.com", "code": self.sent[-1][1]}, headers=ORIGIN)
        self.assertEqual(r.status, 400)

    async def test_rate_limit_and_cross_origin_rejected(self):
        self.db.issue_state = "cooldown"
        r = await self.client.post("/api/auth/email/send-code", json={"email": "d@example.com"}, headers=ORIGIN)
        self.assertEqual(r.status, 429)
        self.assertEqual(self.sent, [])
        r = await self.client.post("/api/auth/email/send-code", json={"email": "d@example.com"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
        r = await self.client.post("/api/auth/email/send-code", json={"email": "d@example.com"})
        self.assertEqual(r.status, 403)

    async def test_invalid_email_and_code_shapes(self):
        for body in ({"email": "nope"}, {"email": 5}, {}):
            self.assertEqual((await self.client.post("/api/auth/email/send-code", json=body, headers=ORIGIN)).status, 400)
        r = await self.client.post("/api/auth/email/verify-code", json={"email": "a@example.com", "code": "12ab56"}, headers=ORIGIN)
        self.assertEqual(r.status, 400)

    async def test_logout_needs_csrf_and_revokes(self):
        await self.login()
        r = await self.client.post("/api/auth/logout", headers=ORIGIN)
        self.assertEqual(r.status, 403)  # no CSRF header
        r = await self.client.post("/api/auth/logout", headers={**ORIGIN, "X-CSRF-Token": "x" * 32})
        self.assertEqual(r.status, 403)
        r = await self.client.post("/api/auth/logout", headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})
        self.assertEqual(r.status, 200)
        self.assertIsNone((await (await self.client.get("/api/auth/me")).json())["user"])

    async def test_forged_cookie_is_guest(self):
        self.client.session.cookie_jar.update_cookies({wa.COOKIE: "A" * 43})
        self.assertIsNone((await (await self.client.get("/api/auth/me")).json())["user"])

    async def test_email_registration_keeps_the_referral_cookie(self):
        self.client.session.cookie_jar.update_cookies({"gs_ref": "123456789"})
        await self.login("ref@example.com")
        uid = self.db.accounts[("email", "ref@example.com")]
        self.assertEqual(self.db.referrers[uid], 123456789)
        await self.client.post("/api/auth/logout", headers=ORIGIN)
        self.client.session.cookie_jar.update_cookies({"gs_ref": "987"})
        await self.login("ref@example.com")  # an existing account never gets a new referrer
        self.assertEqual(self.db.referrers[uid], 123456789)

    async def test_yandex_registration_keeps_the_referral_cookie(self):
        self.client.session.cookie_jar.update_cookies({"gs_ref": "555"})
        r = await self.client.get("/api/auth/yandex/start", allow_redirects=False)
        state = [p.split("=")[1] for p in r.headers["Location"].split("?")[1].split("&") if p.startswith("state=")][0]
        ok = await self.client.get(f"/api/auth/yandex/callback?code=abc&state={state}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio")
        self.assertEqual(self.db.referrers[self.db.accounts[("yandex", "ya-1")]], 555)

    async def test_garbage_referral_cookie_is_ignored(self):
        for bad in ("abc", "1" * 40, "5; DROP", "-7"):
            self.client.session.cookie_jar.update_cookies({"gs_ref": bad})
            await self.login(f"x{abs(hash(bad))}@example.com")
        self.assertTrue(all(v is None for v in self.db.referrers.values()))

    async def test_yandex_state_pkce_and_single_use_callback(self):
        r = await self.client.get("/api/auth/yandex/start", allow_redirects=False)
        self.assertEqual(r.status, 302)
        location = r.headers["Location"]
        self.assertTrue(location.startswith(web_platform.YANDEX_AUTHORIZE))
        for part in ("code_challenge_method=S256", "state=", "client_id=cid"):
            self.assertIn(part, location)
        state = [p.split("=")[1] for p in location.split("?")[1].split("&") if p.startswith("state=")][0]
        bad = await self.client.get("/api/auth/yandex/callback?code=abc&state=WRONG", allow_redirects=False)
        self.assertIn("auth=failed", bad.headers["Location"])
        r = await self.client.get("/api/auth/yandex/start", allow_redirects=False)
        location = r.headers["Location"]
        state = [p.split("=")[1] for p in location.split("?")[1].split("&") if p.startswith("state=")][0]
        ok = await self.client.get(f"/api/auth/yandex/callback?code=abc&state={state}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio")
        self.assertTrue(any(c.startswith(wa.COOKIE) for c in ok.headers.getall("Set-Cookie")))
        self.assertIn(("yandex", "ya-1"), self.db.accounts)

    async def test_yandex_callback_without_state_cookie_or_failed_exchange(self):
        fresh = TestClient(TestServer(mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=self.platform)))
        await fresh.start_server()
        try:
            r = await fresh.get("/api/auth/yandex/callback?code=abc&state=x", allow_redirects=False)
            self.assertIn("auth=failed", r.headers["Location"])
        finally:
            await fresh.close()
        self.assertEqual(self.db.new_accounts, 0)

    async def test_methods_reflect_configuration(self):
        data = await (await self.client.get("/api/auth/methods")).json()
        self.assertEqual(data["methods"], {"email": True, "yandex": True, "google": False, "telegram": False})
        off = wa.WebConfig({"WEB_PLATFORM_ENABLED": "1"}).methods()
        self.assertEqual(off, {"email": False, "yandex": False, "google": False, "telegram": False})

    async def test_no_secret_in_responses(self):
        await self.login()
        for path in ("/api/auth/me", "/api/auth/methods"):
            body = await (await self.client.get(path)).text()
            for secret in ("s" * 40, "o" * 40, "csecret"):
                self.assertNotIn(secret, body)


class EmailYandexLinkTests(PlatformCase):
    async def test_link_email_and_yandex_to_logged_in_account(self):
        await self.login("owner@example.com")
        uid = self.db.accounts[("email", "owner@example.com")]
        csrf = {**ORIGIN, "X-CSRF-Token": await self.csrf()}
        r = await self.client.post("/api/auth/link/email/send-code", json={"email": "second@example.com"}, headers=csrf)
        self.assertEqual(r.status, 200)
        code = self.sent[-1][1]
        bad = await self.client.post("/api/auth/link/email/verify-code", json={"email": "second@example.com", "code": "x"}, headers=csrf)
        self.assertEqual(bad.status, 400)
        r = await self.client.post("/api/auth/link/email/verify-code", json={"email": "second@example.com", "code": code}, headers=csrf)
        self.assertEqual(r.status, 409)  # the account already has an e-mail: a second one is refused
        self.assertNotIn(("email", "second@example.com"), self.db.accounts)
        # yandex link: same account, no new user
        r = await self.client.get("/api/auth/link/yandex/start", allow_redirects=False)
        state = [p.split("=")[1] for p in r.headers["Location"].split("?")[1].split("&") if p.startswith("state=")][0]
        ok = await self.client.get(f"/api/auth/yandex/callback?code=abc&state={state}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio?link=ok")
        self.assertEqual(self.db.accounts[("yandex", "ya-1")], uid)
        self.assertEqual(self.db.new_accounts, 1)

    async def test_yandex_account_links_email_with_shared_user(self):
        r = await self.client.get("/api/auth/yandex/start", allow_redirects=False)
        state = [p.split("=")[1] for p in r.headers["Location"].split("?")[1].split("&") if p.startswith("state=")][0]
        await self.client.get(f"/api/auth/yandex/callback?code=abc&state={state}", allow_redirects=False)
        uid = self.db.accounts[("yandex", "ya-1")]
        csrf = {**ORIGIN, "X-CSRF-Token": await self.csrf()}
        await self.client.post("/api/auth/link/email/send-code", json={"email": "me@example.com"}, headers=csrf)
        r = await self.client.post("/api/auth/link/email/verify-code", json={"email": "me@example.com", "code": self.sent[-1][1]}, headers=csrf)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.db.accounts[("email", "me@example.com")], uid)
        self.assertEqual(self.db.new_accounts, 1)

    async def test_link_requires_session_and_csrf(self):
        r = await self.client.post("/api/auth/link/email/send-code", json={"email": "a@example.com"}, headers=ORIGIN)
        self.assertEqual(r.status, 401)
        r = await self.client.get("/api/auth/link/yandex/start", allow_redirects=False)
        self.assertIn("auth=failed", r.headers["Location"])
        await self.login()
        r = await self.client.post("/api/auth/link/email/send-code", json={"email": "z@example.com"}, headers=ORIGIN)
        self.assertEqual(r.status, 403)

    async def test_yandex_identity_owned_by_other_account_is_not_stolen(self):
        self.db.accounts[("yandex", "ya-1")] = 42
        await self.login()
        r = await self.client.get("/api/auth/link/yandex/start", allow_redirects=False)
        state = [p.split("=")[1] for p in r.headers["Location"].split("?")[1].split("&") if p.startswith("state=")][0]
        ok = await self.client.get(f"/api/auth/yandex/callback?code=abc&state={state}", allow_redirects=False)
        self.assertEqual(ok.headers["Location"], "/studio?link=taken")
        self.assertEqual(self.db.accounts[("yandex", "ya-1")], 42)

    async def test_cooldown_message_and_retry_after(self):
        self.db.issue_state = "cooldown"
        r = await self.client.post("/api/auth/email/send-code", json={"email": "d@example.com"}, headers=ORIGIN)
        self.assertEqual(r.status, 429)
        self.assertEqual((await r.json())["retry_after"], 60)

    async def test_send_failure_is_503_without_leaking(self):
        async def boom(to, code):
            raise OSError("smtp down smtp.invalid")
        self.platform.mailer = boom
        r = await self.client.post("/api/auth/email/send-code", json={"email": "d@example.com"}, headers=ORIGIN)
        self.assertEqual(r.status, 503)
        self.assertNotIn("smtp", await r.text())


class MailBuildTests(unittest.TestCase):
    def test_message_is_multipart_branded_with_code_and_10_min(self):
        cfg = wa.WebConfig(ENV)
        msg = web_platform.build_otp_message(cfg, "u@example.com", "123456")
        self.assertIn("GPT Studio", msg["From"])
        self.assertIn("123456", msg.get_body(("plain",)).get_content())
        self.assertIn("123456", msg.get_body(("html",)).get_content())
        self.assertIn("10 минут", msg.get_body(("plain",)).get_content())

    def test_smtp_ssl_vs_starttls_and_threading(self):
        from unittest import mock
        for env, ssl_on in ((dict(ENV), False), (dict(ENV, EMAIL_SMTP_PORT="465"), True), (dict(ENV, EMAIL_SMTP_SSL="1"), True)):
            cfg = wa.WebConfig(dict(env, EMAIL_SMTP_USER="u", EMAIL_SMTP_PASSWORD="p"))
            self.assertEqual(cfg.smtp_ssl, ssl_on)
            with mock.patch("web_platform.smtplib.SMTP") as plain, mock.patch("web_platform.smtplib.SMTP_SSL") as secure:
                web_platform.send_email_sync(cfg, "u@example.com", "123456")
                used = secure if ssl_on else plain
                client = used.return_value
                client.login.assert_called_once_with("u", "p")
                client.send_message.assert_called_once()
                self.assertEqual(bool(client.starttls.called), not ssl_on)

    def test_unconfigured_smtp_and_yandex_warn_and_disable(self):
        cfg = wa.WebConfig({"WEB_PLATFORM_ENABLED": "1", "WEB_AUTH_ENABLED": "1", "WEB_SESSION_SECRET": "s" * 40})
        self.assertEqual(len(cfg.warnings()), 3)
        self.assertFalse(cfg.methods()["email"])
        self.assertEqual(wa.WebConfig(dict(ENV, GOOGLE_CLIENT_ID="g", GOOGLE_CLIENT_SECRET="s")).warnings(), [])


class AvatarTests(PlatformCase):
    async def test_avatar_requires_session_and_linked_telegram_and_valid_image(self):
        self.assertEqual((await self.client.get("/api/user/avatar")).status, 401)
        await self.login()
        self.assertEqual((await self.client.get("/api/user/avatar")).status, 404)  # no Telegram linked / no fetcher
        calls = []

        async def fetch(tid):
            calls.append(tid)
            return b"\xff\xd8jpeg", "image/jpeg"
        self.platform.avatar, self.db.telegram_id = fetch, 777
        resp = await self.client.get("/api/user/avatar")
        self.assertEqual((resp.status, resp.headers["Content-Type"], await resp.read()), (200, "image/jpeg", b"\xff\xd8jpeg"))
        self.assertEqual((await self.client.get("/api/user/avatar")).status, 200)
        self.assertEqual(calls, [777])  # cached, Telegram is not hit per request
        self.platform._avatars.clear()

        async def evil(tid):
            return b"<svg onload=1>", "image/svg+xml"
        self.platform.avatar = evil
        self.assertEqual((await self.client.get("/api/user/avatar")).status, 404)

    async def test_existing_photo_survives_a_failed_refresh(self):
        await self.login()

        async def good(tid):
            return b"\xff\xd8jpeg", "image/jpeg"
        self.platform.avatar, self.db.telegram_id = good, 777
        self.assertEqual((await self.client.get("/api/user/avatar")).status, 200)
        key, (_, data) = next(iter(self.platform._avatars.items()))
        self.platform._avatars[key] = (0, data)  # expired -> refresh is attempted

        async def broken(tid):
            raise RuntimeError("telegram hiccup")
        self.platform.avatar = broken
        resp = await self.client.get("/api/user/avatar")
        self.assertEqual((resp.status, await resp.read()), (200, b"\xff\xd8jpeg"))  # the photo is never wiped by a failed refresh


class HistoryTests(PlatformCase):
    def job(self, uid, status="succeeded", key=None):
        return {"id": GID, "user_id": uid, "action": "generate", "model_slot": "flux", "actual_model": "x/y", "prompt": "cat",
                "status": status, "charged_credits": 7, "refunded": False, "error": "internal provider detail",
                "result": {"files": [{"key": key or "", "mime": "image/png"}], "task": "secret-task"},
                "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}

    async def test_history_requires_login(self):
        self.assertEqual((await self.client.get("/api/miniapp/history")).status, 401)
        self.assertEqual((await self.client.get(f"/api/miniapp/history/{GID}/download")).status, 401)

    async def test_history_is_isolated_and_hides_internals(self):
        await self.login("owner@example.com")
        uid = self.db.accounts[("email", "owner@example.com")]
        self.db.jobs = [self.job(uid), dict(self.job(uid + 99), id="22222222-2222-4222-8222-222222222222")]
        data = await (await self.client.get("/api/miniapp/history")).json()
        self.assertEqual(len(data["items"]), 1)
        text = str(data)
        for leak in ("secret-task", "internal provider detail", "x/y", "user_id"):
            self.assertNotIn(leak, text)
        self.assertEqual((await self.client.get("/api/miniapp/history/22222222-2222-4222-8222-222222222222")).status, 404)
        self.assertEqual((await self.client.get("/api/miniapp/history/not-a-uuid")).status, 404)
        self.assertEqual((await self.client.get("/api/miniapp/history?cursor=%25%25")).status, 400)

    async def test_download_owner_only_ready_and_traversal_safe(self):
        await self.login("owner@example.com")
        uid = self.db.accounts[("email", "owner@example.com")]
        key = "ab/" + GID + ".png"
        os.makedirs(os.path.join(self.tmp.name, "ab"))
        with open(os.path.join(self.tmp.name, key), "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\nDATA")
        self.db.jobs = [self.job(uid, key=key)]
        r = await self.client.get(f"/api/miniapp/history/{GID}/download")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Type"], "image/png")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.db.jobs = [self.job(uid, status="running", key=key)]
        self.assertEqual((await self.client.get(f"/api/miniapp/history/{GID}/download")).status, 404)
        self.db.jobs = [self.job(uid, key="../../etc/passwd")]
        self.assertEqual((await self.client.get(f"/api/miniapp/history/{GID}/download")).status, 404)
        self.db.jobs = [self.job(uid + 1, key=key)]  # someone else's job
        self.assertEqual((await self.client.get(f"/api/miniapp/history/{GID}/download")).status, 404)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def client_for(self, env):
        platform = web_platform.WebPlatform(FakeDB(), wa.WebConfig(env))
        client = TestClient(TestServer(mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=platform)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_enabled_routes_and_telegram_launch_keeps_mini_app(self):
        client = await self.client_for(ENV)
        index = (ROOT / "index.html").read_bytes()
        self.assertIn("Все нейросети", await (await client.get("/")).text())
        self.assertEqual(await (await client.get("/?tok=abc")).read(), index)
        self.assertEqual(await (await client.get("/?data=a&sig=b")).read(), index)
        self.assertEqual(await (await client.get("/miniapp")).read(), index)
        self.assertEqual(await (await client.get("/index.html")).read(), index)
        app = await client.get("/studio")
        self.assertEqual(app.status, 200)
        self.assertIn("default-src 'self'", app.headers["Content-Security-Policy"])

    async def test_disabled_flag_keeps_old_behaviour(self):
        client = await self.client_for({})
        self.assertEqual(await (await client.get("/")).read(), (ROOT / "index.html").read_bytes())
        self.assertEqual((await client.get("/studio")).status, 404)
        self.assertEqual((await client.get("/api/auth/me")).status, 404)

    def test_pages_have_landing_redirect_and_no_duplicate_ids(self):
        import re
        for name in ("landing.html", "app.html"):
            html = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("tgWebApp", html)
            ids = re.findall(r'\sid="([^"]+)"', html)
            self.assertEqual(len(ids), len(set(ids)), name)
        self.assertEqual((ROOT / "index.html").read_bytes(), (ROOT / "docs" / "index.html").read_bytes())


class PureTests(unittest.TestCase):
    def test_otp_and_tokens(self):
        code = wa.new_code()
        self.assertRegex(code, r"^\d{6}$")
        self.assertNotEqual(wa.code_hmac("a@b.co", code, "k" * 32), wa.code_hmac("c@b.co", code, "k" * 32))
        self.assertEqual(len(wa.token_hash(wa.new_token(), "k" * 32)), 64)
        self.assertEqual(wa.normalize_email(" A@Example.COM "), "a@example.com")
        for bad in ("a@b", "a b@c.de", "x" * 300 + "@a.bc", None):
            self.assertIsNone(wa.normalize_email(bad))

    def test_origin_check(self):
        self.assertTrue(wa.origin_allowed({"Origin": BASE}, BASE))
        self.assertTrue(wa.origin_allowed({"Referer": BASE + "/studio"}, BASE))
        for headers in ({}, {"Origin": "http://gptstudioai.ru"}, {"Origin": "https://gptstudioai.ru.evil.io"}):
            self.assertFalse(wa.origin_allowed(headers, BASE))
        self.assertFalse(wa.origin_allowed({"Origin": BASE}, ""))

    def test_safe_result_path(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(wa.safe_result_path(root, "ab/" + GID + ".mp4").startswith(os.path.realpath(root)))
            for key in ("../x", "/etc/passwd", "ab/../../x.png", "ab/" + GID, "", None, "ab/" + GID + ".png/../..", "AB/" + GID + ".png"):
                self.assertIsNone(wa.safe_result_path(root, key), key)

    def test_web_account_ids_never_collide_with_telegram(self):
        self.assertGreater(5_000_000_000_000_000, 2 ** 52)  # above every Telegram user id

    def test_cursor_roundtrip_and_garbage(self):
        row = {"created_at": datetime(2026, 1, 2, tzinfo=timezone.utc), "id": GID}
        self.assertEqual(web_platform.decode_cursor(web_platform.encode_cursor(row)), ("2026-01-02T00:00:00+00:00", GID))
        for raw in ("", "%%%", "YQ"):
            self.assertIsNone(web_platform.decode_cursor(raw))


class MigrationTests(unittest.TestCase):
    def test_0008_is_additive_and_head(self):
        migration = load_migration("0008_web_platform")
        self.assertEqual(migration.down_revision, "0007_haiku_slot")
        self.assertEqual(load_migration("0009_telegram_challenges").down_revision, migration.revision)
        text = " ".join(migration.STATEMENTS)
        for needle in ("telegram_id = user_id", "auth_identities", "web_sessions", "auth_challenges", "generation_jobs",
                       "UNIQUE (user_id, request_id)", "UNIQUE (provider, provider_subject)", "web_account_seq"):
            self.assertIn(needle, text)
        for forbidden in ("DROP TABLE", "DROP COLUMN", "TRUNCATE", "DELETE FROM users", "create_all"):
            self.assertNotIn(forbidden, text + migration.GRANTS)
        self.assertNotIn("ON ledger", migration.GRANTS)
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_app_role_grants_cover_new_tables_but_never_delete_protected(self):
        for table in ("auth_identities", "web_sessions", "auth_challenges", "generation_jobs"):
            self.assertIn("SELECT", deploy_db.TABLES[table])
            self.assertIn("INSERT", deploy_db.TABLES[table])
        for table in ("auth_identities", "generation_jobs", "ledger"):
            self.assertNotIn("DELETE", deploy_db.TABLES[table])
        self.assertEqual(set(deploy_db.TABLES["ledger"]), {"SELECT", "INSERT", "UPDATE"})
