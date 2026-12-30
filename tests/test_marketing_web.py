import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4
from datetime import datetime, timedelta, timezone

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from marketing.store import Conflict
from marketing.web import MarketingRoutes, VISITOR_COOKIE


class Engine:
    @asynccontextmanager
    async def connect(self):
        yield "read"

    @asynccontextmanager
    async def begin(self):
        yield "write"


class MarketingWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pid = uuid4()
        self.click = uuid4()
        self.placement = {
            "id": self.pid, "campaign_name": "Test",
            "utm_source": "tg", "utm_medium": "paid",
        }
        self.store = AsyncMock()
        self.store.placement.return_value = self.placement
        self.store.record_click.return_value = {"id": self.click}
        self.store.placements.return_value = [self.placement]
        self.store.create_placement.return_value = self.placement
        self.store.campaigns.return_value = []

        async def gate(request, write):
            if request.headers.get("X-Test-Admin") != "yes":
                return None, web.Response(status=404)
            if write and request.headers.get("X-Test-CSRF") != "yes":
                return None, web.Response(status=403)
            return 7, None

        app = web.Application()
        MarketingRoutes(Engine(), gate, "https://gptstudioai.ru", "GPTStudioBot", store=self.store).install(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_admin_routes_hidden_and_csrf_preserved(self):
        for path in ("/api/admin/marketing/campaigns", "/api/admin/marketing/placements",
                     f"/api/admin/marketing/placements/{self.pid}/clicks",
                     "/api/admin/marketing/report", "/api/admin/marketing/report.csv",
                     "/api/admin/marketing/performance", "/api/admin/marketing/performance.csv"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status, 404)
        for path in ("/api/admin/marketing/campaigns", "/api/admin/marketing/placements"):
            res = await self.client.post(path, json={}, headers={"X-Test-Admin": "yes"})
            self.assertEqual(res.status, 403)
        self.store.create_campaign.assert_not_awaited()
        self.store.create_placement.assert_not_awaited()

    async def test_admin_can_list_and_create_placement(self):
        h = {"X-Test-Admin": "yes", "X-Test-CSRF": "yes"}
        res = await self.client.get("/api/admin/marketing/placements", headers=h)
        self.assertEqual(res.status, 200)
        self.assertEqual(set((await res.json())["placements"][0]["links"]), {"web", "bot", "miniapp"})
        data = {"platform_name": "Канал"}
        res = await self.client.post("/api/admin/marketing/placements", headers=h, json=data)
        self.assertEqual(res.status, 201)
        self.store.create_placement.assert_awaited_once_with("write", 7, data)

    async def test_invalid_body_and_conflict(self):
        h = {"X-Test-Admin": "yes", "X-Test-CSRF": "yes", "Content-Type": "application/json"}
        res = await self.client.post("/api/admin/marketing/campaigns", headers=h, data=b"[")
        self.assertEqual(res.status, 400)
        res = await self.client.post("/api/admin/marketing/campaigns", headers=h, data=b"x" * 17000)
        self.assertEqual(res.status, 400)
        self.store.create_campaign.assert_not_awaited()
        self.store.update_placement.side_effect = Conflict("update")
        res = await self.client.put(f"/api/admin/marketing/placements/{self.pid}", headers=h, data=json.dumps({"version": 1}))
        self.assertEqual(res.status, 409)

    async def test_valid_redirect_records_click_and_uses_configured_destination(self):
        url = f"/r/{self.pid.hex}/bot?next=https://evil.test"
        res = await self.client.get(url, headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
        self.assertEqual(res.status, 302)
        self.assertEqual(res.headers["Location"], "https://t.me/GPTStudioBot?start=ad_c_" + self.click.hex)
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        self.assertTrue(res.cookies[VISITOR_COOKIE]["httponly"])
        self.assertTrue(res.cookies[VISITOR_COOKIE]["secure"])
        args = self.store.record_click.await_args.args
        self.assertEqual(args[:3], ("write", self.pid, "bot"))
        self.assertIsNotNone(args[3])
        self.assertFalse(args[4])

    async def test_preview_not_counted_as_eligible_or_given_cookie(self):
        res = await self.client.get(f"/r/{self.pid.hex}/miniapp", headers={"User-Agent": "TelegramBot"}, allow_redirects=False)
        self.assertEqual(res.status, 302)
        self.assertNotIn(VISITOR_COOKIE, res.cookies)
        self.store.record_click.assert_awaited_once_with("write", self.pid, "miniapp", None, True)

    async def test_direct_utm_visit_is_matched_to_a_placement_then_redirected(self):
        app = web.Application()
        routes = MarketingRoutes(Engine(), None, "https://gptstudioai.ru", "GPTStudioBot", store=self.store)

        async def landing(request):
            return await routes.direct_web(request) or web.Response(text="landing")
        app.router.add_get("/", landing)
        self.store.ensure_direct_placement = AsyncMock(return_value=self.placement)
        async with TestClient(TestServer(app)) as client:
            res = await client.get("/?utm_source=yandex&utm_medium=cpc&utm_campaign=Zima&ref=WEB-5&yclid=9",
                                   headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 302)
            self.assertEqual(res.headers["Location"], f"/r/{self.pid.hex}/web?ref=WEB-5")
            params = self.store.ensure_direct_placement.await_args.args[1]
            self.assertEqual((params["utm_source"], params["utm_medium"], params["campaign"]), ("yandex", "cpc", "Zima"))
            for url, headers in (("/", {"User-Agent": "Mozilla/5.0"}), ("/?utm_source=yandex", {"User-Agent": "Googlebot"}),
                                 (f"/?utm_source=yandex&click_id={self.click.hex}", {"User-Agent": "Mozilla/5.0"})):
                self.store.ensure_direct_placement.reset_mock()
                res = await client.get(url, headers=headers, allow_redirects=False)
                self.assertEqual(res.status, 200, url)
                self.store.ensure_direct_placement.assert_not_awaited()
            self.store.ensure_direct_placement.return_value = None   # auto-placement limit reached: the page still opens
            res = await client.get("/?utm_source=yandex", headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 200)

    async def test_flood_of_random_sources_never_reaches_storage_but_real_direct_does(self):
        app = web.Application()
        routes = MarketingRoutes(Engine(), None, "https://gptstudioai.ru", "GPTStudioBot", store=self.store)

        async def landing(request):
            return await routes.direct_web(request) or web.Response(text="landing")
        app.router.add_get("/", landing)
        self.store.ensure_direct_placement = AsyncMock(return_value=self.placement)
        async with TestClient(TestServer(app)) as client:
            for i in range(20):
                res = await client.get(f"/?utm_source=rnd{i}&utm_campaign=x{i}", headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
                self.assertEqual(res.status, 200)
            self.store.ensure_direct_placement.assert_not_awaited()
            res = await client.get("/?utm_source=yandex&utm_medium=cpc&utm_campaign=718161297", headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 302)

    async def test_vk_click_reaches_storage_without_leaking_to_final_destination(self):
        routes = MarketingRoutes(Engine(), None, "https://gptstudioai.ru", "GPTStudioBot", store=self.store)
        app = web.Application()
        async def landing(request):
            return await routes.direct_web(request) or web.Response(text="landing")
        app.router.add_get("/", landing)
        self.store.ensure_direct_placement.return_value = self.placement
        headers = {"User-Agent": "Mozilla/5.0"}
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/?rb_clickid=QA-123&ref=WEB-5", headers=headers, allow_redirects=False)
            params = self.store.ensure_direct_placement.await_args.args[1]
            self.assertEqual((params["utm_source"], params["utm_medium"]), ("vk", "cpc"))
            self.assertNotIn("rb_clickid", params)
            final = await self.client.get(response.headers["Location"], headers=headers, allow_redirects=False)
            self.assertEqual(self.store.record_click.await_args.kwargs["rb_clickid"], "QA-123")
            self.assertNotIn("QA-123", final.headers["Location"])
            self.assertIn("ref=WEB-5", final.headers["Location"])
            for invalid in ("", "a" * 257, "bad%20value"):
                result = await client.get("/?rb_clickid=" + invalid, headers=headers, allow_redirects=False)
                self.assertEqual(result.status, 200)

    async def test_studio_ad_click_is_measured_and_returns_to_studio(self):
        app = web.Application()
        routes = MarketingRoutes(Engine(), None, "https://gptstudioai.ru", "GPTStudioBot", store=self.store)

        async def studio(request):
            return await routes.direct_web(request) or web.Response(text="studio")
        app.router.add_get("/studio", studio)
        routes.install(app)
        self.store.ensure_direct_placement = AsyncMock(return_value=self.placement)
        async with TestClient(TestServer(app)) as client:
            res = await client.get("/studio?utm_source=yandex&utm_medium=cpc&utm_campaign=karty",
                                   headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 302)
            self.assertEqual(res.headers["Location"], f"/r/{self.pid.hex}/web?to=studio")
            res = await client.get(res.headers["Location"], headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 302)
            loc = res.headers["Location"]
            self.assertTrue(loc.startswith("https://gptstudioai.ru/studio?"), loc)
            self.assertIn(f"click_id={self.click.hex}", loc)
            self.assertNotIn("#", loc)   # the fragment is inherited from the original URL by the browser
            self.store.ensure_direct_placement.reset_mock()
            res = await client.get(loc[len("https://gptstudioai.ru"):], headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=False)
            self.assertEqual(res.status, 200)   # already measured: no loop, no second click
            self.store.ensure_direct_placement.assert_not_awaited()
            res = await client.get(f"/r/{self.pid.hex}/web?to=//evil.com", allow_redirects=False)
            self.assertEqual(res.status, 404)

    async def test_invalid_placement_or_platform_does_not_record_click(self):
        res = await self.client.get(f"/r/{self.pid.hex}/evil", allow_redirects=False)
        self.assertEqual(res.status, 404)
        self.store.placement.return_value = None
        res = await self.client.get(f"/r/{self.pid.hex}/web", allow_redirects=False)
        self.assertEqual(res.status, 404)
        self.store.record_click.assert_not_awaited()

    async def test_report_unavailable_until_full_collection(self):
        res = await self.client.get("/api/admin/marketing/report", headers={"X-Test-Admin": "yes"})
        self.assertEqual(res.status, 503)
        self.assertFalse((await res.json())["ok"])

    async def test_performance_unavailable_until_full_collection(self):
        res = await self.client.get("/api/admin/marketing/performance", headers={"X-Test-Admin": "yes"})
        self.assertEqual(res.status, 503)

    async def test_performance_filters_csv_and_no_partial_period(self):
        now = datetime.now(timezone.utc)
        report = AsyncMock()
        report.placement_snapshot.return_value = (now, [{"campaign_name":"=1+1","eligible_clicks":0}])
        async def gate(request, write):
            return 7, None
        app=web.Application()
        MarketingRoutes(Engine(),gate,"https://gptstudioai.ru","GPTStudioBot",report=report,
                        coverage_from=now-timedelta(days=1)).install(app)
        client=TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        res=await client.get("/api/admin/marketing/performance?source=max")
        self.assertEqual(res.status,200)
        body=await res.json()
        self.assertFalse(body["financial_metrics_available"])
        self.assertEqual(body["placements"][0]["eligible_clicks"],0)
        self.assertEqual(report.placement_snapshot.await_args.kwargs["source"],"max")
        res=await client.get("/api/admin/marketing/performance.csv")
        self.assertEqual(res.status,200)
        self.assertIn("'=1+1",await res.text())
        res=await client.get("/api/admin/marketing/performance?from=2026-12-01")
        self.assertEqual(res.status,400)
