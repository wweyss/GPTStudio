"""Video reference media (ref_image / ref_video / ref_audio): capability flags, form validation, provider payload, billing parity and the
job round-trip with signed links + cleanup. No network, no paid calls."""
import asyncio
import base64
import os
import struct
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import ai_provider
import main
import mini_app
import models_catalog as mc
from test_billing_reserve_kie_cover import mp3, wav
from test_sprint6_jobs import JobCase

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
GIF = b"GIF89a" + b"\x00" * 20
LINK = "https://gptstudioai.ru/api/public/job-input/token"


def playable_mp4(seconds, size="32x32"):
    """The mute path remuxes a real video stream. Header-only mp4() is for parser tests."""
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".mp4") as clip:
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi",
                        "-i", f"color=s={size}:r=10", "-t", str(seconds), "-c:v", "libx264", "-threads", "1",
                        "-movflags", "+faststart", clip.name], check=True, timeout=15)
        return clip.read()


def mp4(seconds, brand=b"isom", scale=1000):
    ftyp = struct.pack(">I4s4sI", 16, b"ftyp", brand, 0)
    mvhd = struct.pack(">I4sB3xIIII", 28, b"mvhd", 0, 0, 0, scale, int(seconds * scale)) + b"\x00" * 80
    mvhd = struct.pack(">I", len(mvhd)) + mvhd[4:]
    moov = struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd
    return ftyp + moov + struct.pack(">I4s", 8 + 2000, b"mdat") + b"\x00" * 2000


def spec(key):
    return next(s for s in mc.CATALOG if s.key == key)


def fields(model="seedance_flash", **extra):
    return {"action": "generate", "model": model, "prompt": "p", "request_id": "req-12345678", **extra}


class Capabilities(unittest.TestCase):
    def test_only_models_with_video_and_audio_input_get_tiles(self):
        for key in ("seedance_flash", "seedance", "wan"):
            self.assertEqual(spec(key).inputs[-3:], mc.REF_MEDIA_SLOTS, key)
        for key in ("runway45", "grok_video_lite", "kling_5", "kling4_5", "wan3"):
            self.assertFalse(set(spec(key).inputs) & set(mc.REF_MEDIA_SLOTS), key)   # no dead tiles

    def test_every_slot_with_references_is_openrouter_native(self):
        for s in mc.CATALOG:
            if set(s.inputs) & set(mc.REF_MEDIA_SLOTS) and s.model not in (mc.V2V_MODEL, mc.MOTION_MODEL, mc.OMNI_MODEL) and s.provider != "vmodel":   # Kling 4.0 Flash video-to-video is fal-only: see test_kling_v2v
                self.assertEqual((s.kind, s.provider), ("video", ""))


class Containers(unittest.TestCase):
    def test_mp4_length_and_brand(self):
        self.assertAlmostEqual(mini_app.mp4_seconds(mp4(7.5)), 7.5)
        self.assertIsNone(mini_app.mp4_seconds(mp4(7, brand=b"heic")))
        self.assertIsNone(mini_app.mp4_seconds(b"\x00" * 64))
        self.assertIsNone(mini_app.mp4_seconds(mp4(7)[:30]))   # truncated: moov is cut

    def test_valid_media(self):
        self.assertEqual(mini_app.check_reference_media("ref_image", PNG, 2, 15)[1], "image/png")
        self.assertEqual(mini_app.check_reference_media("ref_video", mp4(5), 2, 15)[1:], ("video/mp4", 5.0))
        self.assertEqual(mini_app.check_reference_media("ref_audio", wav(4), 2, 15)[1], "audio/wav")
        self.assertEqual(mini_app.check_reference_media("ref_audio", mp3(6), 2, 15)[1], "audio/mpeg")

    def test_invalid_media(self):
        for name, data, why in (("ref_image", GIF, "mime"), ("ref_video", mp4(1), "too short"), ("ref_video", mp4(16), "too long"), ("ref_video", PNG, "not mp4"),
                                ("ref_audio", wav(1), "audio too short"), ("ref_audio", wav(20), "audio too long"), ("ref_audio", b"text" * 9000, "not audio")):
            with self.assertRaises(mini_app.FormError, msg=why):
                mini_app.check_reference_media(name, data, 2, 15)


