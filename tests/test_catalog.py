import json
import os
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import main
import models_catalog as mc
import music_provider
import openrouter_pricing as orp
from ai_provider import AIConfig, AIError, VideoResult, VideoUnsupported
from pricing import calc_credits, fixed_price

API = {"data": [
    {"id": "deepseek/deepseek-chat", "pricing": {"prompt": "0.0000003", "completion": "0.0000012"}},
    {"id": "google/gemini-2.5-flash-image", "pricing": {"prompt": "0.0000003", "completion": "0.0000025", "image": "0.04"}},
    {"id": "alibaba/happywan", "pricing": {"prompt": "0", "completion": "0", "request": "0.2"}},
    {"id": "bad", "pricing": "x"}, {"pricing": {}}, "junk",
]}


class OpenRouterPricingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        orp._memory.update(data=None, at=0.0)

    def test_parse_models(self):
        cat = orp.parse_models(API)
        self.assertEqual(set(cat), {"deepseek/deepseek-chat", "google/gemini-2.5-flash-image", "alibaba/happywan", "bad"})
        self.assertEqual(orp.token_rates(cat, "deepseek/deepseek-chat"), (Decimal("0.0000003"), Decimal("0.0000012")))
        self.assertEqual(orp.flat_usd(cat, "google/gemini-2.5-flash-image"), Decimal("0.04"))
        self.assertEqual(orp.flat_usd(cat, "alibaba/happywan"), Decimal("0.2"))
        self.assertIsNone(orp.flat_usd(cat, "deepseek/deepseek-chat"))

    def test_missing_slug_switches_to_family_reserve(self):
        cat = orp.parse_models(API)
        self.assertEqual(orp.pick_model(cat, "alibaba/wan-2.1", ("alibaba/happywan",)), "alibaba/happywan")
        self.assertEqual(orp.pick_model(cat, "deepseek/deepseek-chat", ("x/y",)), "deepseek/deepseek-chat")
        self.assertEqual(orp.pick_model(cat, "a/b", ("c/d",)), "a/b")
        self.assertEqual(orp.pick_model(None, "a/b", ("c/d",)), "a/b")

    async def test_cache_hit_skips_network_and_miss_stores_6h(self):
        redis = AsyncMock()
        redis.get.return_value = json.dumps({"a/b": {"prompt": "1"}})
        with patch.object(orp, "_client", return_value=redis), patch.object(orp, "_fetch", AsyncMock(side_effect=AssertionError)):
            self.assertEqual(await orp.get_catalog(), {"a/b": {"prompt": "1"}})
        redis = AsyncMock()
        redis.get.return_value = None
        with patch.object(orp, "_client", return_value=redis), patch.object(orp, "_fetch", AsyncMock(return_value={"c/d": {}})):
            await orp.get_catalog()
        self.assertEqual(redis.set.await_args.kwargs["ex"], 21600)

    async def test_api_down_returns_none_without_cache(self):
        with patch.object(orp, "_client", return_value=None), patch.object(orp, "_fetch", AsyncMock(side_effect=OSError)):
            self.assertIsNone(await orp.get_catalog())


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    def test_new_flagships_flags_and_pricing_category(self):
        astra, banana = mc.ALL["astra"], mc.ALL["banana3"]
        self.assertEqual((astra.model, astra.title, astra.kind, astra.category), ("openai/gpt-6.3-astra", "GPT Astra 6.3", "text", "flagship_text"))
        self.assertEqual((banana.model, banana.title, banana.kind, banana.category), ("google/gemini-nano-banana-3", "Nano Banana 3", "image", "image_pro"))
        for spec in (astra, banana):
            self.assertTrue(spec.recommended and spec.is_new and spec.paid_only)
            self.assertFalse(spec.legacy_media)  # photo is sold only when the live media catalog lists it
        self.assertIsNotNone(astra.fallback_rates)
        self.assertGreater(banana.fallback_usd, 0)
        for key in ("sonnet56", "seedream", "veo"):
            self.assertTrue(mc.ALL[key].recommended)
        self.assertFalse(mc.ALL["primary"].recommended or mc.ALL["primary"].is_new)

    def test_flags_reach_storefront_compact_rows_and_static_meta(self):
        items = [{"key": "a", "price": 5, "recommended": True, "is_new": True}, {"key": "b", "price": 7, "soon": True},
                 {"key": "c", "price": 9, "unavailable": True, "recommended": True}]
        self.assertEqual(mc.compact_catalog(items), [["a", 5, 24], ["b", 7, 1], ["c", 9, 10]])
        meta = mc.static_meta()
        self.assertEqual((meta["astra"]["r"], meta["astra"]["w"], meta["primary"]["r"], meta["primary"]["w"]), (1, 1, 0, 0))

    def test_registry_matches_spec(self):
        self.assertEqual([s.key for s in mc.TEXT], ["primary", "haiku", "r1", "gpt4o", "astra", "qwen3", "qwen_max",
                                                     "deepseek_flash", "sonnet56", "sonnet5_5", "fable52", "opus56", "opus5_5", "sol62", "gemini4", "qwen4_max", "qwen4_fast", "grok43", "grok47", "codex", "sonar_web", "sonar_pro_web"])
        self.assertEqual([s.model for s in mc.TEXT], ["deepseek/deepseek-chat", "anthropic/claude-haiku-5.5", "deepseek/deepseek-r1",
                                                      "openai/gpt-4o", "openai/gpt-6.3-astra", "qwen/qwen3-235b-a22b", "qwen/qwen-max",
                                                      "deepseek/deepseek-v4.1-flash-1214", "anthropic/claude-sonnet-5.6", "anthropic/claude-sonnet-5.5", "anthropic/claude-fable-5.2", "anthropic/claude-opus-5.6", "anthropic/claude-opus-5.5",
                                                      "openai/gpt-6.2-sol", "google/gemini-4-neon", "qwen/qwen4-max", "qwen/qwen4-35b-a3b", "x-ai/grok-4.3", "x-ai/grok-4.7", "openai/gpt-5.3-codex",
                                                      "perplexity/sonar", "perplexity/sonar-pro"])
        self.assertEqual([s.bonus_ok for s in mc.TEXT], [True, True, False, False, False, True, False, True, False, False, False, False, False, False, False, False, True, False, False, False, True, False])
        self.assertEqual([s.category for s in mc.TEXT], ["mass_text"] * 2 + ["flagship_text"] * 3 + ["mass_text", "flagship_text", "mass_text"] + ["flagship_text"] * 8 + ["mass_text", "flagship_text", "flagship_text", "flagship_text", "mass_text", "flagship_text"])
        self.assertEqual([s.key for s in mc.IMAGE], ["flux", "seedream", "gemini_image", "gpt_image", "banana3", "banana_pro"])
        self.assertEqual([s.key for s in mc.VIDEO], ["wan", "seedance", "hailuo", "veo"])
        self.assertEqual([s.model for s in mc.VIDEO], ["alibaba/happywan", "bytedance/seedance-2.5", "minimax/hailuo-3-max", "google/veo-3.1-lite"])
        self.assertEqual([s.fallback_usd for s in mc.IMAGE], [Decimal(x) for x in ("0.0336", "0.026", "0.035", "0.058", "0.045", "0.134")])
        self.assertEqual([s.fallback_usd for s in mc.VIDEO], [Decimal(x) for x in ("0.25", "0.52", "0.25", "0.12")])
        self.assertEqual([s.fallback_usd for s in mc.MUSIC], [Decimal("0.06"), Decimal("0.03")])
        self.assertEqual([s.fallback_usd for s in mc.EDIT], [Decimal("0.0336"), Decimal("0.134"), Decimal("0.045")])
        self.assertEqual([s.model for s in mc.EDIT], ["google/gemini-3.1-flash-lite-image", "google/gemini-3-pro-image", "google/gemini-nano-banana-3"])
        self.assertEqual(len(mc.TEXT) + len(mc.IMAGE) + len(mc.VIDEO), 28 + 2 + 2)
        self.assertEqual(len(mc.ALL), 26 + 2 + 2 + 4 + 2 + 1 + 4 + 2 + 2 + 2 + 1 + 3 + 5 + 1 + 1 + 1 + 2 + 5 + 1 + 1 + 3 + 15 + 13 + 10 + 1 + 2 + 1 + 4 + 3 + 30 + 3 + 4 + 2 + 28 + 16)  # +16 Seedance 2.0 Mini / Fast (480p/720p x 5/10/15 s) and HappyHorse 1.1 (720p/1080p x 5/10 s); +28 Veo 6 s / 8 s slots (14 Veo tiers x 2); +2 hidden VModel slots (hairstyle, watermark remover); +4 VModel image utilities (background removal, 4K upscale, try-on, clothing change); +3 VModel (Face Swap Photo / Video, Talking Photo); +30 Seedance 2.6 (720p/1080p/4K) and 2.6 Flash (720p/1080p) x 5/10/15/20/25/30 s single-pass slots; +3 Seedance 2.5 15 s slots (480p/720p/1080p, snap to a long reference clip); +4 Kling 4.0 Omni Reference 720p/1080p x 5/10 s (Kie); +1 browser-side cutout (RMBG_LOCAL); +1 Kling 4.0 Flash video-to-video (fal.ai); +2 Kling 2.6 Motion Control 720p/1080p (Kie); +10 quality-tier slots (HappyWan 720p/1080p x 5/10 s, Seedance 2.5 720p/1080p x 5/10 s, Seedance Flash 720p, Hailuo 768p); +13 sound/resolution slots (Veo 3.1 / Fast / Lite twins, Wan 3.0 720p/1080p); +15 video quality-tier slots (Kling 4.0 1080p/4k x 5/10 s, Grok 1.5 and Lite 480p/1080p, Kling 4.5 480p 10 s, PixVerse V7 480p/1080p/2K x 5/10 s); +1 web-only Nano Banana 3 editor tier; +1 Claude Opus; +1 ACE-Step (fal.ai, back next to Suno / MiniMax); +5 (Grok Imagine Image 2.0; Kling 4.0 5/10 s; Grok Imagine Video 1.5 and Lite); +1 FLUX.1 Dev (fal.ai); 16 text/photo/video + 2 music modes + 2 editor tiers + 4 fal.ai slots (Suno, MiniMax, Kling) + 2 ten-second long-video slots; + 4 fal.ai images (FLUX 3.1, FLUX 3.1 Fast, Seedream 5.5, Kling Image O3) + 2 OpenRouter videos (Seedance 2.5 Flash, Wan 3.0) + 2 voice modes
        for removed in ("gemini", "gemini_pro", "qwen", "o3mini", "grok", "sonar", "flux_pro", "recraft", "kling"):
            self.assertNotIn(removed, mc.ALL)
        for s in (*mc.IMAGE, *mc.VIDEO, *mc.MUSIC, *mc.EDIT):
            self.assertTrue(s.paid_only)
        self.assertEqual([s.category for s in mc.VIDEO], ["video"] * 4)
        self.assertEqual([s.category for s in mc.MUSIC], ["music", "music"])
        self.assertEqual(set(mc.EDIT_ACTIONS), {"rmbg", "hd", "anime", "clothes", "face", "bg", "erase", "custom"})
        self.assertEqual(mc.text_spec("gpt").key, "primary")  # legacy slot
        for gone in ("gemini", "qwen", "sonar", "grok", "o3mini", "gemini_pro", "unknown", None):
            self.assertEqual(mc.text_spec(gone).key, "primary")  # a slot removed from the catalog falls back to DeepSeek V4
        self.assertEqual(mc.text_spec("haiku").key, "haiku")

    async def test_fallback_price_when_api_down(self):
        with patch.object(orp, "get_catalog", AsyncMock(return_value=None)):
            q = await mc.quote(mc.ALL["gemini_image"], None, Decimal(90))
        self.assertEqual(q.credits, calc_credits("0.035", 90, "0.63"))
        self.assertEqual(q.model, "google/gemini-2.5-flash-image")

    async def test_live_api_price_and_reserve_model(self):
        cat = orp.parse_models(API)
        q = await mc.quote(mc.ALL["gemini_image"], cat, Decimal(90))
        # API says 0.04 and the fallback is 0.035: the higher figure wins, never below the fallback.
        self.assertEqual(q.api_usd, Decimal("0.04"))
        self.assertEqual(q.credits, calc_credits("0.04", 90, "0.63"))
        # Without a specialised media list nothing is swapped: wan stays happywan and is priced by its fallback.
        video = await mc.quote(mc.VIDEO[0], cat, Decimal(90), {})
        self.assertEqual(video.model, "alibaba/happywan")
        self.assertEqual(video.credits, calc_credits("0.25", 90, "0.48"))  # the 0.25 fallback (the live 480p price) beats the older 0.2 API figure
        self.assertTrue(video.available)
        # No silent substitution: another slug never serves the slot, even when only that slug is listed.
        media = {"alibaba/wan-2.1": {"kind": "video", "usd5": None, "ok5": True}}
        same = await mc.quote(mc.VIDEO[0], {}, Decimal(90), media)
        self.assertEqual(same.model, "alibaba/happywan")
        speed = await mc.quote(mc.ALL["edit_speed"], {}, Decimal(90), {"google/gemini-2.5-flash-image": {"kind": "image"}})
        self.assertEqual(speed.model, mc.ALL["edit_speed"].model)
        self.assertTrue(all(not s.reserves and s.reserve_usd is None for s in mc.CATALOG))

    async def test_media_availability_comes_from_specialised_catalogs_not_from_models_list(self):
        cat = orp.parse_models(API)  # plain /models list: none of the media slugs are in it
        media = {"bytedance-seed/seedream-5-0-flash": {"kind": "image"}, "google/gemini-nano-banana-3": {"kind": "image"}}
        for key in ("seedream", "banana3"):      # new models listed in the specialised catalogs
            q = await mc.quote(mc.ALL[key], cat, Decimal(90), media)
            self.assertTrue(q.available)
            self.assertEqual(q.model, mc.ALL[key].model)
        for key in ("wan", "hailuo", "veo", "flux", "gpt_image"):   # sold before Sprint 5: not blocked by absence
            self.assertTrue((await mc.quote(mc.ALL[key], cat, Decimal(90), media)).available, key)
        for key in ("seedance",):                                    # new and not found anywhere: never sold
            self.assertFalse((await mc.quote(mc.ALL[key], cat, Decimal(90), media)).available, key)
        with patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value=None)):   # hermetic: fetch failed
            self.assertTrue((await mc.quote(mc.ALL["wan"], cat, Decimal(90), None)).available)
            self.assertFalse((await mc.quote(mc.ALL["seedance"], cat, Decimal(90), None)).available)

    async def test_video_cost_floor_and_5_second_support(self):
        media = {"alibaba/happywan": {"kind": "video", "usd5": "1.0", "ok5": True},
                 "bytedance/seedance-2.5": {"kind": "video", "usd5": None, "ok5": True},
                 "minimax/hailuo-3-max": {"kind": "video", "usd5": "0.5", "ok5": False}}
        wan = await mc.quote(mc.ALL["wan"], None, Decimal(90), media)
        self.assertEqual(wan.api_usd, Decimal("1.0"))                    # catalog floor beats the cheaper fallback
        self.assertEqual(wan.credits, fixed_price("1.0", 90, "video"))   # graduated margin above $0.45
        self.assertLess(wan.credits, calc_credits("1.0", 90, "0.48"))
        self.assertFalse((await mc.quote(mc.ALL["seedance"], None, Decimal(90), media)).available)  # token-priced: no safe bound
        self.assertFalse((await mc.quote(mc.ALL["hailuo"], None, Decimal(90), media)).available)    # 5 s not supported
        wrong_kind = {"alibaba/happywan": {"kind": "image"}}
        self.assertFalse((await mc.quote(mc.ALL["wan"], None, Decimal(90), wrong_kind)).available)

    async def test_video_economy_pricing_uses_selected_resolution_without_audio(self):
        wan = {"kind": "video", "skus": {"duration_seconds_480p": "0.05", "duration_seconds_720p": "0.1", "duration_seconds_1080p": "0.2"},
               "durs": list(range(2, 46)), "res": ["480p", "720p", "1080p"], "usd5": "1.0", "ok5": True}
        self.assertEqual(orp.video_quote(wan, 5, "480p"), (Decimal("0.25"), False))
        veo = {"kind": "video", "durs": [4, 6, 8], "res": ["720p", "1080p"],
               "skus": {"duration_seconds_with_audio": "0.08", "duration_seconds_without_audio": "0.05",
                        "duration_seconds_with_audio_720p": "0.05", "duration_seconds_without_audio_720p": "0.03"}}
        self.assertEqual(orp.video_quote(veo, 4, "720p"), (Decimal("0.12"), False))
        self.assertEqual(orp.video_quote(veo, 4, "720p", audio=True), (Decimal("0.20"), False))
        seed = {"skus": {"video_tokens_without_audio": "0.0000107"}}
        usd, estimated = orp.video_quote(seed, 5, "480p")
        self.assertTrue(estimated and Decimal("0.4") < usd < Decimal("0.7"))
        self.assertIsNone(orp.video_quote({"skus": {}}, 5, "480p"))
        media = {"alibaba/happywan": wan, "google/veo-3.1-lite": veo}
        self.assertEqual((await mc.quote(mc.ALL["wan"], None, Decimal(90), media)).api_usd, Decimal("0.25"))  # not the 1080p maximum
        self.assertTrue((await mc.quote(mc.ALL["veo"], None, Decimal(90), media)).available)
        veo5 = dict(veo, durs=[6, 8])   # requested 4 s no longer offered: never silently changed
        self.assertFalse((await mc.quote(mc.ALL["veo"], None, Decimal(90), {"google/veo-3.1-lite": veo5})).available)

    def test_video_usd_parsing_of_real_sku_shapes(self):
        row = {"pricing_skus": {"duration_seconds_480p": "0.05", "duration_seconds_1080p": "0.2", "input_video_seconds_1080p": "9"}}
        self.assertEqual(orp.video_usd(row), Decimal("1.00"))
        cents = {"pricing_skus": {"cents_per_video_output_second_720p": "14", "cents_per_image_input": "1"}}
        self.assertEqual(orp.video_usd(cents), Decimal("0.70"))
        self.assertIsNone(orp.video_usd({"pricing_skus": {"video_tokens": "0.000007"}}))
        self.assertIsNone(orp.video_usd({}))

    async def test_new_image_fallbacks_cover_verified_endpoint_prices(self):
        # Prices read from OpenRouter /images/models/<id>/endpoints on the review day (USD per image).
        verified = {"seedream": Decimal("0.018")}
        for key, observed in verified.items():
            self.assertGreaterEqual(mc.ALL[key].fallback_usd, observed)
        self.assertEqual(mc.ALL["seedream"].model, "bytedance-seed/seedream-5-0-flash")  # the 5.0-flash slug does not exist

    async def test_storefront_marks_unavailable_text(self):
        with patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value=orp.parse_models(API))), \
             patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value=None)), \
             patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))):
            items = {i["key"]: i for i in await mc.storefront()}
        self.assertTrue(items["sonnet56"]["unavailable"])
        self.assertEqual(mc.price_label(items["sonnet56"]), "Временно недоступна")
        self.assertNotIn("unavailable", items["wan"])
        self.assertTrue(items["seedance"]["unavailable"])  # new video model without a specialised-catalog entry
        self.assertNotIn("grok_video", items)

    async def test_zero_image_price_is_ignored(self):
        for zero in ("0", 0.0):
            cat = orp.parse_models({"data": [{"id": "google/gemini-2.5-flash-image", "pricing": {"image": zero}}]})
            q = await mc.quote(mc.ALL["gemini_image"], cat, Decimal(90))
            self.assertEqual(q.api_usd, Decimal("0.035"))
            self.assertGreater(q.credits, 40)

    async def test_higher_api_price_wins(self):
        cat = orp.parse_models({"data": [{"id": "google/gemini-2.5-flash-image", "pricing": {"image": "0.5"}}]})
        q = await mc.quote(mc.ALL["gemini_image"], cat, Decimal(90))
        self.assertEqual(q.api_usd, Decimal("0.5"))

    def test_cache_key_is_v3(self):
        self.assertTrue(orp.CACHE_KEY.endswith(":v3"))

    async def test_text_start_price_is_dynamic_and_from(self):
        cat = orp.parse_models(API)
        q = await mc.quote(mc.TEXT[0], cat, Decimal(90))
        self.assertEqual(q.rates, (Decimal("0.0000003"), Decimal("0.0000012")))
        self.assertEqual(q.credits, max(10, calc_credits(Decimal("0.0000003") * 400 + Decimal("0.0000012") * 400, 90, "0.78")))

    async def test_storefront_labels(self):
        with patch.object(orp, "get_catalog", AsyncMock(return_value=None)), patch.object(orp, "get_media_catalog", AsyncMock(return_value=None)), \
             patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))), \
             patch.dict(os.environ, {}, clear=True):
            items = await mc.storefront()
        by = {i["key"]: i for i in items}
        self.assertTrue(mc.price_label(by["sonnet56"]).startswith("от "))
        self.assertRegex(mc.price_label(by["sonnet56"]), r"^от 🪙 \d+$")
        self.assertNotIn("CR", mc.price_label(by["sonnet56"]))
        self.assertFalse(mc.price_label(by["veo"]).startswith("от"))
        self.assertEqual(mc.price_label(by["song"]), "Скоро")
        self.assertEqual(mc.price_label(by["edit_speed"]), f"🪙 {by['edit_speed']['price']}")
        self.assertLess(by["edit_speed"]["price"], by["edit_quality"]["price"])
        self.assertEqual(mc.hint_line(mc.ALL["edit_speed"], by["edit_speed"]), f"⚡ Скорость • 🪙 {by['edit_speed']['price']} — мгновенная правка для соцсетей")
        self.assertEqual(mc.hint_line(mc.ALL["primary"], by["primary"]), f"DeepSeek V4 • от 🪙 {by['primary']['price']} — быстрые ответы, можно с бонусов")
        self.assertEqual(mc.hint_line(mc.ALL["veo"], by["veo"]), f"Veo 3.1 Lite • 🪙 {by['veo']['price']} — кинокачество 4 сек, основной баланс")
        with patch.object(orp, "get_catalog", AsyncMock(return_value=None)), patch.object(orp, "get_media_catalog", AsyncMock(return_value=None)), \
             patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))), \
             patch.dict(os.environ, {"FAL_KEY": "k"}, clear=True):
            on = {i["key"]: i for i in await mc.storefront()}
        self.assertEqual(mc.price_label(on["beat"]), f"🪙 {on['beat']['price']}")


