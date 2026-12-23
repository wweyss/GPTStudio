"""A reference clip decides the output slot: smallest duration >= the clip (same model / quality / sound)."""
import os
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import models_catalog as mc
from test_video_references import mp4, spec
from test_sprint6_jobs import JobCase


class SnapSlot(unittest.TestCase):
    def test_durations_follow_the_clip(self):
        for secs, want in ((3, 5), (5, 5), (7, 10), (10, 10), (12, 15), (15, 15), (40, 15)):
            self.assertEqual(mc.snap_slot(spec("seedance"), secs).duration, want, secs)

    def test_quality_and_sound_are_preserved(self):
        for res, key in (("720p", "seedance_720"), ("1080p", "seedance_1080")):
            got = mc.snap_slot(spec(key), 12)
            self.assertEqual((got.resolution, got.duration, got.audio, got.model), (res, 15, spec(key).audio, spec(key).model))
        self.assertEqual(mc.snap_slot(spec("seedance_15_1080"), 3).key, "seedance_1080")

    def test_no_clip_or_no_siblings_keeps_the_slot(self):
        s = spec("seedance")
        self.assertIs(mc.snap_slot(s, 0), s)
        self.assertIs(mc.snap_slot(s, None), s)
        self.assertIs(mc.snap_slot(spec("seedance_flash"), 12), spec("seedance_flash"))   # only a 5 s slot exists
        self.assertIs(mc.snap_slot(spec("kling_5"), 12), spec("kling_5"))                 # not a reference model

    def test_15s_price_is_one_and_a_half_times_the_10s_slot(self):
        for a, b in (("seedance_15", "seedance_10"), ("seedance_15_720", "seedance_10_720"), ("seedance_15_1080", "seedance_10_1080")):
            self.assertEqual(spec(a).fallback_usd, spec(b).fallback_usd * Decimal("1.5"), a)
            self.assertEqual(spec(a).model, "bytedance/seedance-2.5")

    def test_15s_slot_is_one_unit_and_never_a_long_segment(self):
        self.assertEqual(mc.video_units(spec("seedance_15"), None), 1)
        self.assertEqual(mc.video_units(spec("seedance_15"), 15), 1)
        self.assertIsNone(mc.video_units(spec("seedance_15"), 20))


class SnappedJob(JobCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.seen, self.quoted = {}, []

        async def video(model, prompt, duration, resolution, **kw):
            self.seen["duration"] = duration
            return SimpleNamespace(data=b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32, filename="v.mp4", api_usd=None)

        async def quote(s, **kw):
            self.quoted.append((s.key, s.duration, kw.get("ref_seconds")))
            return SimpleNamespace(available=True, credits=10, model=s.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.video, self.backend.quote = video, quote

    def form_with(self, seconds, model="seedance"):
        fd = self.form(model=model, prompt="кот")
        fd.add_field("ref_video", mp4(seconds), filename="f", content_type="video/mp4")
        return fd

    async def test_12s_reference_is_quoted_reserved_and_sent_as_15s(self):
        response = await self.post(self.form_with(12))
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        self.assertEqual(self.quoted[0], ("seedance_15", 15, 12))
        self.assertEqual(self.quoted[-1][:2], ("seedance_15", 15))
        self.assertEqual(self.seen["duration"], 15)
        self.assertEqual({j["model_slot"] for j in self.db.by_id.values()}, {"seedance_15"})

    async def test_7s_reference_snaps_to_10s_and_short_one_keeps_5s(self):
        for secs, want in ((7, 10), (3, 5)):
            self.quoted.clear()
            await self.post(self.form_with(secs))
            await self.settle()
            self.assertEqual(self.quoted[0][1], want, secs)





class SnapSeedance26(unittest.TestCase):
    def test_2_6_snaps_up_to_30_s(self):
        for secs, want in ((3, 5), (17, 20), (26, 30)):
            self.assertEqual(mc.snap_slot(spec("seedance26_1080p_5"), secs).duration, want, secs)
            self.assertEqual(mc.snap_slot(spec("seedance26flash_720p_5"), secs).duration, want, secs)


if __name__ == "__main__":
    unittest.main()
