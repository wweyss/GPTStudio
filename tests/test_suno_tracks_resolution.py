"""Suno returns two tracks per generation (stored together, lyrics + title kept) and image resolution tiers (1K / 2K / 4K) are priced and sent per tier."""
import asyncio
import os
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fal_client
import kie_client
import models_catalog as mc
import music_provider as mp
import mini_app
import web_platform
from ai_provider import AIError, images_api_request
from web_jobs import WebJobs

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")
JPG = b"\xff\xd8\xff\xe0" + b"0" * 20


class SunoTwoTracks(unittest.TestCase):
    def setUp(self):   # these tests pin the legacy /api/v1/generate record shape
        patcher = patch.dict(os.environ, {"SUNO_API": "legacy"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def poll(self, tracks):
        async def ok(*a, **k):
            return {"status": "SUCCESS", "response": {"sunoData": tracks}}
        out = []
        with patch.object(kie_client, "_json_request", ok):
            first = asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0, tracks_out=out))
        return first, out

    def test_poll_returns_every_playable_track_up_to_two(self):
        t = [{"audioUrl": "https://musicfile.kie.ai/a.mp3"}, {"audioUrl": "https://musicfile.kie.ai/b.mp3"}, {"audioUrl": "https://musicfile.kie.ai/c.mp3"}]
        first, out = self.poll(t)
        self.assertEqual(first, t[0])
        self.assertEqual(out, t[:2])
        first, out = self.poll([{"imageUrl": "x"}, t[1]])   # a track without audio is skipped
        self.assertEqual((first, out), (t[1], [t[1]]))

    def test_provider_text_is_cleaned_and_capped(self):
        self.assertEqual(mp._clean_text("a\x00b\r\nc", 10), "ab\nc")
        self.assertEqual(len(mp._clean_text("x" * 9000, mp.LYRICS_STORE_LIMIT)), mp.LYRICS_STORE_LIMIT)
        self.assertEqual(mp._clean_text(None, 10), "")

    def test_job_stores_both_tracks_lyrics_and_keeps_the_first_pair_order(self):
        jobs = WebJobs.__new__(WebJobs)
        jobs.backend = SimpleNamespace(music=lambda prompt, lyrics, d, model="suno", **kw: None)
        stored = []
        jobs._store = lambda data, mime: stored.append((data, mime)) or f"k{len(stored)}"
        out = mp.MusicResult(b"mp3-one", cover=JPG, title="Один", lyrics="текст 1",
                             extra=(mp.MusicTrack(b"mp3-two", cover=JPG, title="Два", lyrics="текст 2"),))
        jobs._call = AsyncMock(return_value=out)
        jobs.actual_credits = AsyncMock(return_value=219)
        q = SimpleNamespace(model="suno/api", api_usd=Decimal("0.06"), credits=219)
        spec = SimpleNamespace(key="suno", duration=0)
        result = asyncio.run(jobs._provide_music({"prompt": "pop", "id": "j", "provider_task_id": None}, spec, q, {}))
        files = result["stored"]["files"]
        self.assertEqual([f["mime"] for f in files], ["audio/mpeg", "image/jpeg", "audio/mpeg", "image/jpeg"])   # files[0] / files[1] stay track 1 + its cover
        self.assertEqual([t["title"] for t in result["stored"]["tracks"]], ["Один", "Два"])
        self.assertEqual(result["stored"]["tracks"][1]["lyrics"], "текст 2")
        self.assertEqual(result["stored"]["final"], 219)   # one price for both tracks

    def test_single_track_job_is_unchanged(self):
        jobs = WebJobs.__new__(WebJobs)
        jobs.backend = SimpleNamespace(music=lambda prompt, lyrics, d, **kw: None)
        jobs._store = lambda data, mime: "k"
        jobs._call = AsyncMock(return_value=mp.MusicResult(b"mp3"))
        jobs.actual_credits = AsyncMock(return_value=40)
        q = SimpleNamespace(model="m", api_usd=Decimal("0.03"), credits=40)
        result = asyncio.run(jobs._provide_music({"prompt": "p", "id": "j"}, SimpleNamespace(key="minimax_music", duration=0), q, {}))
        self.assertEqual(len(result["stored"]["files"]), 1)
        self.assertNotIn("tracks", result["stored"])

    def test_public_job_exposes_tracks_only_when_ready(self):
        row = {"id": "i", "action": "generate", "model_slot": "suno", "prompt": "p", "status": "succeeded", "charged_credits": 219, "refunded": False,
               "created_at": __import__("datetime").datetime(2026, 1, 1), "result": {"files": [], "tracks": [{"title": "T", "lyrics": "L", "secret": 1}]}}
        self.assertEqual(web_platform.public_job(row)["tracks"], [{"title": "T", "lyrics": "L"}])
        self.assertEqual(web_platform.public_job(dict(row, status="running"))["tracks"], [])

    def test_suno_hint_mentions_two_tracks(self):
        self.assertIn("2 полноценных трека за генерацию", mc.ALL["suno"].hint)


