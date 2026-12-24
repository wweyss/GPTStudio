"""Voice section: per-character pricing (pricing.py), catalog entries, quotes and the single Claude Sonnet. No paid API is called."""
import math
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

import models_catalog as mc
import openrouter_pricing as orp
from pricing import voice_cost_usd, voice_price

CBR = Decimal(90)


def formula(usd, margin="0.68"):
    """The project's single margin formula, written out independently of pricing.py."""
    cost_rub = Decimal(usd) * CBR * Decimal("1.035") * Decimal("1.055") * Decimal("1.15")
    return max(1, math.ceil(cost_rub / ((1 - Decimal(margin)) * Decimal("0.10"))))


class VoicePricingTests(unittest.TestCase):
    def test_price_follows_the_provider_tariff_per_1000_characters(self):
        self.assertEqual(voice_cost_usd(1000, "0.10"), Decimal("0.10"))
        self.assertEqual(voice_cost_usd(250, "0.10"), Decimal("0.025"))
        self.assertEqual(voice_cost_usd(300, "0.025"), Decimal("0.0075"))
        self.assertEqual(voice_price(1000, "0.10", CBR), formula("0.10"))
        self.assertEqual(voice_price(300, "0.025", CBR), formula("0.0075"))

    def test_price_grows_with_length_never_below_one_credit(self):
        prices = [voice_price(n, "0.10", CBR) for n in (1, 10, 100, 500, 1000, 2000)]
        self.assertEqual(prices, sorted(prices))
        self.assertEqual(prices[0], 1)
        self.assertGreater(prices[-1], prices[3])
        self.assertLess(voice_price(300, "0.025", CBR), voice_price(300, "0.10", CBR))

    def test_chatterbox_clone_is_a_flat_50_credits_per_started_1000_characters(self):
        import asyncio
        from dataclasses import replace
        spec = replace(mc.ALL["voice_clone"], max_chars=2000)   # the product cap is 300 today; the block maths must hold beyond it

        def quote(chars):
            return asyncio.run(mc.quote(spec, cbr=CBR, chars=chars))

        for chars, credits in ((1, 50), (300, 50), (1000, 50), (1001, 100), (2000, 100)):
            q = quote(chars)
            self.assertEqual(q.credits, credits, chars)
            self.assertEqual(q.api_usd, voice_cost_usd(chars, "0.025"), chars)   # real pro-rata cost stays for margin_watchdog
        self.assertEqual(asyncio.run(mc.quote(spec, cbr=CBR)).credits, 50)   # reference price of the picker
        self.assertFalse(quote(2001).available)
        self.assertFalse(quote(0).available)
        tts = asyncio.run(mc.quote(mc.ALL["voice_tts"], cbr=CBR, chars=1000))
        self.assertEqual(tts.credits, voice_price(1000, "0.10", CBR))   # ElevenLabs is untouched

    def test_negative_length_is_rejected(self):
        with self.assertRaises(ValueError):
            voice_cost_usd(-1, "0.10")


class VoiceCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"FAL_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)

    def test_voice_models_are_real_fal_endpoints_with_published_tariffs(self):
        tts, clone = mc.ALL["voice_tts"], mc.ALL["voice_clone"]
        self.assertEqual((tts.model, tts.usd_per_1k, tts.max_chars), ("fal-ai/elevenlabs/tts/multilingual-v2", Decimal("0.10"), 2000))
        self.assertEqual((clone.model, clone.usd_per_1k, clone.max_chars), ("fal-ai/chatterbox/text-to-speech/multilingual", Decimal("0.025"), 300))
        for spec in (tts, clone):
            self.assertEqual((spec.kind, spec.provider, spec.category, spec.web_only), ("voice", "fal", "voice", True))
            self.assertTrue(spec.paid_only and mc.needs_fal(spec))
        self.assertNotIn("voice_tts", mc.static_meta())  # browser studio only

    async def test_quote_is_priced_by_the_exact_character_count(self):
        for key, n in (("voice_tts", 1), ("voice_tts", 137), ("voice_tts", 2000), ("voice_clone", 300)):
            spec = mc.ALL[key]
            q = await mc.quote(spec, catalog={}, cbr=CBR, media={}, chars=n)
            self.assertTrue(q.available)
            self.assertEqual(q.credits, mc.CLONE_BLOCK_CREDITS if key == "voice_clone" else formula(Decimal(spec.usd_per_1k) * n / 1000))
            self.assertEqual(q.api_usd, Decimal(spec.usd_per_1k) * n / 1000)

    async def test_out_of_range_lengths_and_missing_key_are_not_sellable(self):
        tts, clone = mc.ALL["voice_tts"], mc.ALL["voice_clone"]
        for spec, n in ((tts, 0), (tts, 2001), (clone, 301), (clone, -5)):
            self.assertFalse((await mc.quote(spec, catalog={}, cbr=CBR, media={}, chars=n)).available)
        with patch.dict(os.environ, {"FAL_KEY": ""}):
            self.assertFalse((await mc.quote(tts, catalog={}, cbr=CBR, media={}, chars=10)).available)

    async def test_storefront_exposes_voices_and_the_reference_price(self):
        with patch.object(orp, "get_catalog", return_value=None), patch.object(orp, "get_media_catalog", return_value=None), \
                patch.object(mc, "get_usd_rub", return_value=CBR):
            by = {i["key"]: i for i in await mc.storefront()}
        tts, clone = by["voice_tts"], by["voice_clone"]
        self.assertEqual((tts["price"], clone["price"]), (formula("0.10"), mc.CLONE_BLOCK_CREDITS))
        self.assertTrue(tts["per1k"] and clone["per1k"])
        self.assertEqual((tts["max_chars"], clone["max_chars"]), (2000, 300))
        self.assertEqual([v["id"] for v in tts["voices"]], list(mc.VOICE_KEYS))
        self.assertNotIn("voices", clone)
        self.assertTrue(all(v["name"] and v["gender"] in ("male", "female") for v in tts["voices"]))


