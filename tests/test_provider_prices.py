"""Tokenomics V2.1: 10 credits = 1 RUB, category margins/minimums, live provider price reconciliation and the admin sync button.
No network, no paid calls: every provider and the CBR are mocked."""
import json
import os
import unittest
from decimal import Decimal
from unittest import mock

import cbr_rate
import database
import models_catalog as mc
import pricing
import provider_prices as pp
from test_admin_trends_refs import AdminTrendCase

ADMIN = {"ADMIN_IDS": "777"}
FAL = {"prices": [{"endpoint_id": "fal-ai/flux/dev", "unit_price": "0.05", "unit": "image", "currency": "USD"},
                  {"endpoint_id": "kling/v4/text-to-video", "unit_price": "0.2", "unit": "second", "currency": "USD"},
                  {"endpoint_id": "bad", "unit_price": "-1", "unit": "image", "currency": "USD"},
                  {"endpoint_id": "eur", "unit_price": "1", "unit": "image", "currency": "EUR"}]}
KIE_PAGE = ("<table><tr><th>Model</th><th>Price</th></tr><tr><td>Suno V5</td><td>12 credits / song</td></tr>"
            "<tr><td>Veo 3</td><td>40 credits (fast) 250 credits</td></tr><tr><td>Broken</td><td>n/a</td></tr></table>")


class MatrixTests(unittest.TestCase):
    def test_base_scale_and_category_minimums(self):
        self.assertEqual(pricing.NET_RUB_PER_CREDIT, Decimal("0.10"))
        self.assertEqual(pricing.CATEGORY_MIN, {"mass_text": 10, "flagship_text": 20})
        self.assertEqual(pricing.text_price("0", 85, "mass_text"), 10)
        self.assertEqual(pricing.text_price("0", 85, "flagship_text"), 20)
        self.assertEqual(pricing.calc_credits("0.01", 90, "0.68"), 36)

    def test_every_model_has_its_target_margin(self):
        expected = {"mass_text": ("haiku", "primary", "deepseek_flash", "qwen4_fast", "sonar_web"),
                    "flagship_text": ("sonnet56", "fable52", "opus56", "gpt4o", "astra", "sol62", "gemini4", "r1", "qwen4_max", "sonar_pro_web"),
                    "image": ("flux", "gemini_image", "seedream", "flux_dev", "flux31", "flux31_fast", "gpt_image26", "kling_image", "grok_image"),
                    "image_pro": ("banana3", "seedream55", "gpt_image"), "image_value": ("banana_pro",),
                    "video": ("veo", "veo31_fast", "veo31", "wan", "wan3", "seedance", "seedance_flash", "hailuo", "kling_5", "kling4_5",
                              "runway45", "grok_video15", "grok_video_lite"),
                    "music": ("suno", "ace_step", "minimax_music"), "voice": ("voice_tts", "voice_clone")}
        for category, keys in expected.items():
            for key in keys:
                self.assertEqual(mc.ALL[key].category, category, key)
        self.assertEqual({c: float(m) for c, m in pricing.MARGINS.items()},
                         {"mass_text": .78, "flagship_text": .75, "image": .63, "image_pro": .68, "image_value": .38, "video": .48, "music": .68, "voice": .68, "vmodel_micro": .89, "vmodel_heavy": .73})
        for key in expected["video"]:
            self.assertTrue(mc.ALL[key].paid_only, key)

    def test_nano_banana_pro_never_sells_below_documented_provider_cost(self):
        spec = mc.ALL["banana_pro"]
        self.assertEqual((spec.fallback_usd, spec.reserve_usd), (Decimal("0.134"), None))
        self.assertFalse(mc.ALL["gemini4"].bonus_ok)
        self.assertTrue(mc.ALL["gemini4"].paid_only)

    def test_image_fallback_prices_land_in_the_target_corridors(self):
        for key in ("flux", "seedream", "gemini_image", "flux_dev", "flux31", "gpt_image26", "kling_image"):
            spec = mc.ALL[key]
            self.assertTrue(75 <= pricing.fixed_price(spec.fallback_usd, 85, spec.category) <= 110, key)
        for key in ("banana3", "gpt_image", "seedream55"):
            spec = mc.ALL[key]
            self.assertTrue(100 <= pricing.fixed_price(spec.fallback_usd, 85, spec.category) <= 200, key)

    def test_welcome_bonus_and_packages(self):
        from payments import PACKAGES
        self.assertEqual(database.WELCOME_BONUS, 250)
        with mock.patch.object(cbr_rate, "last_known", return_value=Decimal("83.7233")):   # Stars = ceil(RUB / (0.013 x CBR))
            self.assertEqual([(p.credits, p.rub, p.stars) for p in PACKAGES.values()],
                             [(1000, 100, 92), (2500, 250, 230), (5000, 500, 460), (10000, 1000, 919), (25000, 2500, 2297)])


