"""Seedance 2.0 Mini / Fast and HappyHorse 1.1 video slots (OpenRouter /api/v1/videos/models, checked 2027-01-01): prices, inputs, live match."""
import unittest
from decimal import Decimal

import ai_provider
import models_catalog as mc
import provider_prices as pp

SKUS = {
    "bytedance/seedance-2.0-mini": {"video_tokens": "0.0000035", "video_tokens_without_audio": "0.0000035", "video_tokens_with_video_input": "0.0000021"},
    "bytedance/seedance-2.0-fast": {"video_tokens": "0.0000056", "video_tokens_without_audio": "0.0000056", "video_tokens_with_video_input": "0.0000033"},
    "alibaba/happyhorse-1.1": {"duration_seconds_720p": "0.0988", "duration_seconds_1080p": "0.1278"},
}
PAYLOAD = {"data": [{"id": i, "pricing_skus": s, "supported_durations": [4, 5, 10, 15], "supported_resolutions": ["480p", "720p", "1080p"]} for i, s in SKUS.items()]}


def spec(key):
    return mc.ALL[key]


class VideoModelsJan2027Tests(unittest.TestCase):
    def test_prices_follow_the_openrouter_tariff(self):
        self.assertEqual(spec("seedance20mini_720p_5").fallback_usd, Decimal("0.38"))    # 0.0000035 x 1280x720 x 24 fps x 5 s / 1024
        self.assertEqual(spec("seedance20fast_720p_5").fallback_usd, Decimal("0.61"))
        self.assertEqual(spec("happyhorse_720p_10").fallback_usd, Decimal("0.99"))       # 0.0988 x 10 s, rounded up
        self.assertEqual(spec("happyhorse_1080p_5").fallback_usd, Decimal("0.64"))
        self.assertLess(spec("seedance20mini_720p_5").fallback_usd, spec("seedance_720").fallback_usd)   # the budget Seedance is cheaper than 2.5
        self.assertLess(spec("happyhorse_1080p_5").fallback_usd, spec("wan_1080").fallback_usd)          # and HappyHorse 1080p than HappyWan 4.0

    def test_every_slot_matches_its_live_tariff_within_two_percent(self):
        snap = {"openrouter": pp.parse_openrouter_videos(PAYLOAD), "fal": {}, "kie": {}}
        checked = 0
        for key, s in mc.ALL.items():
            if key.startswith(("seedance20", "happyhorse")):
                match = pp.live_match(s, snap)
                self.assertTrue(match["matched"], key)
                self.assertLess(abs(Decimal(match["usd"]) / s.fallback_usd - 1), Decimal("0.02"), key)
                checked += 1
        self.assertEqual(checked, 16)

    def test_inputs_and_limits(self):
        for key in ("seedance20mini_720p_5", "seedance20fast_480p_10"):
            self.assertIn("end_frame", spec(key).inputs)                                       # both frames are accepted
            self.assertEqual(mc.REF_MEDIA_RATES[spec(key).model], Decimal("0.62"))             # image / video / audio references, input video at 0.62 of the output rate
            self.assertIn("16:9", ai_provider.VIDEO_NATIVE_RATIOS[spec(key).model])
        self.assertEqual({s.duration for k, s in mc.ALL.items() if k.startswith("seedance20")}, {5, 10, 15})   # 2.0 stops at 15 s: no 20-30 s slots
        self.assertNotIn("end_frame", spec("happyhorse_720p_5").inputs)                        # HappyHorse takes the first frame only
        self.assertNotIn(spec("happyhorse_720p_5").model, mc.REF_MEDIA_RATES)
        self.assertIn("16:9", ai_provider.VIDEO_NATIVE_RATIOS["alibaba/happyhorse-1.1"])


if __name__ == "__main__":
    unittest.main()