class ModelStackTests(unittest.TestCase):
    def test_exactly_one_claude_sonnet_and_it_is_5_5(self):
        sonnets = [s for s in mc.TEXT if "sonnet" in s.model]
        self.assertEqual([(s.key, s.model, s.title) for s in sonnets], [("sonnet56", "anthropic/claude-sonnet-5.6", "Claude Sonnet 5.6"), ("sonnet5_5", "anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5")])
        self.assertNotIn("claude", mc.ALL)
        self.assertNotIn("4.6", " ".join(s.title for s in mc.CATALOG))
        self.assertEqual(mc.text_spec("claude").key, "sonnet56")   # an old stored slot follows its successor
        self.assertTrue(mc.ALL["sonnet56"].recommended)

    def test_new_image_models_are_verified_fal_endpoints_with_published_prices(self):
        # (key, fal endpoint, USD per image published on the fal.ai model page, checked 2026-12-15)
        expected = (("flux31", "blackforestlabs/flux-3.1/text-to-image", "0.030"), ("flux31_fast", "blackforestlabs/flux-3.1/fast/text-to-image", "0.015"),
                    ("seedream55", "bytedance/seedream/v5.5/text-to-image", "0.030"), ("kling_image", "fal-ai/kling-image/o3/text-to-image", "0.028"))
        for key, endpoint, usd in expected:
            spec = mc.ALL[key]
            self.assertEqual((spec.model, spec.fallback_usd, spec.provider, spec.kind, spec.web_only), (endpoint, Decimal(usd), "fal", "image", True))
            self.assertIn(endpoint, fal_endpoints())
            self.assertTrue(mc.needs_fal(spec) and spec.paid_only)
        self.assertLess(mc.ALL["flux31_fast"].fallback_usd, mc.ALL["flux31"].fallback_usd)
        self.assertTrue(mc.ALL["seedream55"].ref_image)   # the edit call adds a per-input fee: it is priced explicitly (ref_input_usd)
        self.assertEqual(mc.ALL["seedream55"].ref_input_usd, Decimal("0.012"))

    def test_new_video_models_use_live_openrouter_skus(self):
        videos = {"data": [
            {"id": "bytedance/seedance-2.5-flash", "supported_durations": [4, 5, 6], "supported_resolutions": ["480p", "720p"],
             "pricing_skus": {"video_tokens": "0.000007", "video_tokens_without_audio": "0.000007"}},
            {"id": "alibaba/wan-3.0", "supported_durations": [2, 5, 10], "supported_resolutions": ["480p", "720p", "1080p"],
             "pricing_skus": {"duration_seconds_480p": "0.05", "duration_seconds_720p": "0.1", "duration_seconds_1080p": "0.2"}}]}
        media = orp.parse_media({}, videos)
        flash, wan = mc.ALL["seedance_flash"], mc.ALL["wan3"]
        self.assertEqual((flash.model, wan.model), ("bytedance/seedance-2.5-flash", "wan/3-0-video"))
        self.assertEqual((flash.provider, wan.provider, flash.web_only, wan.web_only), ("", "kie", True, True))   # Wan 3.0 is a Kie slot
        for spec in (flash,):
            sellable, usd = mc.media_state(spec, media)
            self.assertTrue(sellable)
            self.assertGreater(usd, 0)
        self.assertAlmostEqual(float(mc.media_state(flash, media)[1]), 0.336, places=2)  # token formula, 480p x 5 s
        self.assertGreaterEqual(flash.fallback_usd, mc.media_state(flash, media)[1])   # the fallback never undercuts the live price
        self.assertFalse(mc.media_state(flash, {"x/y": {"kind": "video"}})[0])        # absent from the live list -> not sellable

    def test_seedance_and_wan_families_are_listed_in_the_selector_groups(self):
        names = [s.title for s in mc.CATALOG if s.kind == "video"]
        self.assertIn("Seedance 2.5", names)
        self.assertIn("Seedance 2.5 Flash", names)
        self.assertIn("Wan 3.0", names)
        self.assertIn("HappyWan 4.0", names)


def fal_endpoints():
    import fal_client
    return set(fal_client.IMAGE_ENDPOINTS) | {edit for edit, _ in fal_client.IMAGE_ENDPOINTS.values()}


if __name__ == "__main__":
    unittest.main()