class ParserTests(unittest.TestCase):
    def test_openrouter_keeps_prompt_completion_image(self):
        out = pp.parse_openrouter({"data": [{"id": "a/b", "pricing": {"prompt": "0.000001", "completion": "0.000002", "image": "0.04", "request": "1"}}, {"nope": 1}]})
        self.assertEqual(out, {"a/b": {"prompt": "0.000001", "completion": "0.000002", "image": "0.04"}})

    def test_fal_rows_need_usd_and_a_sane_price(self):
        self.assertEqual(pp.parse_fal(FAL), {"fal-ai/flux/dev": {"unit_price": "0.05", "unit": "image"},
                                             "kling/v4/text-to-video": {"unit_price": "0.2", "unit": "second"}})

    def test_kie_pricing_page_and_task_credits(self):
        out = pp.parse_kie_pricing(KIE_PAGE)
        self.assertEqual({k: Decimal(v) for k, v in out.items()}, {"suno v5": Decimal("0.060"), "veo 3": Decimal("0.200")})  # cheapest SKU x $0.005
        self.assertEqual(pp.kie_task_usd({"creditsConsumed": 20}), Decimal("0.100"))
        self.assertIsNone(pp.kie_task_usd({"state": "success"}))
        self.assertIsNone(pp.kie_task_usd(None))

    def test_live_usd_per_slot(self):
        snap = {"fal": pp.parse_fal(FAL), "kie": {"suno v5": "0.06"}, "openrouter": {"openai/gpt-image-2": {"image": "0.07"}}}
        self.assertEqual(pp.live_flat_usd(mc.ALL["flux_dev"], snap), Decimal("0.05"))
        self.assertEqual(pp.live_flat_usd(mc.ALL["kling4_5"], snap), Decimal("1.0"))     # $0.2 per second x 5 s
        self.assertIsNone(pp.live_flat_usd(mc.ALL["suno"], snap))   # Suno is a flat $0.06 per generation: a Kie "from" row never reprices it
        self.assertIsNone(pp.live_flat_usd(mc.ALL["suno"], {"kie": {"suno v5": "0.002"}}))
        self.assertEqual(pp.live_flat_usd(mc.ALL["gpt_image"], snap), Decimal("0.07"))
        self.assertIsNone(pp.live_flat_usd(mc.ALL["flux31"], snap))


# Real kie.ai layouts (react-aria table on /pricing: `Our Price (USD)` cells and `from $X per image` cells; a per-8s comparison on /v3-api-pricing)
KIE_REAL = (
    "<table><tr><th>Model &amp; Modality</th><th>Credits / Gen</th><th>Our Price (USD)</th><th>Official / Fal Price (USD)</th><th>DISCOUNT</th></tr>"
    "<tr><td>kling 4.5 preview, text-to-video, 480P video Kling</td><td>8.8 per second</td><td>$0.044</td><td>$0.049</td><td>- 10.2 %</td></tr>"
    "<tr><td>Seed3D 3.0, Image to 3D, low geometry 3D ByteDance</td><td>82.08 per model</td><td>$0.4104</td><td>$0.456</td><td>- 10.0 %</td></tr>"
    "<tr><td>Seed3D 3.0, Image to 3D, low geometry 3D ByteDance</td><td>90.72 per model</td><td>$0.4536</td><td>$0.504</td><td>- 10.0 %</td></tr>"
    "<tr><td>Black Forest Labs Flux 2 Flex</td><td>from $0.07 per image</td><td>from 14 per image</td><td>4</td></tr>"
    "<tr><td>Gemini 3.1 Flash TTS</td><td>from $0.7 per million tokens</td><td>from 140 per million tokens</td><td>2</td></tr>"
    "<tr><td>Kie.ai (Veo 3 Fast)</td><td>$0.40</td><td>$0.05</td><td>Yes</td></tr><tr><td></td></tr></table>")


class SunoFlatPriceTests(unittest.IsolatedAsyncioTestCase):
    async def test_suno_is_priced_from_flat_usd_not_from_a_kie_from_row(self):
        with mock.patch.dict(pp._memory, {"snap": {"kie": {"suno v5": "0.002"}}}):
            q = await mc.quote(mc.ALL["suno"], catalog={}, cbr=Decimal(93), media={})
        self.assertEqual(q.credits, pricing.fixed_price(Decimal("0.06"), Decimal(93), "music"))   # 68% music margin, 219 coins at 93 RUB/USD
        self.assertGreater(q.credits, 150)


class KieParserTests(unittest.IsolatedAsyncioTestCase):
    def test_real_layouts_are_parsed_and_unit_unsafe_rows_skipped(self):
        out = {k: Decimal(v) for k, v in pp.parse_kie_pricing(KIE_REAL).items()}
        self.assertEqual(out["seed3d 3.0, image to 3d, low geometry 3d bytedance"], Decimal("0.4104"))   # cheapest SKU of one name
        self.assertEqual(out["black forest labs flux 2 flex"], Decimal("0.07"))
        self.assertEqual(out["kie.ai (veo 3 fast)"], Decimal("0.40"))
        self.assertNotIn("kling 4.5 preview, text-to-video, 480p video kling", out)   # $/second is not a per-generation USD
        self.assertNotIn("gemini 3.1 flash tts", out)                                  # $/million tokens neither
        self.assertNotIn("model & modality", out)                                      # header row

    async def test_zero_parsed_rows_surface_in_errors_not_as_a_healthy_empty_list(self):
        class Reply:
            status = 200

            async def text(self):
                return "<html><body><table><tr><td>layout changed</td></tr></table></body></html>"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Session(Reply):
            def get(self, *a, **k):
                return Reply()
        with mock.patch.object(pp, "_session", return_value=Session()), mock.patch.object(pp, "proxy_url", return_value=None):
            with self.assertRaisesRegex(ValueError, "0 rows parsed"):
                await pp._fetch_kie()
        pp._memory["snap"] = None
        with mock.patch.object(pp, "_client", return_value=None), mock.patch.object(pp, "_fetch_openrouter", mock.AsyncMock(return_value={"a": {}})), \
                mock.patch.object(pp, "_fetch_fal", mock.AsyncMock(return_value={})), \
                mock.patch.object(pp, "_fetch_kie", mock.AsyncMock(side_effect=ValueError("Kie.ai pricing: 0 rows parsed"))), \
                mock.patch.object(cbr_rate, "get_usd_rub", mock.AsyncMock(return_value=Decimal("90"))):
            snap = await pp.fetch_live_provider_prices()
        self.assertIn("kie: ValueError", snap["errors"])