class GptImageKieTierTests(unittest.IsolatedAsyncioTestCase):
    async def test_gpt_image_tiers_match_the_verified_kie_tariff(self):
        import kie_client
        spec = mc.ALL["gpt_image"]
        self.assertEqual(spec.res_route, "kie")
        self.assertEqual(spec.resolutions, ("1K", "2K", "4K"))
        self.assertEqual({t: mc.res_tier_usd(spec, t) for t in spec.resolutions},
                         {t: Decimal(v) for t, v in kie_client.KNOWN_KIE_COSTS["gpt_image"].items()})
        with patch.dict(os.environ, {"KIE_API_KEY": "k"}):
            prices = [(await mc.quote(spec, catalog={}, cbr=Decimal(90), media={}, resolution=t)) for t in spec.resolutions]
        self.assertTrue(all(q.available for q in prices))
        self.assertLess(prices[0].credits, prices[1].credits)
        self.assertLess(prices[1].credits, prices[2].credits)
        for q in prices:   # every tier keeps the 50 % watchdog gross
            self.assertGreaterEqual(1 - q.api_usd * 90 / (Decimal(q.credits) * Decimal("0.1")), Decimal("0.5"))


class HonestFallbackTests(unittest.TestCase):
    def test_gpt_image26_hidden_and_never_suggested(self):
        self.assertTrue(mc.ALL["gpt_image26"].hidden)
        self.assertNotIn("gpt_image26", {mc.suggest_alternative(s, 1) for s in mc.ALL.values()})

    def test_no_cross_model_kie_routes(self):
        import kie_client
        for key, kie_id in {**kie_client.KNOWN_IMAGE_ROUTES, **kie_client.KNOWN_KIE_ROUTES}.items():
            self.assertIn(key, mc.ALL, key)   # a route is keyed by the slot of the very same model
        self.assertNotIn("gpt_image26", kie_client.KNOWN_IMAGE_ROUTES)
        self.assertNotIn("gpt_image26", kie_client.KNOWN_KIE_ROUTES)