class FormValidation(unittest.TestCase):
    def check(self, refs, images=(), model="seedance_flash", **extra):
        return mini_app.validate_form(fields(model, **extra), list(images), browser=True, refs=refs)

    def test_all_three_accepted(self):
        out = self.check({"ref_image": PNG, "ref_video": mp4(5), "ref_audio": wav(5)})
        self.assertEqual(sorted(out["refs"]), ["ref_audio", "ref_image", "ref_video"])
        self.assertNotIn("images", out)

    def test_unsupported_model_slot(self):
        with self.assertRaisesRegex(mini_app.FormError, "не принимает"):
            self.check({"ref_video": mp4(5)}, model="runway45")

    def test_not_in_telegram_mini_app(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [], browser=False, refs={"ref_image": PNG})

    def test_not_with_frames(self):
        with self.assertRaisesRegex(mini_app.FormError, "кадр"):
            self.check({"ref_image": PNG}, images=[PNG])

    def test_audio_alone_rejected(self):
        with self.assertRaisesRegex(mini_app.FormError, "картинкой или видео"):
            self.check({"ref_audio": wav(5)})

    def test_long_video_rejected(self):
        with self.assertRaisesRegex(mini_app.FormError, "5 или 10"):
            self.check({"ref_image": PNG}, model="seedance_10", duration="20")

    def test_bad_media_is_a_400_before_anything_is_stored(self):
        for refs in ({"ref_image": GIF}, {"ref_video": mp4(31)}, {"ref_image": PNG, "ref_audio": wav(1)}):
            with self.assertRaises(mini_app.FormError):
                self.check(refs)

    def test_no_refs_is_unchanged(self):
        self.assertNotIn("refs", self.check(None))
        self.assertNotIn("refs", self.check({}))


class MultipartReader(unittest.IsolatedAsyncioTestCase):
    async def read(self, parts, refs):
        class Part:
            def __init__(self, name, data):
                self.name, self.filename, self.data = name, "f", data

            async def read_chunk(self, size):
                chunk, self.data = self.data[:size], self.data[size:]
                return chunk

        class Reader:
            def __init__(self):
                self.parts = [Part(*p) for p in parts]

            async def next(self):
                return self.parts.pop(0) if self.parts else None
        return await mini_app.read_form(Reader(), refs=refs)

    async def test_collects_and_limits(self):
        refs = {}
        await self.read([("model", b"x"), ("ref_video", b"abc"), ("ref_audio", b"def")], refs)
        self.assertEqual(refs, {"ref_video": b"abc", "ref_audio": b"def"})
        with self.assertRaises(mini_app.FormError):   # a second file for the same slot
            await self.read([("ref_video", b"a"), ("ref_video", b"b")], {})
        with self.assertRaises(mini_app.FormError):   # over the per-slot limit
            await self.read([("ref_audio", b"x" * (mini_app.REF_LIMITS["ref_audio"] + 1))], {})
        with self.assertRaises(mini_app.FormError):   # a reference clip may be up to 50 MB, not a byte more
            await self.read([("ref_video", b"x" * (50 * 1024 * 1024 + 1))], {})
        refs = {}
        await self.read([("ref_video", b"x" * (30 * 1024 * 1024)), ("ref_image", b"y" * 1024)], refs)   # above the normal 25 MB body limit, only with a clip
        self.assertEqual(len(refs["ref_video"]), 30 * 1024 * 1024)
        with self.assertRaises(mini_app.FormError):   # the whole body of a request with a clip stays within 60 MB
            await self.read([("ref_video", b"x" * (50 * 1024 * 1024)), ("ref_image", b"y" * (10 * 1024 * 1024 + 1))], {})
        with self.assertRaises(mini_app.FormError):   # without a clip the body limit stays 25 MB
            await self.read([("images[]", b"x" * (9 * 1024 * 1024)), ("images[]", b"x" * (9 * 1024 * 1024)), ("images[]", b"x" * (8 * 1024 * 1024 + 1))], {})
        with self.assertRaises(mini_app.FormError):   # the field is unknown without the collector (Telegram path)
            await self.read([("ref_image", b"x")], None)


