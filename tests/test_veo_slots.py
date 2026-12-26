import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import models_catalog as mc  # noqa: E402


class VeoSlotTests(unittest.TestCase):
    def test_native_slots_and_price_scale(self):
        for key in ("veo", "veo31_1080_m", "veo31_fast_1080_a", "veo_1080_m"):
            base = mc.ALL[key]
            for sec in (6, 8):
                clone = mc.ALL[f"{key}_{sec}"]
                self.assertEqual((clone.group, clone.resolution, clone.audio, clone.model), (base.group, base.resolution, base.audio, base.model))
                self.assertEqual(clone.duration, sec)
                self.assertEqual(clone.fallback_usd * 4, base.fallback_usd * sec)
                self.assertTrue(clone.web_only and not clone.legacy_media)

    def test_long_video_is_chained_from_eight_seconds(self):
        spec = mc.ALL["veo_8"]
        self.assertEqual(mc.stitch_slot(mc.ALL["veo"]).key, "veo_8")
        self.assertEqual([mc.video_units(spec, d) for d in (None, 8, 16, 24, 32)], [1, 1, 2, 3, 4])
        for bad in (10, 15, 20, 30, 60):   # the old 4 s-segment lengths are not offered on the 8 s slot (no overshoot)
            self.assertIsNone(mc.video_units(spec, bad))
        self.assertEqual([mc.video_units(mc.ALL["veo"], d) for d in (10, 20)], [3, 5])   # drafts / jobs queued before the 6 and 8 s slots keep working

    def test_other_models_unchanged(self):
        self.assertEqual([mc.video_units(mc.ALL["wan_10_720"], d) for d in (20, 30)], [2, 3])
        self.assertIsNone(mc.video_units(mc.ALL["wan_10_720"], 24))
        self.assertTrue(set(mc.VEO_STITCH) <= set(mc.VIDEO_DURATIONS))


if __name__ == "__main__":
    unittest.main()