class MusicTests(unittest.TestCase):
    def test_bodies(self):
        _, custom, song = music_provider.music_request_body("suno", "pop", "la la")
        self.assertEqual((custom, song["style"], song["prompt"]), (True, "pop", "la la"))
        _, _, beat = music_provider.music_request_body("minimax_music", "lo-fi")
        self.assertIn("[inst]", beat["prompt"])
        for bad in (("x", "a"), ("suno", ""), ("suno", "a" * 1001)):
            with self.assertRaises(AIError):
                music_provider.music_request_body(*bad)

    def test_enabled_only_with_key(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(music_provider.enabled())
        with patch.dict(os.environ, {"FAL_KEY": "k"}, clear=True):
            self.assertTrue(music_provider.enabled())
            self.assertTrue(music_provider.model_enabled("minimax_music"))
            self.assertFalse(music_provider.model_enabled("suno"))
        with patch.dict(os.environ, {"SUNO_API_KEY": "s"}, clear=True):
            self.assertTrue(music_provider.model_enabled("suno"))
            self.assertFalse(music_provider.model_enabled("minimax_music"))


class FakeDB:
    def __init__(self, ok=True):
        self.ok, self.events = ok, []

    async def reserve_credits(self, uid, amount, reason, *, paid_only=False, budget=None):
        self.events.append(("reserve", amount, paid_only))
        return object() if self.ok else None

    async def capture_credits(self, uid, res, final, reason, *, api_usd=None, model=None, paid_only=False, api_estimated=False):
        self.events.append(("capture", final, api_usd, model))
        self.estimated = api_estimated

    async def claim_request(self, uid, rid):
        seen = self.__dict__.setdefault("claims", set())
        first = (uid, rid) not in seen
        seen.add((uid, rid))
        return first

    async def refund_credits(self, uid, res, reason):
        self.events.append(("refund",))

    async def balances(self, uid):
        return {"balance": 0, "paid_credits": 0, "bonus_credits": 0}


class FlowTests(unittest.IsolatedAsyncioTestCase):
    """Reserve -> API -> Capture / Refund for video, music and the photo editor."""

    def setUp(self):
        self.db = FakeDB()
        self.msg = MagicMock()
        for name in ("answer", "answer_video", "answer_audio", "answer_photo"):
            setattr(self.msg, name, AsyncMock())
        patches = [patch.object(main, "db", self.db, create=True), patch.object(main, "ai_config", AIConfig("k")),
                   patch.object(main, "menu", lambda: None),
                   patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value=None)),
                   patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value=None)),
                   patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main.busy.clear()

    async def test_video_success_captures_real_cost(self):
        expected = (await mc.quote(mc.VIDEO[0])).credits
        with patch.object(main, "generate_video", AsyncMock(return_value=VideoResult(b"mp4", Decimal("0.11")))) as gen:
            await main.run_video(self.msg, 1, "wan", "sea")
        gen.assert_awaited_once()
        self.msg.answer_video.assert_awaited_once()
        self.assertEqual(self.db.events[0], ("reserve", expected, True))
        self.assertEqual(self.db.events[1], ("capture", expected, Decimal("0.11"), "alibaba/happywan"))

    async def test_video_unsupported_endpoint_refunds_and_tells_user(self):
        with patch.object(main, "generate_video", AsyncMock(side_effect=VideoUnsupported("Видео-генерация сейчас недоступна у провайдера."))):
            await main.run_video(self.msg, 1, "veo", "sea")
        self.assertEqual([e[0] for e in self.db.events], ["reserve", "refund"])
        self.assertIn("Кредиты возвращены", self.msg.answer.await_args.args[0])
        self.assertNotIn(1, main.busy)

    async def test_editor_uses_hidden_prompt_and_fallback_usd(self):
        result = MagicMock(data=b"p", filename="x.png", api_usd=None)
        with patch.object(main, "edit_image", AsyncMock(return_value=result)) as edit:
            await main.run_edit(self.msg, 1, "custom", b"photo", "сделай красным")
        self.assertIn("сделай красным", edit.await_args.args[2])
        self.assertEqual(edit.await_args.args[1], "google/gemini-3.1-flash-lite-image")  # default tier: speed
        self.assertEqual(self.db.events[1][2], Decimal("0.0336"))
        with patch.object(main, "edit_image", AsyncMock(return_value=result)) as edit:
            await main.run_edit(self.msg, 1, "hd", [(b"a", "image/png"), (b"b", "image/jpeg")], "", "quality")
        self.assertEqual(edit.await_args.args[1], "google/gemini-3-pro-image")
        self.assertIn("Two images", edit.await_args.args[2])
        self.assertEqual(self.db.events[3][2], Decimal("0.134"))

    async def test_music_requires_fal_key(self):
        with patch.dict(os.environ, {}, clear=True):
            await main.run_music(self.msg, 1, "beat", "lo-fi")
        self.assertEqual(self.db.events, [])
        self.assertIn("скоро", self.msg.answer.await_args.args[0].lower())

    async def test_music_success_sends_audio(self):
        with patch.dict(os.environ, {"SUNO_API_KEY": "k"}, clear=True), \
             patch.object(main.music_provider, "generate_music", AsyncMock(return_value=music_provider.MusicResult(b"mp3"))):
            await main.run_music(self.msg, 1, "song", "pop\nla la")
        self.msg.answer_audio.assert_awaited_once()
        self.assertEqual(self.db.events[1][0], "capture")

    async def test_insufficient_paid_balance_never_calls_api(self):
        self.db.ok = False
        gen = AsyncMock()
        with patch.object(main, "generate_video", gen):
            await main.run_video(self.msg, 1, "wan", "sea")
        gen.assert_not_awaited()
        self.assertEqual(len(self.db.events), 1)