VEO_PAGE = """<table>
<tr><th>Model</th><th>Resolution</th><th>Duration</th><th>Audio</th><th>Price</th></tr>
<tr><td>Veo 3.1</td><td>720p</td><td>4s</td><td>No audio</td><td>$0.0250</td></tr>
<tr><td>Veo 3.1</td><td>720p</td><td>4s</td><td>With audio</td><td>$0.40</td></tr>
<tr><td>Veo 3.1</td><td>1080p</td><td>8s</td><td>With audio</td><td>$1.20</td></tr>
<tr><td>Veo 3.1 Fast</td><td>720p</td><td>4s</td><td>With audio</td><td>$0.10</td></tr>
</table>"""


class KieTierTests(unittest.TestCase):
    def spec(self, **kw):
        base = mc.ALL["veo31"]
        import dataclasses
        return dataclasses.replace(base, **kw)

    def test_rows_are_keyed_by_name_resolution_duration_and_audio(self):
        got = pp.parse_kie_pricing(VEO_PAGE)
        self.assertEqual(got["veo 3.1 | 720p | 4s | no audio"], "0.0250")
        self.assertEqual(got["veo 3.1 | 720p | 4s | with audio"], "0.40")
        self.assertEqual(got["veo 3.1 | 1080p | 8s | with audio"], "1.20")
        self.assertEqual(got["veo 3.1 fast | 720p | 4s | with audio"], "0.10")

    def test_exact_tier_wins_and_the_cheap_silent_sku_is_never_taken_for_audio(self):
        kie = pp.parse_kie_pricing(VEO_PAGE)
        self.assertEqual(pp.kie_row(self.spec(resolution="720p", duration=4, audio=True), kie)[1], Decimal("0.40"))
        self.assertEqual(pp.kie_row(self.spec(resolution="720p", duration=4, audio=False), kie)[1], Decimal("0.0250"))
        self.assertEqual(pp.kie_row(self.spec(resolution="1080p", duration=8, audio=True), kie)[1], Decimal("1.20"))

    def test_missing_tier_gives_none_not_the_cheapest_unrelated_tier(self):
        kie = pp.parse_kie_pricing(VEO_PAGE)
        self.assertEqual(pp.kie_row(self.spec(resolution="1080p", duration=4, audio=True), kie), (None, None))
        self.assertEqual(pp.kie_row(self.spec(resolution="720p", duration=6, audio=True), kie), (None, None))

    def test_fast_and_lite_variants_never_take_the_base_model_row(self):
        kie = {"veo 3.1 | 720p | 4s | with audio": "0.40"}
        fast = self.spec(key="veo31_fast", title="Veo 3.1 Fast", resolution="720p", duration=4, audio=True)
        self.assertEqual(pp.kie_row(fast, kie), (None, None))

    def test_cyrillic_s_is_seconds(self):
        spec = self.spec(resolution="720p", duration=4, audio=True)
        self.assertFalse(pp.kie_tier_ok("veo 3.1 720p 8с", spec))
        self.assertTrue(pp.kie_tier_ok("veo 3.1 720p 4с", spec))
        got = pp.parse_kie_pricing("<table><tr><td>Veo 3.1</td><td>720p</td><td>4с</td><td>$0.40</td></tr></table>")
        self.assertIn("veo 3.1 | 720p | 4s", got)


class FalResilienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        pp._fal_dead.clear()
        pp._memory.pop("fal_issues", None)
        for patcher in (mock.patch.dict(os.environ, {"FAL_KEY": "k"}), mock.patch.object(pp.asyncio, "sleep", mock.AsyncMock())):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def session(handler):
        calls = []

        class Resp:
            def __init__(self, status, body, headers=None):
                self.status, self.body, self.headers = status, body, headers or {}

            async def text(self):
                return self.body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Sess:
            def get(self, url, params=None, **kw):
                ids = [v for k, v in params if k == "endpoint_id"]
                calls.append(ids)
                return Resp(*handler(ids))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False
        return Sess(), calls

    @staticmethod
    def rows(ids):
        return json.dumps({"prices": [{"endpoint_id": i, "unit_price": 0.05, "unit": "image", "currency": "USD"} for i in ids]})

    async def test_404_id_is_isolated_cached_for_6h_and_not_asked_again(self):
        def handler(ids):
            return (404, "") if "fal-ai/gone" in ids else (200, self.rows(ids))
        sess, calls = self.session(handler)
        with mock.patch.object(pp, "_session", return_value=sess):
            out = await pp._fetch_fal(["fal-ai/a", "fal-ai/gone", "fal-ai/b"])
            self.assertEqual(sorted(out), ["fal-ai/a", "fal-ai/b"])
            self.assertEqual(pp._memory["fal_issues"], [])
            first = len(calls)
            await pp._fetch_fal(["fal-ai/a", "fal-ai/gone", "fal-ai/b"])
        self.assertTrue(all("fal-ai/gone" not in c for c in calls[first:]))
        with mock.patch.object(pp.time, "time", return_value=pp._fal_dead["fal-ai/gone"] + pp.FAL_DEAD_TTL + 1):
            self.assertFalse(pp._fal_is_dead("fal-ai/gone"))

    async def test_429_is_retried_with_backoff_then_succeeds(self):
        state = {"n": 0}

        def handler(ids):
            state["n"] += 1
            return (429, "") if state["n"] < 3 else (200, self.rows(ids))
        sess, calls = self.session(handler)
        with mock.patch.object(pp, "_session", return_value=sess):
            out = await pp._fetch_fal(["fal-ai/a"])
        self.assertEqual(list(out), ["fal-ai/a"])
        self.assertEqual(len(calls), 3)
        self.assertEqual([c.args[0] for c in pp.asyncio.sleep.await_args_list], [1.0, 2.0])

    async def test_persistent_429_keeps_already_fetched_prices_and_reports(self):
        def handler(ids):
            return (200, self.rows(ids)) if "fal-ai/m0" in ids else (429, "")
        sess, calls = self.session(handler)
        with mock.patch.object(pp, "_session", return_value=sess):
            out = await pp._fetch_fal([f"fal-ai/m{i}" for i in range(120)])
        self.assertEqual(len(out), 50)
        self.assertTrue(pp._memory["fal_issues"] and "частично" in pp._memory["fal_issues"][0])

    async def test_401_stops_at_once_with_a_clear_message(self):
        sess, calls = self.session(lambda ids: (401, ""))
        with mock.patch.object(pp, "_session", return_value=sess):
            out = await pp._fetch_fal([f"fal-ai/m{i}" for i in range(120)])
        self.assertEqual((out, len(calls)), ({}, 1))
        self.assertIn("FAL_KEY", pp._memory["fal_issues"][0])
        self.assertIn("401", pp._memory["fal_issues"][0])

    async def test_partial_fetch_merges_with_last_known_and_lists_the_issue(self):
        pp._memory["snap"] = {"fal": {"old": {"unit_price": "1", "unit": "image"}}, "openrouter": {}, "kie": {}}

        async def partial(_):
            pp._memory["fal_issues"] = ["fal: ограничение или сбой (HTTP 429), цены обновлены частично"]
            return {"new": {"unit_price": "2", "unit": "image"}}
        with mock.patch.object(pp, "_client", return_value=None), \
             mock.patch.object(pp, "_fetch_openrouter", mock.AsyncMock(return_value={"a/b": {"prompt": "1"}})), \
             mock.patch.object(pp, "_fetch_fal", partial), mock.patch.object(pp, "_fetch_kie", mock.AsyncMock(return_value={"suno": "0.06"})), \
             mock.patch.object(cbr_rate, "refresh_usd_rub", mock.AsyncMock(return_value=Decimal("90"))):
            snap = await pp.fetch_live_provider_prices(force=True)
        self.assertEqual(sorted(snap["fal"]), ["new", "old"])
        self.assertIn("fal: ограничение или сбой (HTTP 429), цены обновлены частично", snap["errors"])

    def test_bare_kling_id_is_never_asked(self):
        ids = pp.fal_endpoints()
        self.assertNotIn("fal-ai/kling-video/v2.1/standard", ids)
        self.assertIn("fal-ai/kling-video/v2.1/standard/text-to-video", ids)


class OpenRouterImageEndpointTests(unittest.TestCase):
    """/api/v1/images/models/<id>/endpoints is the official image price list: per-image rates as is, Gemini per-token rates x 1,120 tokens."""

    def ep(self, *prices):
        return {"data": {"endpoints": [{"provider_name": "P", "pricing": list(prices)}]}}

    def test_gemini_token_rate_becomes_the_price_of_one_1k_image(self):
        payload = self.ep({"billable": "output_image", "unit": "token", "cost_usd": 3e-05})
        self.assertEqual(pp.endpoint_image_usd(payload, "google/gemini-3.1-flash-lite-image"), Decimal("0.0336"))   # the $0.0336 OpenRouter billed
        pro = self.ep({"billable": "input_image", "unit": "token", "cost_usd": 2e-06}, {"billable": "output_image", "unit": "token", "cost_usd": 0.00012})
        self.assertEqual(pp.endpoint_image_usd(pro, "google/gemini-3-pro-image"), Decimal("0.1344"))

    def test_per_image_rate_is_used_as_is(self):
        self.assertEqual(pp.endpoint_image_usd(self.ep({"billable": "output_image", "unit": "image", "cost_usd": 0.018}), "bytedance-seed/seedream-5-0-flash"), Decimal("0.018"))

    def test_unknowable_prices_stay_with_the_catalog(self):
        variants = self.ep({"billable": "output_image", "unit": "image", "cost_usd": 0.04, "variant": "low_1k"})
        self.assertIsNone(pp.endpoint_image_usd(variants, "x-ai/grok-imagine-image-2.0"))   # a priced quality / resolution variant
        self.assertIsNone(pp.endpoint_image_usd(self.ep({"billable": "output_image", "unit": "token", "cost_usd": 3e-05}), "openai/gpt-image-2"))   # token count unknown
        for bad in (None, {}, {"data": []}, {"data": {"endpoints": [{"pricing": [{"billable": "output_image", "unit": "image", "cost_usd": "x"}]}]}}):
            self.assertIsNone(pp.endpoint_image_usd(bad, "google/gemini-x"))

    def test_live_match_prefers_the_endpoint_price(self):
        spec = mc.ALL["flux"]
        snap = {"openrouter": {spec.model: {"image": "0.000002", "image_usd": "0.0336"}}, "fal": {}, "kie": {}}
        self.assertEqual(pp.live_match(spec, snap)["usd"], Decimal("0.0336"))
        self.assertEqual(spec.fallback_usd, Decimal("0.0336"))   # the catalog agrees with the live list


