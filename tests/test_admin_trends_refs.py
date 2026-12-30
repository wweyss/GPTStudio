"""30-minute live waits without a time-based refund (needs_review + support ticket), Seedream 5.5 reference surcharge,
admin-only trend management (403 for everyone else) and the hero / trends catalog. In-memory DB + mocked providers; no network."""
import asyncio
import io
import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import aiohttp

import ai_provider
import fal_client
import models_catalog as mc
import web_jobs
from ai_provider import UnknownOutcome
from pricing import fixed_price, ref_surcharge_usd
from test_sprint6 import ORIGIN, FakeDB, PlatformCase
from test_sprint6_jobs import REAL_PNG, Backend, JobCase

PNG = REAL_PNG
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class LiveWaitTests(unittest.IsolatedAsyncioTestCase):
    def test_limits_are_thirty_minutes_and_fifteen_poll_errors(self):
        self.assertEqual((fal_client.DEADLINE, fal_client.MAX_POLL_ERRORS), (1800.0, 15))
        self.assertEqual(ai_provider.LIVE_WAIT, 1800)
        self.assertEqual(web_jobs.JOB_TIMEOUTS, {"text": 330, "image": 600, "edit": 600, "video": 1800, "music": 600, "voice": 600})
        self.assertEqual(web_jobs.BATCH_TIMEOUT, 600)

    async def test_openrouter_read_timeout_is_never_resent(self):
        calls = []

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, *a, **kw):
                calls.append(1)
                raise asyncio.TimeoutError()

        cfg = ai_provider.AIConfig(api_key="k")
        with mock.patch("ai_provider.client_session", return_value=Session()), mock.patch("ai_provider.asyncio.sleep", mock.AsyncMock()):
            with self.assertRaises(ai_provider.WaitExpired):   # text: stalled past TEXT_WAIT -> fallback / refund, never a same-link retry
                await ai_provider.generate_with_usage(cfg, "deepseek/deepseek-chat-v3.1", "chat", [], "hi")
            with self.assertRaises(UnknownOutcome):
                await ai_provider.generate_image(cfg, "openai/gpt-image-2", "cat")
        self.assertEqual(len(calls), 2)  # exactly one paid POST per request: no retry on a timeout

    async def test_client_session_waits_up_to_thirty_minutes(self):
        session = ai_provider.client_session(ai_provider.LIVE_WAIT)
        try:
            self.assertEqual((session.timeout.total, session.timeout.sock_read), (1800, 1800))
        finally:
            await session.close()

    async def test_fal_poll_errors_up_to_fifteen_are_tolerated(self):
        outcomes = [aiohttp.ClientError()] * 14 + ["done"]

        class Resp:
            status = 200

            async def json(self):
                return {"status": "COMPLETED"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Session:
            def get(self, *a, **kw):
                item = outcomes.pop(0)
                if item != "done":
                    raise item
                return Resp()

        with mock.patch("fal_client.asyncio.sleep", mock.AsyncMock()):
            await fal_client._wait(Session(), "https://queue.fal.run/x/status", 100, 0)
        self.assertEqual(outcomes, [])


class NeedsReviewJobTests(JobCase):
    async def test_timeout_keeps_the_reservation_and_marks_needs_review(self):
        async def hang(*a):
            await asyncio.sleep(30)
        self.backend.image = hang
        with mock.patch.dict(web_jobs.JOB_TIMEOUTS, {"image": 0.05}):
            gid = (await (await self.post(self.form())).json())["generation_id"]
            await self.settle()
        row = self.db.by_id[gid]
        self.assertEqual((row["status"], row["refunded"]), ("reconciliation", False))
        self.assertEqual(row["error"], "needs_review\n§ TimeoutError: ")
        self.assertEqual(self.db.wallet["paid"], 100 - 7)  # coins stay reserved: no blind refund
        import web_platform
        self.assertEqual(web_platform.public_job(row)["status"], "needs_review")

    async def test_fal_deadline_goes_to_review_and_the_clock_never_refunds_it(self):
        async def late(*a):
            raise UnknownOutcome("Генерация занимает больше обычного.")
        self.backend.image = late
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        row = self.db.by_id[gid]
        self.assertEqual(row["status"], "reconciliation")
        self.assertTrue(row["error"].startswith("needs_review\n§ UnknownOutcome"))
        row["params"] = row["params"] or {}
        row["created_at"] = datetime(2020, 1, 1, tzinfo=timezone.utc)  # far older than RECONCILE_MAX_AGE
        await self.jobs.reconcile()
        self.assertEqual((row["status"], row["refunded"]), ("reconciliation", False))

    async def test_explicit_provider_refusal_still_refunds_automatically(self):
        self.backend.error = ai_provider.AIError("refused")
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        row = self.db.by_id[gid]
        self.assertEqual((row["status"], row["refunded"], self.db.wallet["paid"]), ("failed", True, 100))

    async def test_support_ticket_for_a_review_job_carries_id_model_and_provider(self):
        sent = self.db.support_notes = []
        self.db.__class__ = type("RevDB", (type(self.db),), {"get_generation": lambda s, uid, gid: _get(s, uid, gid)})

        async def _get(s, uid, gid):
            row = s.by_id.get(gid)
            return dict(row) if row else None
        gid = "11111111-1111-4111-8111-111111111111"
        self.db.by_id[gid] = {"id": gid, "action": "generate", "model_slot": "seedream55", "prompt": "кот", "status": "reconciliation",
                              "error": "needs_review", "created_at": datetime.now(timezone.utc), "charged_credits": None, "refunded": False,
                              "result": None}
        headers = {**ORIGIN, "X-CSRF-Token": self.csrf_value}
        r = await self.client.post("/api/web/support", json={"kind": "job_review", "job_id": gid}, headers=headers)
        self.assertEqual(r.status, 200)
        sent = [n[2] for n in sent]
        self.assertIn(gid, sent[0])
        self.assertIn("Seedream 5.5", sent[0])
        self.assertIn("fal.ai", sent[0])
        again = await self.client.post("/api/web/support", json={"kind": "job_review", "job_id": gid}, headers=headers)   # a repeat / double click
        self.assertEqual((again.status, (await again.json()).get("duplicate")), (200, True))
        self.assertEqual(len(self.db.support_notes), 1)   # no second ticket
        self.db.by_id[gid]["error"] = "other"  # only a job that really waits for review can be sent
        r = await self.client.post("/api/web/support", json={"kind": "job_review", "job_id": gid}, headers=headers)
        self.assertEqual(r.status, 404)


class SeedreamReferencePriceTests(unittest.IsolatedAsyncioTestCase):
    def test_seedream_55_takes_photo_references(self):
        spec = mc.ALL["seedream55"]
        self.assertTrue(spec.ref_image and spec.supports_portrait_refs)
        self.assertGreaterEqual(mc.ref_limit(spec), 3)
        self.assertGreaterEqual(mc.ref_limit(mc.ALL["seedream"]), 3)
        self.assertTrue(mc.ALL["seedream"].supports_portrait_refs)

    async def test_surcharge_goes_through_the_margin_formula(self):
        spec, cbr = mc.ALL["seedream55"], Decimal("90")
        prices = []
        for n in range(0, 5):
            q = await mc.quote(spec, catalog={}, cbr=cbr, media={}, refs=n)
            expected = fixed_price(Decimal("0.030") + Decimal("0.012") * n, cbr, "image_pro")
            self.assertEqual(q.credits, expected, n)
            self.assertEqual(q.api_usd, Decimal("0.030") + ref_surcharge_usd(Decimal("0.012"), n))
            prices.append(q.credits)
        self.assertEqual(prices, sorted(prices))
        self.assertGreater(prices[3], prices[0])
        flat = await mc.quote(mc.ALL["flux31"], catalog={}, cbr=cbr, media={}, refs=3)
        self.assertEqual(flat.credits, (await mc.quote(mc.ALL["flux31"], catalog={}, cbr=cbr, media={})).credits)  # other models: no hidden surcharge

    async def test_storefront_publishes_the_exact_price_table(self):
        with mock.patch("models_catalog.openrouter_pricing.get_catalog", mock.AsyncMock(return_value={})), \
             mock.patch("models_catalog.openrouter_pricing.get_media_catalog", mock.AsyncMock(return_value={})), \
             mock.patch("models_catalog.get_usd_rub", mock.AsyncMock(return_value=Decimal("90"))):
            items = {i["key"]: i for i in await mc.storefront()}
        table = items["seedream55"]["refprices"]
        self.assertEqual(len(table), mc.ref_limit(mc.ALL["seedream55"]) + 1)
        self.assertEqual(table[0], items["seedream55"]["price"])
        self.assertEqual(table[2], fixed_price(Decimal("0.030") + Decimal("0.024"), Decimal("90"), "image_pro"))
        self.assertNotIn("refprices", items["flux31"])


class SeedreamChargeTests(JobCase):
    async def test_attached_photos_are_charged_with_the_surcharge(self):
        seen = []

        class Priced(Backend):
            async def image(self, model, prompt, ratio, refs=None):
                self.refs = len(refs or [])
                return await self._out()

            async def quote(self, spec, chars=None, refs=0):
                seen.append(refs)
                credits = fixed_price(Decimal("0.030") + ref_surcharge_usd(spec.ref_input_usd, refs), Decimal("90"), "image")
                return SimpleNamespace(available=True, credits=credits, model=spec.model, api_usd=Decimal("0.03"), live_rates=False)
        self.backend = self.jobs.backend = Priced()
        self.db.wallet["paid"] = 1000
        with mock.patch.dict(os.environ, {"FAL_KEY": "k"}):
            fd = self.form(model="seedream55")
            for name in ("a.png", "b.png", "c.png"):
                fd.add_field("images[]", PNG, filename=name, content_type="image/png")
            r = await self.post(fd)
            self.assertEqual(r.status, 202)
            gid = (await r.json())["generation_id"]
            await self.settle()
        row = self.db.by_id[gid]
        want = fixed_price(Decimal("0.030") + Decimal("0.036"), Decimal("90"), "image")
        self.assertEqual((row["status"], row["charged_credits"], 1000 - self.db.wallet["paid"]), ("succeeded", want, want))
        self.assertEqual((seen, self.backend.refs), ([3, 3], 3))  # quoted with the photos at acceptance and again at execution
        self.assertGreater(want, fixed_price(Decimal("0.030"), Decimal("90"), "image"))


class AdminTrendDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.cards, self.nid, self.tg, self.mail = {}, 0, {}, {}

    async def account_telegram_id(self, uid):
        return self.tg.get(uid)

    async def account_email(self, uid):
        return self.mail.get(uid)

    async def account_profile(self, uid):
        return {"user_id": uid, "paid": 0, "bonus": 0}

    async def list_site_trends(self, placement=None, enabled_only=False):
        rows = [dict(r) for r in self.cards.values() if (not placement or r["placement"] == placement) and (not enabled_only or r["enabled"])]
        return sorted(rows, key=lambda r: (r["sort_order"], r["id"]))

    async def get_site_trend(self, tid):
        row = self.cards.get(int(tid))
        return dict(row) if row else None

    async def create_site_trend(self, admin_id, data):
        self.nid += 1
        now = datetime.now(timezone.utc)
        row = {"id": self.nid, "created_at": now, "updated_at": now, **data}
        self.cards[self.nid] = row
        return dict(row)

    async def update_site_trend(self, admin_id, tid, data):
        row = self.cards.get(int(tid))
        if row is None:
            return None
        row.update(data)
        row["updated_at"] = datetime.now(timezone.utc)
        return dict(row)

    async def delete_site_trend(self, admin_id, tid):
        return self.cards.pop(int(tid), None)


class AdminTrendCase(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = AdminTrendDB
        self.db.cards, self.db.nid, self.db.tg, self.db.mail = {}, 0, {}, {}
        await self.login()
        self.uid = next(iter(self.db.sessions.values()))

    def hdr(self):
        return {**ORIGIN}

    async def hdr_csrf(self):
        return {**ORIGIN, "X-CSRF-Token": await self.csrf()}

    def form(self, **fields):
        fd = aiohttp.FormData(default_to_multipart=True)
        for k, v in fields.items():
            fd.add_field(k, v)
        return fd

    async def create(self, placement="hero", **over):
        fields = {"placement": placement, "kind": "image", "title": "Космический кот", "prompt": "кот в скафандре", "model": "banana3", "sort_order": "1"}
        fields.update(over)
        fd = self.form(**fields)
        fd.add_field("media", PNG, filename="a.png", content_type="image/png")
        return await self.client.post("/api/web/admin/site-trends", data=fd, headers=await self.hdr_csrf())


class AdminAccessTests(AdminTrendCase):
    async def test_non_admin_gets_404_on_every_admin_endpoint(self):
        with mock.patch.dict(os.environ, {"ADMIN_IDS": "777"}):
            self.db.tg[self.uid] = 5  # a regular account
            h = await self.hdr_csrf()
            self.assertEqual((await self.client.get("/api/web/admin/site-trends", headers=h)).status, 404)
            self.assertEqual((await self.create()).status, 404)
            self.assertEqual((await self.client.put("/api/web/admin/site-trends/1", data=self.form(title="x"), headers=h)).status, 404)
            self.assertEqual((await self.client.delete("/api/web/admin/site-trends/1", headers=h)).status, 404)
            me = await (await self.client.get("/api/auth/me")).json()
            self.assertFalse(me["user"]["is_admin"])
        self.assertEqual(self.db.cards, {})

    async def test_anonymous_gets_404_and_admin_without_csrf_gets_403(self):
        self.client.session.cookie_jar.clear()
        anon = await self.client.get("/api/web/admin/site-trends")
        self.assertEqual(anon.status, 404)
        await self.login()
        with mock.patch.dict(os.environ, {"ADMIN_IDS": "777"}):
            self.db.tg[self.uid] = 777
            fd = self.form(placement="hero", kind="image", title="Кот")
            fd.add_field("media", PNG, filename="a.png", content_type="image/png")
            r = await self.client.post("/api/web/admin/site-trends", data=fd, headers=self.hdr())  # no X-CSRF-Token
            self.assertEqual(r.status, 403)
            me = await (await self.client.get("/api/auth/me")).json()
            self.assertTrue(me["user"]["is_admin"])


class AdminTrendFlowTests(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self._env = mock.patch.dict(os.environ, {"ADMIN_IDS": "777"})
        self._env.start()
        self.db.tg[self.uid] = 777

    async def asyncTearDown(self):
        self._env.stop()
        await super().asyncTearDown()

    async def test_error_reports_admin_api_lists_and_resolves(self):
        h = await self.hdr_csrf()
        await self.db.add_error_report(self.uid, "11111111-1111-4111-8111-111111111111", "banana3", "HTTP 502: bad gateway", "кот")
        data = await (await self.client.get("/api/web/admin/error-reports", headers=h)).json()
        self.assertEqual(data["unresolved"], 1)
        item = data["items"][0]
        self.assertEqual((item["error"], item["prompt"], item["job_id"]), ("HTTP 502: bad gateway", "кот", "11111111-1111-4111-8111-111111111111"))
        self.assertEqual((await self.client.post("/api/web/admin/error-reports/999/resolve", headers=h)).status, 404)
        self.assertEqual((await self.client.post(f"/api/web/admin/error-reports/{item['id']}/resolve", headers=h)).status, 200)
        self.assertEqual((await (await self.client.get("/api/web/admin/error-reports", headers=h)).json())["unresolved"], 0)

    async def test_trend_use_counts_once_per_user_and_needs_csrf(self):
        h = await self.hdr_csrf()
        self.assertEqual((await self.client.post("/api/web/site-trends/5/use", headers=ORIGIN)).status, 403)
        self.assertEqual((await (await self.client.post("/api/web/site-trends/5/use", headers=h)).json())["counted"], True)
        self.assertEqual((await (await self.client.post("/api/web/site-trends/5/use", headers=h)).json())["counted"], False)
        self.assertEqual((await self.client.post("/api/web/site-trends/abc/use", headers=h)).status, 404)

    async def test_error_reports_closed_to_non_admins(self):
        self.db.tg[self.uid] = 1
        self.assertEqual((await self.client.get("/api/web/admin/error-reports")).status, 404)

    async def test_create_publish_hide_and_delete_a_hero_card(self):
        r = await self.create("hero")
        self.assertEqual(r.status, 201)
        item = (await r.json())["item"]
        self.assertEqual((item["placement"], item["mode"], item["model"], item["enabled"]), ("hero", "image", "banana3", True))
        self.assertNotIn("media_key", item)
        public = await (await self.client.get("/api/public/site-trends?placement=hero")).json()
        self.assertEqual([i["title"] for i in public["items"]], ["Космический кот"])
        self.assertNotIn("enabled", public["items"][0])
        media = await self.client.get(public["items"][0]["media_url"])
        self.assertEqual((media.status, media.headers["Content-Type"]), (200, "image/png"))
        # hide -> gone from the public list and from the media route
        h = await self.hdr_csrf()
        fd = self.form(enabled="0")
        r = await self.client.put(f"/api/web/admin/site-trends/{item['id']}", data=fd, headers=h)
        self.assertEqual((r.status, (await r.json())["item"]["enabled"]), (200, False))
        self.assertEqual((await (await self.client.get("/api/public/site-trends?placement=hero")).json())["items"], [])
        self.assertEqual((await self.client.get(public["items"][0]["media_url"])).status, 404)
        admin_list = await (await self.client.get("/api/web/admin/site-trends?placement=hero", headers=h)).json()
        self.assertEqual(len(admin_list["items"]), 1)
        self.assertTrue(any(m["key"] == "banana3" for m in admin_list["models"]))
        # delete removes the file too
        key = self.db.cards[item["id"]]["media_key"]
        path = os.path.join(self.tmp.name, "site", key)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual((await self.client.delete(f"/api/web/admin/site-trends/{item['id']}", headers=h)).status, 200)
        self.assertFalse(os.path.exists(path))
        self.assertEqual((await self.client.delete(f"/api/web/admin/site-trends/{item['id']}", headers=h)).status, 404)

    async def test_before_after_pair_video_and_ordering(self):
        h = await self.hdr_csrf()
        fd = self.form(placement="trend", kind="before_after", title="Реставрация", category="Фото", description="Было-стало", official="1")
        fd.add_field("media", JPEG, filename="after.jpg", content_type="image/jpeg")
        fd.add_field("before", PNG, filename="before.png", content_type="image/png")
        r = await self.client.post("/api/web/admin/site-trends", data=fd, headers=h)
        self.assertEqual(r.status, 201)
        pair = (await r.json())["item"]
        self.assertTrue(pair["official"] and pair["before_url"])
        self.assertEqual((await self.client.get(pair["before_url"])).headers["Content-Type"], "image/png")
        # a pair without the second photo is refused
        fd = self.form(placement="trend", kind="before_after", title="Без пары")
        fd.add_field("media", PNG, filename="a.png", content_type="image/png")
        self.assertEqual((await self.client.post("/api/web/admin/site-trends", data=fd, headers=h)).status, 400)
        # video card, sorted before the pair
        fd = self.form(placement="trend", kind="video", title="Кинокадр", sort_order="-5", model="veo")
        fd.add_field("media", MP4, filename="a.mp4", content_type="video/mp4")
        r = await self.client.post("/api/web/admin/site-trends", data=fd, headers=h)
        self.assertEqual((r.status, (await r.json())["item"]["mode"]), (201, "video"))
        titles = [i["title"] for i in (await (await self.client.get("/api/public/site-trends?placement=trend")).json())["items"]]
        self.assertEqual(titles, ["Кинокадр", "Реставрация"])

    async def test_bad_input_is_rejected(self):
        for over, expect in (({"title": "x"}, 400), ({"model": "no-such-model"}, 400), ({"kind": "video"}, 400), ({"placement": "other"}, 400),
                             ({"kind": "before_after"}, 400)):
            self.assertEqual((await self.create(**over)).status, expect, over)
        fd = self.form(placement="hero", kind="image", title="Подмена")
        fd.add_field("media", b"<html>not an image</html>", filename="x.png", content_type="image/png")  # the real signature decides, not the header
        self.assertEqual((await self.client.post("/api/web/admin/site-trends", data=fd, headers=await self.hdr_csrf())).status, 400)
        self.assertEqual(self.db.cards, {})
        self.assertEqual((await self.client.get("/api/public/site-trends?placement=nope")).status, 400)

    async def test_empty_catalog_returns_an_empty_list_so_pages_use_their_builtin_cards(self):
        for placement in ("hero", "trend"):
            body = await (await self.client.get(f"/api/public/site-trends?placement={placement}")).json()
            self.assertEqual((body["ok"], body["items"]), (True, []))


class SweepKeepsAdminMediaTests(unittest.TestCase):
    def test_site_folder_is_never_swept(self):
        import tempfile
        from web_storage import ResultStorage
        with tempfile.TemporaryDirectory() as root:
            main, site = ResultStorage(root), ResultStorage(os.path.join(root, "site"))
            old, kept = main.save(PNG, "image/png"), site.save(PNG, "image/png")
            future = __import__("time").time() + 90 * 86400
            self.assertEqual(main.sweep(now=future), 1)
            self.assertIsNone(main.read(old))
            self.assertIsNotNone(site.read(kept))


if __name__ == "__main__":
    unittest.main()
