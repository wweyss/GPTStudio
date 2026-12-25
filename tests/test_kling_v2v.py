"""Kling 4.0 Flash video-to-video (fal `kling/v4/flash/video-to-video`): catalog slot and per-second price, form validation, fal request, routing and the
job round-trip. No network, no paid calls."""
import os
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import ai_provider
import fal_client
import main
import mini_app
import models_catalog as mc
from test_video_references import PNG, GIF, mp4, spec as cat_spec
from test_sprint6_jobs import JobCase
from test_video_references import playable_mp4

LINK = "https://gptstudioai.ru/api/public/job-input/token"
KEY = "kling4_v2v"


class Catalog(unittest.TestCase):
    def test_fal_only_slot_with_clip_and_optional_photo(self):
        s = cat_spec(KEY)
        self.assertEqual((s.model, s.provider, s.resolution), ("kling/v4/flash/video-to-video", "fal", "720p"))
        self.assertEqual(s.inputs, ("ref_video", "ref_image"))   # no frames, no audio tile
        self.assertEqual(s.fallback_usd / s.duration, Decimal("0.063"))   # the verified per-second rate

    def test_no_other_model_gets_these_inputs(self):
        for s in mc.CATALOG:
            if s.model != mc.V2V_MODEL:
                self.assertNotEqual(s.inputs, mc.V2V_INPUTS, s.key)


class Pricing(unittest.IsolatedAsyncioTestCase):
    async def usd(self, seconds):
        return (await mc.quote(cat_spec(KEY), catalog={}, cbr=Decimal(90), media={}, ref_seconds=seconds)).api_usd

    async def test_clip_length_times_rate(self):
        self.assertEqual(await self.usd(10), Decimal("0.630"))
        self.assertEqual(await self.usd(4.2), Decimal("0.315"))   # 4.2 s is billed as 5 s

    async def test_minimum_and_maximum(self):
        self.assertEqual(await self.usd(0), Decimal("0.189"))   # the catalog «from» price = the 3 s minimum
        self.assertEqual(await self.usd(99), Decimal("1.260"))   # never above 20 s

    async def test_storefront_exposes_exact_second_prices(self):
        items = [i for i in await mc.storefront() if i["key"] == KEY]
        self.assertTrue(items and items[0]["v2v"] and items[0]["refsec"] == [3, 20] and len(items[0]["refsecprices"]) == 21)
        self.assertEqual(items[0]["inputs"], ["ref_video", "ref_image"])


def fields(model=KEY, **extra):
    return {"action": "generate", "model": model, "prompt": "сделай ночь", "request_id": "req-12345678", **extra}


class Form(unittest.TestCase):
    def ok(self, refs, **extra):
        return mini_app.validate_form(fields(**extra), [], browser=True, refs=refs)

    def test_clip_alone_and_clip_with_photo(self):
        self.assertEqual(list(self.ok({"ref_video": mp4(12)})["refs"]), ["ref_video"])
        self.assertEqual(sorted(self.ok({"ref_video": mp4(20), "ref_image": PNG})["refs"]), ["ref_image", "ref_video"])

    def test_clip_length_window(self):
        for seconds in (2, 21):
            with self.assertRaises(mini_app.FormError):
                self.ok({"ref_video": mp4(seconds)})

    def test_clip_is_required_and_nothing_else_is_accepted(self):
        for refs in ({}, {"ref_image": PNG}, {"ref_video": mp4(5), "ref_audio": b"x"}, {"ref_video": b"\x00" * 64}, {"ref_video": mp4(5), "ref_image": GIF}):
            with self.assertRaises(mini_app.FormError, msg=refs):
                self.ok(refs)

    def test_frames_duration_and_telegram_rejected(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [PNG], browser=True, refs={"ref_video": mp4(5)})
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [PNG], browser=True)
        with self.assertRaises(mini_app.FormError):
            self.ok({"ref_video": mp4(5)}, duration="10")
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [], browser=False, refs={"ref_video": mp4(5)})

    def test_other_models_keep_the_2_to_30_second_window(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields("seedance_flash"), [], browser=True, refs={"ref_video": mp4(31)})


class Request(unittest.TestCase):
    def test_body(self):
        self.assertEqual(fal_client.kling_v2v_request(" ночь ", LINK + "v"), ("kling/v4/flash/video-to-video", {"prompt": "ночь", "video_url": LINK + "v"}))
        self.assertEqual(fal_client.kling_v2v_request("p", LINK + "v", LINK + "i")[1]["image_urls"], [LINK + "i"])
        self.assertTrue(fal_client.ENDPOINT.fullmatch(fal_client.KLING_V2V))

    def test_invalid_inputs(self):
        for args in (("", LINK), ("p", None), ("p", "http://x/y"), ("p", LINK, (b"x", "image/png")), ("p", LINK, "http://x/i"), ("x" * 4001, LINK)):
            with self.assertRaises(ai_provider.AIError, msg=args):
                fal_client.kling_v2v_request(*args)


