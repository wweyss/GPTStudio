"""Seedance 2.6 / 2.6 Flash: catalog slots, live-rate pricing, margin floor, reference-clip snapping (OpenRouter metadata of 2026-12-23)."""
import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import models_catalog as mc
import openrouter_pricing as op
import pricing
import ai_provider
from margin_watchdog import evaluate
from test_margin_watchdog import operation
from test_video_references import spec

FLAGSHIP, FLASH = "bytedance/seedance-2.6", "bytedance/seedance-2.6-flash"
SLOTS = {FLAGSHIP: ("720p", "1080p", "4K"), FLASH: ("720p", "1080p")}


def slots(model):
    return [s for s in mc.ALL.values() if s.model == model]


class Catalog(unittest.TestCase):
    def test_every_resolution_has_all_six_single_pass_durations(self):
        for model, resolutions in SLOTS.items():
            for res in resolutions:
                self.assertEqual(sorted(s.duration for s in slots(model) if s.resolution == res), [5, 10, 15, 20, 25, 30], (model, res))
            self.assertEqual({s.resolution for s in slots(model)}, set(resolutions))

    def test_single_pass_never_chained_and_2_5_untouched(self):
        for s in (*slots(FLAGSHIP), *slots(FLASH)):
            self.assertNotIn(s.group, mc.LONG_VIDEO_GROUPS)
            self.assertEqual(mc.video_units(s, None), 1)
            self.assertIsNone(mc.video_units(s, 60))
            self.assertTrue(s.audio and s.audio_toggle and s.is_new and {"ref_image", "ref_video", "ref_audio"} <= set(s.inputs), s.key)
        self.assertEqual(spec("seedance_720").fallback_usd, Decimal("1.16"))
        self.assertEqual(spec("seedance_flash").model, "bytedance/seedance-2.5-flash")

    def test_prices_follow_the_token_formula_and_grow_with_time_and_resolution(self):
        self.assertEqual(spec("seedance26_720p_5").fallback_usd, Decimal("1.27"))   # 0.0000117 x 1280x720 x 24 x 5 / 1024
        self.assertEqual(spec("seedance26flash_720p_5").fallback_usd, Decimal("0.51"))
        for model, resolutions in SLOTS.items():
            for res in resolutions:
                row = sorted((s for s in slots(model) if s.resolution == res), key=lambda s: s.duration)
                self.assertEqual([s.fallback_usd for s in row], sorted(s.fallback_usd for s in row))
        self.assertLess(spec("seedance26flash_1080p_5").fallback_usd, spec("seedance26_1080p_5").fallback_usd)

    def test_ratios_end_frame_and_reference_rate(self):
        for model in SLOTS:
            self.assertIn("16:9", ai_provider.VIDEO_NATIVE_RATIOS[model])
            self.assertIn(model, mc.END_FRAME_MODELS)
            self.assertEqual(mc.REF_MEDIA_RATES[model], Decimal("0.62"))


class LiveRates(unittest.TestCase):
    ROW = {"skus": {"video_tokens": "0.0000117", "video_tokens_1080p": "0.0000128", "video_tokens_4k": "0.0000052", "video_tokens_without_audio": "0.0000117",
                    "video_tokens_with_video_input": "0.000007", "video_tokens_4k_with_video_input": "0.0000032", "video_tokens_1080p_with_video_input": "0.0000077"}}

    def test_resolution_specific_token_rate_is_used(self):
        for res, rate, w, h in (("720p", "0.0000117", 1280, 720), ("1080p", "0.0000128", 1920, 1080), ("4K", "0.0000052", 3840, 2160)):
            usd, estimated = op.video_quote(self.ROW, 10, res, audio=True)
            self.assertEqual(usd, Decimal(rate) * Decimal(w * h * 24 * 10) / 1024, res)
            self.assertTrue(estimated)

    def test_input_video_skus_are_never_picked_as_output_price(self):
        usd, _ = op.video_quote(self.ROW, 5, "4K", audio=True)
        self.assertGreater(usd, Decimal("5"))


class Margin(unittest.TestCase):
    def test_every_slot_keeps_gross_margin_above_the_watchdog_floor(self):
        for s in (*slots(FLAGSHIP), *slots(FLASH)):
            credits = pricing.fixed_price(s.fallback_usd, Decimal(90), "video")
            row = evaluate(operation(credits_charged=credits, api_usd=s.fallback_usd), Decimal(90))
            self.assertGreaterEqual(row["gross_margin_pct"], 50, s.key)
            self.assertEqual(row["anomalies"], [], s.key)

    def test_reference_video_surcharge_is_bounded_by_the_input_rate(self):
        for key in ("seedance26_720p_10", "seedance26_4k_15", "seedance26flash_1080p_15"):
            s = spec(key)
            extra = mc.ref_video_usd(s, s.fallback_usd, 15)
            self.assertEqual(extra, s.fallback_usd / s.duration * Decimal("0.62") * 15)
            self.assertLess(extra, s.fallback_usd * 15 / s.duration)
        # real input / output token rates stay at or below the 0.62 we charge
        for inp, out in (("0.000007", "0.0000117"), ("0.0000077", "0.0000128"), ("0.0000032", "0.0000052"), ("0.0000028", "0.0000047"), ("0.0000025", "0.0000042")):
            self.assertLessEqual(Decimal(inp) / Decimal(out), Decimal("0.62"))


class Snap(unittest.TestCase):
    def test_slot_follows_reference_clip_for_every_tier(self):
        for key in ("seedance26_720p_5", "seedance26_1080p_5", "seedance26_4k_5", "seedance26flash_720p_5", "seedance26flash_1080p_5"):
            base = spec(key)
            for secs, want in ((3, 5), (5, 5), (7, 10), (12, 15), (17, 20), (21, 25), (26, 30), (40, 30)):
                got = mc.snap_slot(base, secs)
                self.assertEqual((got.duration, got.resolution, got.model, got.audio), (want, base.resolution, base.model, base.audio), (key, secs))

    def test_snap_never_crosses_models(self):
        self.assertEqual(mc.snap_slot(spec("seedance26_720p_5"), 17).model, FLAGSHIP)
        self.assertEqual(mc.snap_slot(spec("seedance_720"), 12).model, "bytedance/seedance-2.5")


if __name__ == "__main__":
    unittest.main()