class ResolutionTiers(unittest.IsolatedAsyncioTestCase):
    async def quote(self, key, resolution="", refs=0):
        with patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value={})), patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value={})), \
                patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))), patch.object(mc, "provider_enabled", return_value=True), \
                patch.object(mc.provider_prices, "cached_override_usd", return_value=None):
            return await mc.quote(mc.ALL[key], resolution=resolution, refs=refs)

    async def test_each_tier_is_priced_from_its_own_verified_tariff(self):
        prices = [(await self.quote("flux31", t)).credits for t in ("1K", "2K", "4K")]
        self.assertTrue(prices[0] < prices[1] < prices[2])
        self.assertEqual((await self.quote("flux31", "1K")).api_usd, Decimal("0.03"))
        self.assertEqual((await self.quote("flux31", "4K")).api_usd, Decimal("0.28"))
        self.assertEqual((await self.quote("seedream55", "2K")).api_usd, Decimal("0.0525"))
        self.assertEqual((await self.quote("seedream55", "4K", refs=2)).api_usd, Decimal("0.1185") + Decimal("0.024"))
        self.assertEqual((await self.quote("grok_image", "2K")).api_usd, Decimal("0.08"))
        self.assertEqual((await self.quote("kling_image", "2K")).api_usd, Decimal("0.028"))

    async def test_unsold_tier_is_unavailable_never_swapped(self):
        for key, tier in (("kling_image", "4K"), ("grok_image", "4K"), ("flux", "2K"), ("flux31", "8K"), ("suno", "2K")):
            q = await self.quote(key, tier)
            self.assertFalse(q.available, (key, tier))
        self.assertTrue((await self.quote("flux31", "")).available)   # no tier = the old behaviour

    async def test_margin_follows_the_category(self):
        from pricing import fixed_price
        self.assertEqual((await self.quote("seedream55", "4K")).credits, fixed_price(Decimal("0.1185"), Decimal(90), "image_pro"))   # 68 %
        self.assertEqual((await self.quote("flux31", "4K")).credits, fixed_price(Decimal("0.28"), Decimal(90), "image"))   # 63 %

    async def test_kie_only_tier_needs_the_kie_route_and_text_to_image(self):
        with patch.dict("os.environ", {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"banana3": "nano-banana-3"}'}):
            self.assertEqual((await self.quote("banana3", "4K")).api_usd, Decimal("0.045"))
            self.assertEqual((await self.quote("banana3", "1K")).api_usd, Decimal("0.020"))
        with patch.dict("os.environ", {"KIE_API_KEY": "", "KIE_MEDIA_MODELS": ""}):
            self.assertFalse((await self.quote("banana3", "2K")).available)

    async def test_storefront_publishes_exact_tier_prices(self):
        with patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value={})), patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value={})), \
                patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))):
            items = {i["key"]: i for i in await mc.storefront()}
        self.assertEqual(items["flux31"]["resolutions"], ["1K", "2K", "4K"])
        self.assertEqual(len(items["seedream55"]["resprices"]["2K"]), mc.ref_limit(mc.ALL["seedream55"]) + 1)   # price per attached photo count
        self.assertNotIn("resolutions", items["flux"])
        self.assertNotIn("resolutions", items["banana3"])   # no Kie route configured here: the pill is not offered

    def test_provider_requests_carry_the_priced_tier(self):
        self.assertEqual(fal_client.image_request("blackforestlabs/flux-3.1/text-to-image", "cat", "1:1", None, "4K")[1]["resolution"], "4k")
        self.assertEqual(fal_client.image_request("fal-ai/kling-image/o3/text-to-image", "cat", "1:1", None, "2K")[1]["resolution"], "2K")
        self.assertEqual(fal_client.image_request("blackforestlabs/flux-3.1/text-to-image", "cat")[1]["resolution"], "1k")
        with self.assertRaises(AIError):
            fal_client.image_request("blackforestlabs/flux-3.1/text-to-image", "cat", "1:1", None, "16K")
        self.assertEqual(images_api_request("x-ai/grok-imagine-image-2.0", "cat", "1:1", None, "2K")[1]["resolution"], "2K")
        self.assertEqual(images_api_request("x-ai/grok-imagine-image-2.0", "cat")[1]["resolution"], "1K")

    def test_seedream_sizes_stay_inside_the_billing_cap(self):
        for ratio in ("1:1", "4:5", "3:4", "4:3", "16:9", "9:16", "auto"):
            w1, h1 = fal_client.seedream_size(ratio)
            self.assertLessEqual(w1 * h1, 2_601_123)
            w2, h2 = fal_client.seedream_size(ratio, "2K")
            self.assertTrue(2_601_123 < w2 * h2 <= 4_624_220, (ratio, w2 * h2))
            w4, h4 = fal_client.seedream_size(ratio, "4K")
            self.assertTrue(4_624_220 < w4 * h4 <= 8_294_400, (ratio, w4 * h4))
            self.assertEqual((w2 % 16, h2 % 16, w4 % 16, h4 % 16), (0, 0, 0, 0))
        self.assertGreater(fal_client.seedream_size("16:9", "4K")[0], fal_client.seedream_size("16:9", "4K")[1])   # aspect-aware


class ResolutionFormTests(unittest.TestCase):
    base = {"action": "generate", "request_id": "req-12345678", "prompt": "кот", "model": "flux31", "ratio": "1:1"}

    def test_browser_accepts_a_sold_tier(self):
        self.assertEqual(mini_app.validate_form({**self.base, "resolution": "4K"}, [], browser=True)["resolution"], "4K")

    def test_unsold_unknown_or_telegram_tier_is_refused(self):
        for model, tier, browser in (("flux31", "8K", True), ("flux31", "", True), ("flux", "2K", True), ("kling_image", "4K", True), ("flux31", "2K", False)):
            with self.assertRaises(mini_app.FormError, msg=(model, tier, browser)):
                mini_app.validate_form({**self.base, "model": model, "resolution": tier}, [], browser=browser)


if __name__ == "__main__":
    unittest.main()
