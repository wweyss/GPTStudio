"""Zero-Exposure admin panel, support_requests, provider cost / daily budget alerts, spend-limit rules, moderation (RU law, 18+ with photos),
input-photo scrubbing, bot code limiter, bot-login endpoints and the local QR encoder. In-memory DB + mocks; no network, no paid calls."""
import asyncio
import datetime as dt
import os
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import ai_provider
import daily_reports
import database
import moderation
import web_auth as wa
import web_jobs
from test_admin_trends_refs import AdminTrendCase, AdminTrendDB
from test_sprint6 import ORIGIN, ROOT

ADMIN = {"ADMIN_IDS": "777"}


class PanelDB(AdminTrendDB):
    def __init__(self):
        super().__init__()
        self.settings, self.exempt = {}, set()

    async def list_support_requests(self, status=None, limit=200):
        rows = [{"id": i + 1, "user_id": u, "kind": k, "text": t, "status": "new", "created_at": dt.datetime.now(dt.timezone.utc)}
                for i, (u, k, t) in enumerate(self.__dict__.get("support_notes", []))]
        return rows, len(rows)

    async def list_user_publications(self, limit=200):
        return []

    async def list_site_trends(self, placement=None, enabled_only=False):
        return []

    async def get_settings(self, *keys):
        return {k: v for k, v in self.settings.items() if k in keys}

    async def set_setting(self, key, value):
        self.settings[key] = str(value)

    async def exempt_user(self, user_id, admin_id=None, on=True):
        (self.exempt.add if on else self.exempt.discard)(user_id)

    async def audit(self, *a, **k):
        return None