class LiveGuardTests(unittest.TestCase):
    def tearDown(self):
        pp._memory["observed"].clear()

    def test_openrouter_per_image_token_rate_uses_the_safe_fallback_but_is_live_matched(self):
        spec = mc.ALL["gemini_image"]
        for tiny in ("3e-07", "0.000002", "0.0049"):
            snap = {"openrouter": {spec.model: {"image": tiny}}, "fal": {}, "kie": {}}
            match = pp.live_match(spec, snap)
            self.assertTrue(match["matched"], tiny)                   # listed by OpenRouter: «API Live (OpenRouter)», not «slug не найден»
            self.assertEqual(match["usd"], spec.fallback_usd, tiny)   # the per-token figure never becomes the image price
        self.assertFalse(pp.live_match(spec, {"openrouter": {}})["matched"])
        self.assertEqual(pp.live_match(spec, {"openrouter": {spec.model: {"image": "0.04"}}})["usd"], Decimal("0.04"))
        self.assertEqual(pp.live_match(spec, {"openrouter": {spec.model: {"image": "0.005"}}})["usd"], Decimal("0.005"))

    def test_openrouter_slug_matching_handles_version_suffixes_only(self):
        table = {"google/gemini-3-pro-image-preview": {"image": "0.134"}, "deepseek/deepseek-r1-distill-llama-70b": {"prompt": "1"},
                 "qwen/qwen3-235b-a22b-2507": {"prompt": "0.1"}, "deepseek/deepseek-r1": {"prompt": "2"}}
        self.assertEqual(pp.openrouter_row(table, "google/gemini-3-pro-image")[0], "google/gemini-3-pro-image-preview")
        self.assertEqual(pp.openrouter_row(table, "qwen/qwen3-235b-a22b")[0], "qwen/qwen3-235b-a22b-2507")
        self.assertEqual(pp.openrouter_row(table, "deepseek/deepseek-r1")[0], "deepseek/deepseek-r1")
        self.assertEqual(pp.openrouter_row({"deepseek/deepseek-r1-distill-llama-70b": {}}, "deepseek/deepseek-r1"), (None, None))

    def test_openrouter_video_rate_is_scaled_to_the_slot_duration_and_falls_back_safely(self):
        payload = {"data": [{"id": "alibaba/happywan", "pricing_skus": {"duration_seconds_480p": "0.05", "duration_seconds_1080p": "0.20"}}, {"id": "x/odd", "pricing_skus": {"tokens": "1"}}]}
        parsed = pp.parse_openrouter_videos(payload)
        self.assertEqual(Decimal(parsed["alibaba/happywan"]["second"]), Decimal("0.20"))   # legacy most-expensive-tier figure, no longer used for pricing
        self.assertEqual(parsed["x/odd"], {})
        snap = {"openrouter": parsed}
        self.assertEqual(pp.live_match(mc.ALL["wan"], snap)["usd"], Decimal("0.25"))        # 5 s slot
        self.assertEqual(pp.live_match(mc.ALL["wan_10"], snap)["usd"], Decimal("0.50"))     # 10 s slot
        odd = pp.live_match(mc.ALL["seedance"], {"openrouter": {"bytedance/seedance-2.5": {}}})
        self.assertEqual((odd["matched"], odd["usd"]), (False, None))                      # no rate fields: the catalog fallback stays

    def test_openrouter_models_are_never_relabelled_as_kie_and_fal_slugs_are_fal(self):
        with mock.patch.dict("os.environ", {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"wan": "wan/x", "flux31": "k/f"}'}):
            self.assertEqual(pp.primary_provider(mc.ALL["wan"]), "openrouter")
            self.assertEqual(pp.primary_provider(mc.ALL["flux31"]), "kie")
            self.assertEqual(pp.primary_provider(mc.ALL["kling4_5"]), "fal")
        for key in ("flux31", "seedream55", "kling4_5", "kling4_10", "flux_dev"):
            self.assertTrue(mc.is_fal_model(mc.ALL[key]) and mc.is_fal_model(mc.ALL[key].model), key)
        self.assertFalse(mc.is_fal_model("alibaba/happywan"))

    def test_observed_kie_price_is_keyed_by_slot_so_5s_and_10s_never_overwrite_each_other(self):
        env = {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"kling_5": "kling/v2", "kling_10": "kling/v2"}'}   # ONE Kie model id, two slots
        with mock.patch.dict(os.environ, env, clear=True):
            five, ten = mc.ALL["kling_5"], mc.ALL["kling_10"]
            snap = {"fal": {}, "kie": {}, "openrouter": {}}
            pp.record_kie_usd("kling_5", Decimal("0.25"))
            self.assertEqual(pp.live_match(five, snap)["usd"], Decimal("0.25"))
            self.assertFalse(pp.live_match(ten, snap)["matched"])           # the 10 s variant is NOT priced at the 5 s task cost
            pp.record_kie_usd("kling_10", Decimal("0.5"))
            self.assertEqual((pp.live_match(five, snap)["usd"], pp.live_match(ten, snap)["usd"]), (Decimal("0.25"), Decimal("0.5")))


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        pp._memory["snap"] = None
        for patcher in (mock.patch.object(pp, "_client", return_value=None), mock.patch.dict(os.environ, {"FAL_KEY": "k"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_snapshot_collects_all_providers_and_cbr(self):
        with mock.patch.object(pp, "_fetch_openrouter", mock.AsyncMock(return_value={"a/b": {"prompt": "1"}})), \
             mock.patch.object(pp, "_fetch_fal", mock.AsyncMock(return_value={"x": {"unit_price": "1", "unit": "image"}})), \
             mock.patch.object(pp, "_fetch_kie", mock.AsyncMock(return_value={"suno": "0.06"})), \
             mock.patch.object(cbr_rate, "refresh_usd_rub", mock.AsyncMock(return_value=Decimal("91.5"))):
            snap = await pp.fetch_live_provider_prices(force=True)
        self.assertEqual((snap["cbr_usd"], snap["errors"], sorted(snap["kie"])), ("91.5", [], ["suno"]))
        self.assertTrue(snap["synced_at"] > 0)

    async def test_failed_provider_keeps_last_known_values(self):
        pp._memory["snap"] = {"openrouter": {"old": {}}, "fal": {"old": {}}, "kie": {"old": "1"}}
        with mock.patch.object(pp, "_fetch_openrouter", mock.AsyncMock(side_effect=OSError)), \
             mock.patch.object(pp, "_fetch_fal", mock.AsyncMock(return_value={})), \
             mock.patch.object(pp, "_fetch_kie", mock.AsyncMock(side_effect=ValueError)), \
             mock.patch.object(cbr_rate, "refresh_usd_rub", mock.AsyncMock(return_value=Decimal("90"))):
            snap = await pp.fetch_live_provider_prices(force=True)
        self.assertEqual((snap["openrouter"], snap["kie"], snap["fal"]), ({"old": {}}, {"old": "1"}, {"old": {}}))
        self.assertEqual(snap["errors"], ["openrouter: OSError", "kie: ValueError"])

    async def test_fal_requests_are_chunked_by_50_and_keyed(self):
        calls = []

        class Resp:
            status = 200

            async def text(self):
                return json.dumps({"prices": []})

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Sess:
            def get(self, url, params=None, headers=None, **kw):
                calls.append((url, len(params), headers))
                return Resp()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False
        with mock.patch.object(pp, "_session", return_value=Sess()):
            await pp._fetch_fal([f"fal-ai/m{i}" for i in range(120)])
        self.assertEqual([c[1] for c in calls], [50, 50, 20])
        self.assertTrue(all(c[0] == pp.FAL_PRICING_URL and c[2] == {"Authorization": "Key k"} for c in calls))

    async def test_live_fal_tariff_moves_the_catalog_price_up_and_down(self):
        spec = mc.ALL["flux_dev"]
        with mock.patch.dict(os.environ, {"FAL_KEY": "k"}):
            pp._memory["snap"] = {"fal": {spec.model: {"unit_price": "0.01", "unit": "image"}}}
            low = await mc.quote(spec, {}, Decimal(90), {})
            pp._memory["snap"] = {"fal": {spec.model: {"unit_price": "0.09", "unit": "image"}}}
            high = await mc.quote(spec, {}, Decimal(90), {})
        self.assertEqual(low.api_usd, Decimal("0.01"))   # a cheaper live tariff lowers the price too
        self.assertEqual(high.api_usd, Decimal("0.09"))
        self.assertGreater(high.credits, low.credits)


class AdminPricingTests(AdminTrendCase):
    SNAP = {"cbr_usd": "90", "synced_at": 1765000000, "errors": [], "fal": {"fal-ai/flux/dev": {"unit_price": "0.09", "unit": "image"}},
            "openrouter": {}, "kie": {}}

    async def test_admin_only_and_csrf_checked(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5
            self.assertEqual((await self.client.get("/api/admin/pricing")).status, 404)
            self.assertEqual((await self.client.post("/api/admin/pricing/sync", json={}, headers=await self.hdr_csrf())).status, 404)
            self.db.tg[self.uid] = 777
            self.assertEqual((await self.client.post("/api/admin/pricing/sync", json={}, headers=self.hdr())).status, 403)  # no CSRF token

    async def test_sync_recalculates_and_flags_price_drift(self):
        fetch = mock.AsyncMock(return_value=self.SNAP)
        with mock.patch.dict(os.environ, ADMIN), mock.patch.object(pp, "fetch_live_provider_prices", fetch), \
             mock.patch("web_admin.openrouter_pricing.get_catalog", mock.AsyncMock(return_value={})), \
             mock.patch("web_admin.openrouter_pricing.get_media_catalog", mock.AsyncMock(return_value={})):
            self.db.tg[self.uid] = 777
            r = await self.client.post("/api/admin/pricing/sync", json={}, headers=await self.hdr_csrf())
            body = await r.json()
        self.assertEqual(r.status, 200)
        fetch.assert_awaited_once_with(force=True)
        self.assertEqual((body["cbr_usd"], body["credit_rub"], body["synced_at"]), (90.0, 0.1, 1765000000))
        row = next(x for x in body["rows"] if x["key"] == "flux_dev")
        self.assertEqual((row["db_usd"], row["live_usd"]), (0.03, 0.09))
        self.assertGreater(row["live_credits"], row["db_credits"])
        self.assertTrue(row["drift"] and row["drift_pct"] > 100)
        flat = next(x for x in body["rows"] if x["key"] == "flux31")
        self.assertEqual((flat["live_usd"], flat["drift"]), (None, False))


class ProviderSwitchTests(AdminTrendCase):
    SNAP = {"cbr_usd": "90", "synced_at": 1765000000, "errors": [], "openrouter": {}, "kie": {"kling 2.1": "0.30"},
            "fal": {"fal-ai/kling-video/v2.1/standard/text-to-video": {"unit_price": "0.05", "unit": "second"}}}
    ENV = {**ADMIN, "FAL_KEY": "f", "KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"kling_5": "kling/v2"}'}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.set_setting = mock.AsyncMock()
        self.db.tg[self.uid] = 777
        for patcher in (mock.patch.dict(os.environ, self.ENV), mock.patch.object(pp, "fetch_live_provider_prices", mock.AsyncMock(return_value=self.SNAP)),
                        mock.patch("web_admin.openrouter_pricing.get_catalog", mock.AsyncMock(return_value={})),
                        mock.patch("web_admin.openrouter_pricing.get_media_catalog", mock.AsyncMock(return_value={}))):
            patcher.start()
            self.addCleanup(patcher.stop)
        pp._memory["snap"] = self.SNAP
        pp.set_overrides({})
        pp.set_pins({})
        self.addCleanup(lambda: (pp.set_overrides({}), pp.set_pins({}), pp._memory.update(snap=None)))

    async def post(self, body, key="kling_5", csrf=True):
        return await self.client.post(f"/api/admin/models/{key}/provider", json=body, headers=await self.hdr_csrf() if csrf else self.hdr())

    def credits(self, usd):
        return pricing.fixed_price(Decimal(usd), Decimal(90), "video")

    async def test_rows_list_every_mapped_provider_and_mark_missing_key_or_route(self):
        spec = mc.ALL["kling_5"]
        opts = {o["id"]: o for o in pp.provider_options(spec)}
        self.assertTrue(opts["kie"]["selectable"] and opts["fal"]["selectable"])
        with mock.patch.dict(os.environ, {"FAL_KEY": ""}):
            self.assertEqual(({o["id"]: o["note"] for o in pp.provider_options(spec)}), {"fal": "нет ключа", "kie": ""})
        with mock.patch.dict(os.environ, {"KIE_MEDIA_MODELS": "{}"}):
            self.assertEqual({o["id"]: o["note"] for o in pp.provider_options(spec)}["kie"], "нет роута")
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "", "SUNO_API_KEY": ""}):
            self.assertEqual({o["id"]: o["note"] for o in pp.provider_options(spec)}["kie"], "нет ключа")
        flux = pp.provider_options(mc.ALL["flux_dev"])
        self.assertTrue(flux and flux[0]["id"] == "fal")   # a single-provider row still lists its provider
        r = await self.client.get("/api/admin/pricing", headers=self.hdr())
        row = next(x for x in (await r.json())["rows"] if x["key"] == "kling_5")
        self.assertEqual({o["id"] for o in row["providers"]}, {"fal", "kie"})

    async def test_preview_shows_both_prices_and_changes_nothing(self):
        r = await self.post({"provider": "fal", "preview": True})
        body = await r.json()
        self.assertEqual(r.status, 200)
        self.assertEqual((body["preview"]["current_credits"], body["preview"]["new_credits"]), (self.credits("0.30"), self.credits("0.25")))
        self.assertTrue(body["preview"]["recalc_allowed"] and body["preview"]["keep_allowed"])
        self.db.set_setting.assert_not_awaited()
        self.assertIsNone(pp.provider_override("kling_5"))

    async def test_recalc_follows_the_new_provider_and_clears_a_pin(self):
        pp.set_pins({"kling_5": 99999})
        r = await self.post({"provider": "fal", "price_mode": "recalc"})
        self.assertEqual(r.status, 200)
        self.assertEqual((pp.provider_override("kling_5"), pp.price_pin("kling_5")), ("fal", None))
        self.assertEqual((await mc.quote(mc.ALL["kling_5"], {}, Decimal(90), {})).credits, self.credits("0.25"))

    async def test_keep_pins_the_current_coin_price_as_a_floor(self):
        r = await self.post({"provider": "fal", "price_mode": "keep"})
        self.assertEqual(r.status, 200)
        self.assertEqual(pp.price_pin("kling_5"), self.credits("0.30"))
        self.assertEqual((await mc.quote(mc.ALL["kling_5"], {}, Decimal(90), {})).credits, self.credits("0.30"))   # cheaper provider, same user price
        pp._memory["snap"] = {**self.SNAP, "fal": {"fal-ai/kling-video/v2.1/standard/text-to-video": {"unit_price": "0.20", "unit": "second"}}}
        self.assertEqual((await mc.quote(mc.ALL["kling_5"], {}, Decimal(90), {})).credits, self.credits("1.00"))   # a pin never undercuts the live price

    async def test_keep_is_refused_when_it_would_sell_below_the_target_margin(self):
        pp.set_overrides({"kling_5": "fal"})   # current price follows fal $0.25, kie costs $0.30
        r = await self.post({"provider": "kie", "price_mode": "keep"})
        self.assertEqual(r.status, 409)
        self.assertIsNone(pp.price_pin("kling_5"))
        self.assertEqual((await self.post({"provider": "kie", "price_mode": "recalc"})).status, 200)

    async def test_recalc_is_refused_without_a_live_price_but_keep_still_works(self):
        pp._memory["snap"] = {**self.SNAP, "fal": {}}
        snap = {**self.SNAP, "fal": {}}
        with mock.patch.object(pp, "fetch_live_provider_prices", mock.AsyncMock(return_value=snap)):
            self.assertEqual((await self.post({"provider": "fal", "price_mode": "recalc"})).status, 409)
            self.assertEqual((await self.post({"provider": "fal", "price_mode": "keep"})).status, 200)

    async def test_unconfigured_unrouted_unknown_providers_and_bad_input_are_rejected(self):
        with mock.patch.dict(os.environ, {"FAL_KEY": ""}):
            r = await self.post({"provider": "fal", "price_mode": "recalc"})
            self.assertEqual(r.status, 409)
            self.assertIn("нет ключа", (await r.json())["error"])
        self.assertEqual((await self.post({"provider": "openrouter", "price_mode": "recalc"})).status, 409)   # mapped nowhere / no runtime route
        for bad in ({"provider": "nope"}, {"provider": "fal", "price_mode": "free"}, {}):
            self.assertEqual((await self.post(bad)).status, 400)
        self.assertEqual((await self.post({"provider": "fal"}, key="nope")).status, 400)
        self.assertEqual((await self.post({"provider": "openrouter"}, key="primary")).status, 400)   # text models cannot be switched
        self.assertIsNone(pp.provider_override("kling_5"))

    async def test_admin_only_and_csrf_checked(self):
        self.assertEqual((await self.post({"provider": "fal"}, csrf=False)).status, 403)
        self.db.tg[self.uid] = 5
        self.assertEqual((await self.post({"provider": "fal"})).status, 404)


class KieRoutesAdminTests(ProviderSwitchTests):
    """DB-stored Kie routes: per-slot id, bulk enable, validation, admin-only."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        import kie_client
        self.kc = kie_client
        kie_client.set_db_routes({})
        self.addCleanup(lambda: kie_client.set_db_routes({}))

    async def routes(self, body, csrf=True):
        return await self.client.post("/api/admin/pricing/kie-routes", json=body, headers=await self.hdr_csrf() if csrf else self.hdr())

    async def test_set_id_enables_the_kie_option_and_persists(self):
        spec = mc.ALL["kling_10"]
        with mock.patch.dict(os.environ, {"KIE_MEDIA_MODELS": ""}):
            self.assertEqual({o["id"]: o["note"] for o in pp.provider_options(spec)}["kie"], "нет роута")
            r = await self.routes({"key": "kling_10", "kie_id": "kling/v2-1"})
            self.assertEqual(r.status, 200)
            row = next(x for x in (await r.json())["rows"] if x["key"] == "kling_10")
            self.assertEqual(row["kie_id"], "kling/v2-1")
            self.assertTrue(next(o for o in row["providers"] if o["id"] == "kie")["selectable"])
            self.db.set_setting.assert_awaited_with(pp.KIE_ROUTES_SETTING, '{"kling_10":"kling/v2-1"}')
            r = await self.routes({"key": "kling_10", "kie_id": ""})   # empty id removes the route
            self.assertEqual(r.status, 200)
            self.assertIsNone(self.kc.media_route("kling_10"))

    async def test_enable_all_persists_known_routes_and_supplied_ids_only(self):
        r = await self.routes({"enable_all": True, "ids": {"kling_10": "kling/v2-1"}})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.kc.db_routes(), {"kling_5": "kling/v2", "kling_10": "kling/v2-1"})   # env route copied, nothing guessed
        with mock.patch.dict(os.environ, {"KIE_MEDIA_MODELS": ""}):
            self.assertEqual(self.kc.media_route("kling_5"), "kling/v2")   # now served from the DB

    async def test_bad_ids_keys_and_roles_are_rejected(self):
        for bad in ({"key": "kling_5", "kie_id": "bad id!"}, {"key": "nope", "kie_id": "a/b"}, {"key": "suno", "kie_id": "a/b"},
                    {"key": "primary", "kie_id": "a/b"}, {"key": "kling_5", "kie_id": 5}, {"enable_all": True, "ids": {"kling_5": "x y"}},
                    {"enable_all": True, "ids": {"primary": "a/b"}}, {"enable_all": True, "ids": []}, {}):
            self.assertEqual((await self.routes(bad)).status, 400, bad)
        self.assertEqual(self.kc.db_routes(), {})
        self.assertEqual((await self.routes({"enable_all": True}, csrf=False)).status, 403)
        self.db.tg[self.uid] = 5
        self.assertEqual((await self.routes({"enable_all": True})).status, 404)

    async def test_db_map_is_loaded_from_settings_and_ignores_garbage(self):
        self.db.get_settings = mock.AsyncMock(return_value={pp.KIE_ROUTES_SETTING: '{"kling_5":"a/b","x":"bad id"}'})
        await pp.load_kie_routes(self.db)
        self.assertEqual(self.kc.db_routes(), {"kling_5": "a/b"})
        self.db.get_settings = mock.AsyncMock(return_value={pp.KIE_ROUTES_SETTING: "not json"})
        await pp.load_kie_routes(self.db)
        self.assertEqual(self.kc.db_routes(), {"kling_5": "a/b"})   # a bad stored value never wipes working routes


if __name__ == "__main__":
    unittest.main()