class Payloads(unittest.TestCase):
    def body(self, refs, **kw):
        return ai_provider.video_request_body("bytedance/seedance-2.5", "p", 5, "480p", **kw, references=refs)

    def test_input_references_shape(self):
        body = self.body([("ref_image", (PNG, "image/png")), ("ref_video", LINK), ("ref_audio", LINK)])
        kinds = [(i["type"], list(i)[1]) for i in body["input_references"]]
        self.assertEqual(kinds, [("image_url", "image_url"), ("video_url", "video_url"), ("audio_url", "audio_url")])
        self.assertTrue(body["input_references"][0]["image_url"]["url"].startswith("data:image/"))
        self.assertEqual(body["input_references"][1]["video_url"]["url"], LINK)
        self.assertNotIn("frame_images", body)

    def test_unsafe_or_mixed_references_rejected(self):
        for refs, kw in (([("ref_video", "http://insecure/x")], {}), ([("ref_audio", b"bytes")], {}), ([("ref_other", LINK)], {}),
                         ([("ref_image", (PNG, "image/gif"))], {}), ([("ref_image", (PNG, "image/png"))], {"first_frame": (PNG, "image/png")})):
            with self.assertRaises(ai_provider.AIError):
                self.body(refs, **kw)

    def test_no_references_no_field(self):
        self.assertNotIn("input_references", self.body(None))

    def test_unsupported_models_refuse_instead_of_dropping(self):
        for model in ("kling/v4/text-to-video", "runway/gen-4.5"):
            with self.assertRaises(ai_provider.AIError):
                asyncio.run(main.video_for(model, "p", 5, "720p", references=[("ref_image", (PNG, "image/png"))]))

    def test_kie_only_model_refuses(self):
        backend = main.WebBackend.__new__(main.WebBackend)
        with mock.patch.object(main.WebBackend, "_kie_slot", return_value="wan3"):
            with self.assertRaises(ai_provider.AIError):
                asyncio.run(backend.video("alibaba/wan-3.0", "p", 5, "480p", references=[("ref_image", (PNG, "image/png"))]))


class Billing(unittest.IsolatedAsyncioTestCase):
    async def credits(self, key, seconds=0):
        return (await mc.quote(spec(key), catalog={}, cbr=Decimal(90), media={}, ref_seconds=seconds)).credits

    async def test_no_reference_video_is_the_old_price(self):
        for key in ("seedance_flash", "wan", "seedance"):
            self.assertEqual(await self.credits(key), (await mc.quote(spec(key), catalog={}, cbr=Decimal(90), media={})).credits)

    async def test_reference_video_adds_the_input_seconds(self):
        for key in ("seedance_flash", "wan", "seedance"):
            prices = [await self.credits(key, n) for n in (0, 2, 8, 15)]
            self.assertEqual(prices, sorted(set(prices)), key)   # strictly rising with the clip length
        wan = spec("wan")   # input second == output second: a 5 s clip + 5 s reference costs about double
        self.assertGreaterEqual(await self.credits("wan", 5), int((await self.credits("wan")) * 1.9))

    async def test_surcharge_is_an_upper_bound_of_the_verified_rates(self):
        s = spec("seedance_flash")
        extra = mc.ref_video_usd(s, Decimal("0.34"), 10)
        self.assertGreaterEqual(extra, Decimal("0.34") / 5 * 10 * Decimal("0.614"))   # verified flash input / output token rate
        self.assertEqual(mc.ref_video_usd(s, Decimal("0.34"), 0), 0)
        self.assertEqual(mc.ref_video_usd(spec("kling_5"), Decimal("1"), 10), 0)   # not a reference model: never a surcharge

    async def test_storefront_publishes_exact_prices_only_for_reference_models(self):
        with mock.patch.object(mc.openrouter_pricing, "get_catalog", return_value={}), mock.patch.object(mc.openrouter_pricing, "get_media_catalog", return_value={}), \
                mock.patch.object(mc, "get_usd_rub", return_value=Decimal(90)):
            items = {i["key"]: i for i in await mc.storefront()}
        self.assertEqual(len(items["seedance_flash"]["refsecprices"]), 31)
        self.assertEqual(items["seedance_flash"]["refsecprices"][0], items["seedance_flash"]["price"])
        self.assertIn("ref_video", items["seedance_flash"]["inputs"])
        self.assertNotIn("refsecprices", items["kling_5"])