class Routing(unittest.IsolatedAsyncioTestCase):
    async def test_goes_to_the_v2v_endpoint_only(self):
        sent = {}

        async def run(endpoint, body, key, label, **kw):
            sent.update(endpoint=endpoint, body=body, key=key, kw=kw)
            return b"video", None
        with mock.patch.object(fal_client, "run", run):
            out = await main.video_for("kling/v4/flash/video-to-video", "ночь", 5, "720p", references=[("ref_image", LINK + "i"), ("ref_video", LINK + "v")], audio=True, to_disk=True)
        self.assertEqual(sent["endpoint"], "kling/v4/flash/video-to-video")   # never the text / image-to-video endpoints of Kling 4.0
        self.assertEqual((sent["body"]["video_url"], sent["body"]["image_urls"]), (LINK + "v", [LINK + "i"]))
        self.assertEqual(out.data, b"video")

    async def test_missing_clip_frames_or_foreign_slots_fail_before_the_provider(self):
        calls = []

        async def run(*a, **kw):
            calls.append(a)
        with mock.patch.object(fal_client, "run", run):
            for kw in ({}, {"references": [("ref_image", LINK)]}, {"references": [("ref_video", LINK), ("ref_audio", LINK)]},
                       {"references": [("ref_video", LINK)], "first_frame": (b"x", "image/png")}):
                with self.assertRaises(ai_provider.AIError, msg=kw):
                    await main.video_for("kling/v4/flash/video-to-video", "p", 5, "720p", **kw)
        self.assertEqual(calls, [])


class Jobs(JobCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test", "FAL_KEY": "k"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.seen, self.quotes = {}, []

        async def video(model, prompt, duration, resolution, first_frame=None, last_frame=None, references=None, **kw):
            self.seen.update(references=references, first_frame=first_frame)
            return SimpleNamespace(data=b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32, filename="v.mp4", api_usd=None)

        async def quote(spec, **kw):
            self.quotes.append(kw)
            return SimpleNamespace(available=True, credits=5 + 2 * kw.get("ref_seconds", 0), model=spec.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.video, self.backend.quote = video, quote

    def v2v_form(self, **parts):
        fd = self.form(model=KEY, prompt="ночь")
        for name, (data, ctype) in parts.items():
            fd.add_field(name, data, filename="f", content_type=ctype)
        return fd

    async def test_clip_and_photo_are_signed_links_priced_by_seconds_and_deleted(self):
        response = await self.post(self.v2v_form(ref_video=(playable_mp4(9.3, "1280x720"), "video/mp4"), ref_image=(PNG, "image/png")))
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        self.assertEqual(sorted(r for r, _ in self.seen["references"]), ["ref_image", "ref_video"])
        self.assertTrue(all(isinstance(v, str) and "/api/public/job-input/" in v for _, v in self.seen["references"]))
        self.assertEqual((self.quotes[0]["ref_seconds"], self.quotes[-1]["ref_seconds"]), (10, 10))   # 9.3 s -> 10 s at acceptance and at execution
        self.assertEqual(len([f for _, _, files in os.walk(self.tmp.name) for f in files]), 2)   # the result + the private copy of the reference clip kept for «Использовать со своим фото» (inputs themselves are deleted)

    async def test_photo_is_optional(self):
        response = await self.post(self.v2v_form(ref_video=(playable_mp4(5, "1280x720"), "video/mp4")))
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        self.assertEqual([r for r, _ in self.seen["references"]], ["ref_video"])

    async def test_invalid_is_400_and_nothing_is_billed(self):
        before = len(self.db.by_id)
        for parts in ({}, {"ref_image": (PNG, "image/png")}, {"ref_video": (mp4(2), "video/mp4")}, {"ref_video": (mp4(21), "video/mp4")}):
            self.assertEqual((await self.post(self.v2v_form(**parts))).status, 400, parts)
        self.assertEqual(len(self.db.by_id), before)
        self.assertEqual(self.quotes, [])

    async def test_provider_failure_refunds_and_deletes_files(self):
        async def broken(*a, **kw):
            raise ai_provider.AIError("boom")
        self.backend.video = broken
        response = await self.post(self.v2v_form(ref_video=(mp4(5), "video/mp4"), ref_image=(PNG, "image/png")))
        self.assertEqual(response.status, 202)
        await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertEqual([f for _, _, files in os.walk(self.tmp.name) for f in files], [])


if __name__ == "__main__":
    unittest.main()


class SourceSize(unittest.TestCase):
    @staticmethod
    def clip(width, height):
        import struct
        base = mp4(5)
        tkhd = struct.pack(">I4s", 92, b"tkhd") + b"\x00" * 76 + struct.pack(">II", width << 16, height << 16)
        trak = struct.pack(">I4s", 8 + len(tkhd), b"trak") + tkhd
        moov_len = struct.unpack(">I", base[16:20])[0]
        moov = base[16:16 + moov_len]
        moov = struct.pack(">I", len(moov) + len(trak)) + moov[4:] + trak
        return base[:16] + moov + base[16 + moov_len:]

    def test_small_source_rejected_before_reserve_and_hd_accepted(self):
        self.assertEqual(mini_app.mp4_dimensions(self.clip(854, 480)), (854, 480))
        with self.assertRaisesRegex(mini_app.FormError, "от 720p"):
            mini_app.validate_form(fields(), [], browser=True, refs={"ref_video": self.clip(854, 480)})
        with self.assertRaisesRegex(mini_app.FormError, "от 720p"):
            mini_app.validate_form(fields(), [], browser=True, refs={"ref_video": self.clip(480, 854)})
        out = mini_app.validate_form(fields(), [], browser=True, refs={"ref_video": self.clip(1280, 720)})
        self.assertEqual(list(out["refs"]), ["ref_video"])