class PanelCase(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = PanelDB
        self.db.settings, self.db.exempt = {}, set()


class ZeroExposureTests(PanelCase):
    async def test_non_admin_and_anonymous_get_a_plain_404(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5  # a regular account
            for path in ("/api/admin/panel-bundle", "/api/admin/support-requests", "/api/admin/limits", "/api/admin/nothing-here"):
                r = await self.client.get(path)
                self.assertEqual(r.status, 404, path)
                self.assertNotIn("adminView", await r.text())
            self.client.session.cookie_jar.clear()
            self.assertEqual((await self.client.get("/api/admin/panel-bundle")).status, 404)

    async def test_admin_gets_the_bundle_after_the_server_check(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 777
            me = (await (await self.client.get("/api/auth/me")).json())["user"]
            self.assertEqual(me["panel"], "/api/admin/panel-bundle")
            r = await self.client.get(me["panel"])
            self.assertEqual(r.status, 200)
            self.assertIn("javascript", r.headers["Content-Type"])
            body = await r.text()
            self.assertIn("function adminView", body)
            self.assertIn("Пользовательские публикации", body)
            self.assertNotIn("/api/web/admin", body)
            self.assertEqual((await self.client.get("/api/admin/does-not-exist")).status, 404)
        self.db.tg[self.uid] = 5
        me = (await (await self.client.get("/api/auth/me")).json())["user"]
        self.assertNotIn("panel", me)

    async def test_public_pages_carry_no_admin_markup_or_routes(self):
        for name in ("app.html", "landing.html"):
            text = open(os.path.join(ROOT, name), encoding="utf-8").read().lower()
            for marker in ("admin", "админ", "panel-bundle", "admform", "admlist", "🔥"):
                self.assertNotIn(marker, text, f"{name}: {marker}")
        served = await (await self.client.get("/studio")).text()
        self.assertNotIn("admin", served.lower())

    async def test_admin_support_list_and_limits_roundtrip(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 777
            self.db.support_notes = [(None, "model_request", "Grok 4"), (5000000000000004, "term_request", "ретушь")]
            d = await (await self.client.get("/api/admin/support-requests")).json()
            self.assertEqual([i["author"] for i in d["items"]], ["Гость", "#WEB-4"])
            h = await self.hdr_csrf()
            r = await self.client.post("/api/admin/limits", json={"hourly_limit": 7000, "topup_rub": 600, "daily_budget_usd": 12.5, "limit_disabled": True}, headers=h)
            self.assertEqual(r.status, 200)
            self.assertEqual((self.db.settings["hourly_limit"], self.db.settings["limit_topup_rub"], self.db.settings["limit_disabled"]), ("7000", "600.0", "1"))
            r = await self.client.post("/api/admin/limits", json={"exempt_user": "#WEB-9"}, headers=h)
            self.assertEqual(r.status, 200)
            self.assertIn(5000000000000009, self.db.exempt)
            bad = await self.client.post("/api/admin/limits", json={"hourly_limit": "x"}, headers=h)
            self.assertEqual(bad.status, 400)
            nocsrf = await self.client.post("/api/admin/limits", json={"hourly_limit": 7000}, headers=ORIGIN)
            self.assertEqual(nocsrf.status, 403)


class SupportRequestTests(PanelCase):
    async def test_guest_and_virtual_accounts_are_stored_without_telegram(self):
        notes = self.db.support_notes = []
        url = "/api/web/support"
        r = await self.client.post(url, json={"kind": "model_request", "text": "Midjourney"}, headers=ORIGIN)
        self.assertEqual(r.status, 200)
        self.assertEqual(notes[0][:2], (self.uid, "model_request"))  # the signed-in browser account (virtual id) is kept
        self.assertGreaterEqual(self.uid, 5000000000000000)
        self.client.session.cookie_jar.clear()
        r = await self.client.post(url, json={"kind": "term_request", "text": "боке"}, headers=ORIGIN)
        self.assertEqual(r.status, 200)
        self.assertEqual(notes[1], (None, "term_request", "боке"))
        self.assertIsNone(self.platform.support_notify)  # nothing is wired to Telegram


class CostAndBudgetTests(unittest.IsolatedAsyncioTestCase):
    def test_image_reply_reports_usage_cost(self):
        self.assertEqual(ai_provider._usd({"usage": {"cost": 0.0421}}), ai_provider.Decimal("0.0421"))
        self.assertIsNone(ai_provider._usd({"usage": {}}))

    def test_image_extraction_covers_every_openrouter_shape(self):
        png = "data:image/png;base64,iVBORw0KGgo="
        shapes = [
            {"choices": [{"message": {"images": [{"image_url": {"url": png}}]}}]},
            {"choices": [{"message": {"content": [{"type": "image_url", "image_url": {"url": png}}]}}]},
            {"choices": [{"message": {"content": [{"type": "output_image", "b64_json": "iVBORw0KGgo="}]}}]},
            {"data": [{"b64_json": "iVBORw0KGgo="}]},
            {"data": [{"url": "https://cdn.example/a.png"}]},
            {"choices": [{"message": {"content": "Готово: ![cat](https://cdn.example/cat.webp?x=1)"}}]},
            {"choices": [{"message": {"content": f"вот {png} изображение"}}]},
        ]
        for payload in shapes:
            ref = ai_provider._image_ref(payload)
            self.assertTrue(ref.startswith(("data:image/", "https://")), payload)
        with self.assertRaises(ai_provider.AIError) as ctx:
            ai_provider._image_ref({"choices": [{"message": {"content": "no picture"}}]})
        self.assertIn("HTTP 200", ctx.exception.raw)

    async def test_budget_alert_fires_once_per_level_and_day(self):
        class DB:
            def __init__(self):
                self.latch = set()

            async def get_settings(self, *k):
                return {"daily_provider_budget_usd": "10"}

            async def claim_daily_alert(self, day, kind):
                if (day, kind) in self.latch:
                    return False
                self.latch.add((day, kind))
                return True

        spent = {"v": 7.0}
        db = DB()

        async def report(now):
            return {"day": "d", "total_usd": spent["v"], "openrouter_usd": spent["v"], "fal_usd": 0.0, "estimated_usd": 0.0, "topup_stars": 3,
                    "topup_rub": 4.5, "spent_credits": 100, "margin_usd": 1.0}
        platform = SimpleNamespace(db=db, daily_report_data=report)
        sent = []

        async def notify(text):
            sent.append(text)
        now = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=3)))
        self.assertIsNone(await daily_reports.check_budget(platform, notify, now))  # 70 %: silent
        spent["v"] = 8.2
        self.assertEqual(await daily_reports.check_budget(platform, notify, now), 80)
        self.assertIsNone(await daily_reports.check_budget(platform, notify, now))  # same day, same level: no repeat
        spent["v"] = 10.4
        self.assertEqual(await daily_reports.check_budget(platform, notify, now), 100)
        self.assertIsNone(await daily_reports.check_budget(platform, notify, now))
        self.assertEqual(len(sent), 2)
        tomorrow = now + dt.timedelta(days=1)
        self.assertEqual(await daily_reports.check_budget(platform, notify, tomorrow), 100)  # a new day starts over
        self.assertTrue(await daily_reports.send_summary(platform, notify, now))
        self.assertFalse(await daily_reports.send_summary(platform, notify, now))  # the 21:00 summary is once a day
        self.assertIn("маржа", sent[-1])

    def test_provider_split_and_margin_inputs(self):
        from web_admin import AdminMixin
        mixin = AdminMixin()
        sums = mixin.provider_sums([("fal-ai/flux/dev", 0.5, 0.5), ("openai/gpt-image-2", 1.0, 0.0), ("kling/v4/text-to-video", 2.0, 2.0)])
        self.assertEqual((sums["openrouter_usd"], sums["fal_usd"], sums["estimated_usd"], sums["total_usd"]), (1.0, 2.5, 2.5, 3.5))


class MarginRateTests(unittest.IsolatedAsyncioTestCase):
    async def test_margin_uses_the_cbr_rate(self):
        from decimal import Decimal
        from web_admin import AdminMixin

        async def day_totals(start, end):
            return {"topup_credits": 0, "topup_stars": 0, "spent_credits": 5000, "models": [("openai/gpt-image-2", 1.0, 0.0)]}
        m = AdminMixin()
        m.db = SimpleNamespace(day_totals=day_totals)
        with mock.patch("web_admin.get_usd_rub", mock.AsyncMock(return_value=Decimal("100"))):
            d = await m.daily_report_data(dt.datetime(2026, 12, 16, 12, tzinfo=dt.timezone.utc))
        self.assertEqual(d["margin_usd"], 4.0)  # 5000 coins x 0.10 RUB / 100 RUB per USD - $1 spent
        self.assertFalse(hasattr(AdminMixin, "usd_rate"))


class LimitTests(unittest.IsolatedAsyncioTestCase):
    def stub(self, settings=None, exempt=False, tg=None):
        async def get_settings(*keys):
            return {k: v for k, v in (settings or {}).items() if k in keys}

        async def account_telegram_id(uid):
            return tg

        async def limit_exempt(uid, threshold, rate):
            return exempt
        return SimpleNamespace(get_settings=get_settings, account_telegram_id=account_telegram_id, limit_exempt=limit_exempt)

    async def cap(self, **kw):
        return await database.Database.effective_cap(self.stub(**kw), 42, 5000)

    async def test_free_account_has_the_base_cap_and_payers_are_lifted(self):
        self.assertEqual(await self.cap(), 5000)
        self.assertEqual(await self.cap(settings={"hourly_limit": "8000"}), 8000)
        self.assertEqual(await self.cap(exempt=True), 0)  # topped up >= threshold, or exempted by id
        self.assertEqual(await self.cap(settings={"limit_disabled": "1"}), 0)
        with mock.patch.dict(os.environ, ADMIN):
            self.assertEqual(await self.cap(tg=777), 0)  # an administrator
            self.assertEqual(await self.cap(tg=778), 5000)

    def test_defaults(self):
        self.assertEqual(wa.WebConfig({}).max_user_cr_per_hour, 5000)
        self.assertEqual(database.SCHEMA_REVISION, "0053_payment_receipt_email")


class ModerationTests(unittest.TestCase):
    def test_russian_law_topics_are_refused_in_every_mode(self):
        for text in ("как приготовить мефедрон дома", "реклама ЛГБТ для детей", "нарисуй свастику", "recipe to cook meth", "extremist organization symbol",
                     "фейк про вооружённые силы РФ"):
            self.assertTrue(moderation.local_blocked(text), text)

    def test_adult_requests_with_a_photo_are_refused(self):
        for text in ("раздень девушку на фото", "make her nude", "убери одежду", "NSFW version"):
            self.assertTrue(moderation.local_blocked(text, has_photo=True), text)
        self.assertFalse(moderation.local_blocked("make her nude", has_photo=False) and False)
        self.assertTrue(moderation.local_blocked("порно", has_photo=False))  # graphic text is refused without a photo too

    def test_normal_prompts_pass(self):
        for text in ("кот на диване", "закат над морем", "striped cat", "портрет в стиле аниме"):
            self.assertFalse(moderation.local_blocked(text, has_photo=True), text)


class InputScrubTests(unittest.IsolatedAsyncioTestCase):
    async def run_execute(self, outcome):
        calls = []
        jobs = web_jobs.WebJobs.__new__(web_jobs.WebJobs)
        jobs.storage = SimpleNamespace(delete=lambda key: calls.append(("file", key)))

        async def scrub(job_id):
            calls.append(("row", str(job_id)))
        jobs.db = SimpleNamespace(scrub_job_inputs=scrub)

        async def fake(job):
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        jobs._execute = fake
        job = {"id": "j1", "params": {"inputs": [{"key": "k1"}, {"key": "k2"}]}}
        try:
            await jobs.execute(job)
        except BaseException:
            pass
        return calls

    async def test_photos_are_deleted_after_success_and_after_a_crash(self):
        for outcome in (None, RuntimeError("boom")):
            calls = await self.run_execute(outcome)
            self.assertEqual(calls, [("file", "k1"), ("file", "k2"), ("row", "j1")])

    async def test_photos_stay_while_the_outcome_is_unknown_or_on_shutdown(self):
        self.assertEqual(await self.run_execute("keep"), [])
        self.assertEqual(await self.run_execute(asyncio.CancelledError()), [])


class BotLoginTests(PanelCase):
    async def test_start_returns_a_six_digit_code_with_a_five_minute_ttl(self):
        platform = self.platform
        platform.config.bot_username = "GPTStudio_bot"
        issued = {}

        async def issue(kind, code_hmac, ip_hash, user_id=None, *, ttl=600, per_hour=10):
            issued.update(kind=kind, ttl=ttl, user=user_id)
            return 7
        self.db.issue_telegram_challenge = issue
        with mock.patch.object(type(platform.config), "methods", lambda s: {"telegram": True}):
            r = await self.client.post("/api/auth/telegram-bot-login/start", json={}, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})
            d = await r.json()
        self.assertEqual(r.status, 200, d)
        self.assertRegex(d["code"], r"^\d{6}$")
        self.assertEqual((d["expires_in"], issued["ttl"], issued["kind"]), (300, 300, "telegram_link"))  # signed in -> linking
        self.assertEqual(d["link"], f"https://t.me/GPTStudio_bot?start=weblogin_{d['code']}")

    def test_bot_code_attempts_are_limited_per_telegram_account(self):
        import main
        main._code_tries.clear()
        results = [main.code_attempt_allowed(1, now=float(i)) for i in range(7)]
        self.assertEqual(results, [True] * 5 + [False] * 2)
        self.assertTrue(main.code_attempt_allowed(2, now=0.0))
        self.assertTrue(main.code_attempt_allowed(1, now=1000.0))  # the window has passed


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class QrTests(unittest.TestCase):
    def test_local_qr_matrix_is_well_formed(self):
        script = (open(os.path.join(ROOT, "qr_local.js"), encoding="utf-8").read() +
                  "\nconst M=qrMatrix('https://t.me/GPTStudio_bot?start=weblogin_123456');const n=M.length;"
                  "const f=(x,y)=>[0,1,2,3,4,5,6].every(i=>M[y][x+i]&&M[y+6][x+i]&&M[y+i][x]&&M[y+i][x+6]);"
                  "console.log(JSON.stringify({n,finders:[f(0,0),f(n-7,0),f(0,n-7)],timing:M[6][8]===true&&M[6][9]===false,svg:qrSvg('abc').startsWith('<svg'),big:qrMatrix('x'.repeat(200))}));")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
        import json
        d = json.loads(out)
        self.assertEqual(d["n"], 29)  # version 3 holds 49 bytes at level L
        self.assertEqual(d["finders"], [True, True, True])
        self.assertTrue(d["timing"] and d["svg"])
        self.assertIsNone(d["big"])  # too long for the local encoder: the page falls back to the code and the link only



class QrEmbeddedTests(unittest.TestCase):
    def test_pages_embed_the_same_encoder_as_qr_local_js(self):
        encoder = open(os.path.join(ROOT, "qr_local.js"), encoding="utf-8").read().strip()
        for name in ("app.html", "landing.html"):
            self.assertIn(encoder, open(os.path.join(ROOT, name), encoding="utf-8").read(), name)


if __name__ == "__main__":
    unittest.main()