class BonusEligibleTests(unittest.TestCase):
    def test_cheap_vmodel_photo_utilities_are_payable_with_bonus_coins(self):
        for key in ("bg_remove", "watermark_remove", "upscale_4k", "faceswap_photo"):
            self.assertTrue(mc.ALL[key].bonus_ok and not mc.ALL[key].paid_only, key)
            self.assertTrue(next(i for i in mc.catalog_payload() if i["key"] == key)["bonus_ok"], key) if hasattr(mc, "catalog_payload") else None
        for key in ("try_on", "clothing_change", "hairstyle", "faceswap_video", "talking_photo"):
            self.assertTrue(mc.ALL[key].paid_only, key)


if __name__ == "__main__":
    unittest.main()


class StudioGenerateTests(unittest.IsolatedAsyncioTestCase):
    """Mini App web_app_data {"action": "generate"} -> Reserve -> API -> Capture / Refund."""
    counter = 0

    def setUp(self):
        from test_mini_app import TOKEN
        self.db = FakeDB()
        self.msg = MagicMock()
        self.msg.from_user.id = 7
        for name in ("answer", "answer_video", "answer_photo"):
            setattr(self.msg, name, AsyncMock())
        patches = [patch.object(main, "db", self.db, create=True), patch.object(main, "ai_config", AIConfig("k")),
                   patch.object(main, "menu", lambda: None), patch.object(main, "register", AsyncMock()),
                   patch.object(main, "navigate", AsyncMock()), patch.object(main, "refresh_balance", AsyncMock()),
                   patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value=None)),
                   patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value=None)),
                   patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))),
                   patch.dict(os.environ, {"BOT_TOKEN": TOKEN})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main.busy.clear()

    def send(self, **fields):
        from test_mini_app import signed
        StudioGenerateTests.counter += 1
        body = {"action": "generate", "init_data": signed(), "request_id": f"req-{StudioGenerateTests.counter:08d}", **fields}
        self.msg.web_app_data = MagicMock(data=body if isinstance(body, str) else json.dumps(body))

    async def test_valid_photo_request(self):
        from ai_provider import ImageResult
        price = (await mc.quote(mc.ALL["gemini_image"])).credits
        key = mc.ALL["gemini_image"].key
        self.send(type="photo", model=key, prompt=" cat ")
        result = ImageResult(b"png")
        with patch.object(main, "generate_image", AsyncMock(return_value=result)) as gen:
            await main.mini_app_data(self.msg)
        gen.assert_awaited_once()
        self.assertEqual(gen.await_args.args[2], "cat")
        self.msg.answer_photo.assert_awaited_once()
        self.assertIn("Принял задачу из студии", self.msg.answer.await_args_list[0].args[0])
        self.assertIn(f"списано 🪙 {price}", self.msg.answer.await_args_list[0].args[0])
        self.assertEqual([e[0] for e in self.db.events], ["reserve", "capture"])

    async def test_valid_video_request(self):
        self.send(type="video", model="wan", prompt="sea")
        with patch.object(main, "generate_video", AsyncMock(return_value=VideoResult(b"mp4", Decimal("0.11")))):
            await main.mini_app_data(self.msg)
        self.msg.answer_video.assert_awaited_once()
        self.assertIn("видео", self.msg.answer.await_args_list[0].args[0])
        self.assertEqual([e[0] for e in self.db.events], ["reserve", "capture"])

    async def test_insufficient_paid_credits(self):
        self.db.ok = False
        self.send(type="video", model="wan", prompt="sea")
        with patch.object(main, "generate_video", AsyncMock()) as gen:
            await main.mini_app_data(self.msg)
        gen.assert_not_awaited()
        self.msg.answer_video.assert_not_awaited()
        self.assertEqual([e[0] for e in self.db.events], ["reserve"])
        self.assertTrue(self.msg.answer.await_args.args[0])

    async def test_invalid_json_and_bad_fields_rejected(self):
        for raw in ("{not json", json.dumps([1])):
            self.msg.web_app_data = MagicMock(data=raw)
            await main.mini_app_data(self.msg)
        for fields in ({"type": "video", "model": "nope", "prompt": "x"}, {"type": "photo", "model": "wan", "prompt": "x"},
                       {"type": "audio", "model": "wan", "prompt": "x"}, {"type": "photo", "model": mc.IMAGE[0].key, "prompt": "  "}):
            self.send(**fields)
            await main.mini_app_data(self.msg)
        self.assertEqual(self.db.events, [])
        self.assertIn("не приняты", self.msg.answer.await_args.args[0])