class RefJobs(JobCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.seen, self.quotes = {}, []

        async def video(model, prompt, duration, resolution, first_frame=None, last_frame=None, references=None, **kw):
            self.seen.update(references=references, first_frame=first_frame)
            self.stored_during = [f for _, _, files in os.walk(self.tmp.name) for f in files]
            return SimpleNamespace(data=b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32, filename="v.mp4", api_usd=None)

        async def quote(spec, **kw):
            self.quotes.append(kw)
            return SimpleNamespace(available=True, credits=7 + 3 * kw.get("ref_seconds", 0), model=spec.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.video, self.backend.quote = video, quote

    def refs_form(self, **parts):
        fd = self.form(model="seedance_flash", prompt="кот")
        for name, (data, ctype) in parts.items():
            fd.add_field(name, data, filename="f", content_type=ctype)
        return fd

    async def test_references_are_stored_signed_priced_and_cleaned_up(self):
        response = await self.post(self.refs_form(ref_image=(PNG, "image/png"), ref_video=(mp4(4.2), "video/mp4"), ref_audio=(wav(5), "audio/wav")))
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        roles = [r for r, _ in self.seen["references"]]
        self.assertEqual(roles, ["ref_image", "ref_video", "ref_audio"])
        self.assertIsNone(self.seen["first_frame"])
        self.assertTrue(all("/api/public/job-input/" in v for r, v in self.seen["references"] if r != "ref_image"))
        self.assertEqual(self.quotes[0]["ref_seconds"], 5)   # 4.2 s -> 5 s billed, both at acceptance and at execution
        self.assertEqual(self.quotes[-1]["ref_seconds"], 5)
        self.assertEqual(len(self.stored_during), 3)   # the three references are on disk while the provider runs
        left = [f for _, _, files in os.walk(self.tmp.name) for f in files]
        self.assertEqual(len(left), 2)   # the result + one private copy of the reference clip (for «Использовать со своим фото»); the three originals are deleted
        self.assertTrue(all(j["status"] == "succeeded" for j in self.db.by_id.values()))

    async def test_bad_reference_is_400_and_nothing_is_stored_or_billed(self):
        before = len(self.db.by_id)
        for parts in ({"ref_video": (mp4(40), "video/mp4")}, {"ref_image": (GIF, "image/gif")}, {"ref_audio": (wav(5), "audio/wav")}):
            response = await self.post(self.refs_form(**parts))
            self.assertEqual(response.status, 400, parts)
        self.assertEqual(len(self.db.by_id), before)
        self.assertEqual([f for _, _, files in os.walk(self.tmp.name) for f in files], [])
        self.assertEqual(self.quotes, [])

    async def test_unsupported_model_slot_is_400(self):
        fd = self.form(model="runway45", prompt="кот")
        fd.add_field("ref_image", PNG, filename="f", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 400)

    async def test_provider_failure_refunds_and_deletes_references(self):
        async def broken(*a, **kw):
            raise ai_provider.AIError("boom")
        self.backend.video = broken
        response = await self.post(self.refs_form(ref_image=(PNG, "image/png")))
        self.assertEqual(response.status, 202)
        await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertEqual([f for _, _, files in os.walk(self.tmp.name) for f in files], [])

    async def test_without_signing_secret_the_job_fails_safely(self):
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": ""}):
            response = await self.post(self.refs_form(ref_video=(mp4(4), "video/mp4")))
            self.assertEqual(response.status, 202)
            await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertIsNone(self.seen.get("references"))


if __name__ == "__main__":
    unittest.main()
