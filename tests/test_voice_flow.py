"""Voice section end to end with mocked providers: fal.ai request builders, form validation, job Reserve -> API -> Capture / Refund,
the price endpoint and the library file. FLUX 3.1 / Seedream 5.5 / Kling Image request bodies."""
import io
import math
import os
import unittest
import wave
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fal_client
import mini_app
import models_catalog as mc
from ai_provider import AIError
from pricing import voice_cost_usd, voice_price
from test_fal_provider import ENV, FakeSession, job_routes, patched
from test_sprint6_jobs import Backend, JobCase

MP3 = b"ID3" + b"a" * 20000      # >= 16 KB: a believable sample
FAL_MP3 = b"ID3" + b"b" * 64
CBR = Decimal(90)


def wav(seconds, rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


class ImageRequestTests(unittest.TestCase):
    def test_flux31_text_and_edit(self):
        ep, body = fal_client.image_request("blackforestlabs/flux-3.1/text-to-image", " кот ", "16:9")
        self.assertEqual((ep, body), ("blackforestlabs/flux-3.1/text-to-image", {"prompt": "кот", "resolution": "1k", "output_format": "png", "safety_tolerance": 4, "aspect_ratio": "16:9"}))
        ep, body = fal_client.image_request("blackforestlabs/flux-3.1/fast/text-to-image", "кот", "1:1", [(b"x", "image/png"), (b"y", "image/jpeg")])
        self.assertEqual(ep, "blackforestlabs/flux-3.1/fast/edit-image")
        self.assertEqual(len(body["image_urls"]), 2)
        self.assertTrue(body["image_urls"][0].startswith("data:image/png;base64,"))

    def test_seedream_requests_a_size_inside_the_1k_price_tier(self):
        for ratio, (w, h) in fal_client.SEEDREAM_SIZES.items():
            _, body = fal_client.image_request("bytedance/seedream/v5.5/text-to-image", "кот", ratio)
            self.assertEqual(body["image_size"], {"width": w, "height": h})
            self.assertLessEqual(w * h, 2_601_123)   # <= this many pixels is billed at the cheapest $0.03 tier

    def test_kling_image_maps_ratios_and_uses_the_edit_endpoint_with_references(self):
        ep, body = fal_client.image_request("fal-ai/kling-image/o3/text-to-image", "товар", "4:5")
        self.assertEqual((ep, body["aspect_ratio"], body["resolution"]), ("fal-ai/kling-image/o3/text-to-image", "3:4", "1K"))
        self.assertEqual(fal_client.image_request("fal-ai/kling-image/o3/text-to-image", "товар", "auto")[1]["aspect_ratio"], "1:1")
        ep, body = fal_client.image_request("fal-ai/kling-image/o3/text-to-image", "товар", "auto", [(b"x", "image/webp")])
        self.assertEqual((ep, body["aspect_ratio"]), ("fal-ai/kling-image/o3/image-to-image", "auto"))

    def test_bad_input_is_refused_before_any_request(self):
        for args in (("x/y", "кот"), ("blackforestlabs/flux-3.1/text-to-image", ""), ("blackforestlabs/flux-3.1/text-to-image", "x" * 4001),
                     ("blackforestlabs/flux-3.1/text-to-image", "кот", "1:1", [(b"x", "image/gif")])):
            with self.assertRaises(AIError):
                fal_client.image_request(*args)
        for endpoint in set(fal_client.IMAGE_ENDPOINTS) | {e for e, _ in fal_client.IMAGE_ENDPOINTS.values()}:
            self.assertTrue(fal_client.ENDPOINT.fullmatch(endpoint), endpoint)


class VoiceRequestTests(unittest.TestCase):
    def test_tts_body_is_russian_with_an_allowlisted_speaker(self):
        ep, body = fal_client.tts_request(" Привет, мир! ", "Roger")
        self.assertEqual(ep, "fal-ai/elevenlabs/tts/multilingual-v2")
        self.assertEqual((body["text"], body["voice"], body["language_code"]), ("Привет, мир!", "Roger", "ru"))
        for bad in (("", "Roger"), ("x" * 2001, "Roger"), ("текст", "Rachel; DROP"), ("текст", ""), ("текст", None)):
            with self.assertRaises(AIError):
                fal_client.tts_request(*bad)

    def test_clone_body_carries_the_sample_as_a_data_uri(self):
        ep, body = fal_client.clone_request("Привет", (MP3, "audio/mpeg"))
        self.assertEqual(ep, "fal-ai/chatterbox/text-to-speech/multilingual")
        self.assertTrue(body["voice"].startswith("data:audio/mpeg;base64,"))
        self.assertEqual((body["custom_audio_language"], body["text"]), ("russian", "Привет"))
        for bad in (("", (MP3, "audio/mpeg")), ("x" * 301, (MP3, "audio/mpeg")), ("текст", None), ("текст", (MP3, "video/mp4")), ("текст", (b"", "audio/wav"))):
            with self.assertRaises(AIError):
                fal_client.clone_request(*bad)


class VoiceClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)

    async def test_tts_goes_through_the_queue_with_key_and_proxy(self):
        app = "fal-ai/elevenlabs"
        s = FakeSession(job_routes("fal-ai/elevenlabs/tts/multilingual-v2", app, file=FAL_MP3))
        with patched(s):
            out = await fal_client.generate_voice("tts", "Привет", "Aria", interval=0)
        self.assertEqual(out.data, FAL_MP3)
        submit = s.calls[0]
        self.assertEqual(submit[1], "https://queue.fal.run/fal-ai/elevenlabs/tts/multilingual-v2")
        self.assertEqual(submit[2]["json"]["voice"], "Aria")
        self.assertEqual(submit[2]["proxy"], "http://xray-client:1081")
        self.assertTrue(submit[2]["headers"]["Authorization"].startswith("Key "))

    async def test_clone_downloads_the_wav(self):
        riff = wav(1)
        s = FakeSession(job_routes("fal-ai/chatterbox/text-to-speech/multilingual", "fal-ai/chatterbox", file=riff))
        with patched(s):
            out = await fal_client.generate_voice("clone", "Привет", sample=(MP3, "audio/mpeg"), interval=0)
        self.assertEqual(out.data, riff)

    async def test_unknown_mode_and_missing_key(self):
        with self.assertRaises(AIError):
            await fal_client.generate_voice("music", "x")
        with patch.dict(os.environ, {"FAL_KEY": ""}):
            with self.assertRaises(fal_client.FalUnavailable):
                await fal_client.generate_voice("tts", "x", "Aria")


class FormTests(unittest.TestCase):
    def base(self, **over):
        return {"action": "generate", "request_id": "req-12345678", "model": "voice_tts", "prompt": "Привет", "voice": "Aria", **over}

    def test_tts_form(self):
        out = mini_app.validate_form(self.base(), [], browser=True)
        self.assertEqual((out["model"], out["voice"], out["prompt"]), ("voice_tts", "Aria", "Привет"))
        self.assertNotIn("sample", out)

    def test_tts_form_refusals(self):
        for fields, samples in ((self.base(voice="Unknown"), ()), (self.base(voice=None), ()), (self.base(prompt="x" * 2001), ()),
                                (self.base(prompt=""), ()), (self.base(), [MP3]), (self.base(ratio="1:1"), ()), (self.base(lyrics="la"), ()),
                                (self.base(count="2"), ())):
            fields = {k: v for k, v in fields.items() if v is not None}
            with self.assertRaises(mini_app.FormError, msg=str(fields)[:80]):
                mini_app.validate_form(fields, [], browser=True, samples=samples)

    def test_clone_form_with_mp3_and_wav_samples(self):
        base = self.base(model="voice_clone")
        base.pop("voice")
        out = mini_app.validate_form(base, [], browser=True, samples=[MP3])
        self.assertEqual((out["model"], out["sample"][1], len(out["sample"][0])), ("voice_clone", "audio/mpeg", len(MP3)))
        self.assertEqual(mini_app.validate_form(base, [], browser=True, samples=[wav(10)])["sample"][1], "audio/wav")

    def test_clone_form_refusals(self):
        base = self.base(model="voice_clone")
        base.pop("voice")
        bad_samples = ([], [b"not audio at all" * 2000], [b"ID3" + b"a" * 100], [wav(2)], [wav(70, 8000)], [MP3, MP3], [b"RIFF" + b"\x00" * 30000])
        for samples in bad_samples:
            with self.assertRaises(mini_app.FormError, msg=str([len(s) for s in samples])):
                mini_app.validate_form(base, [], browser=True, samples=samples)
        for fields in ({**base, "prompt": "x" * 301}, {**base, "voice": "Aria"}):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form(fields, [], browser=True, samples=[MP3])

    def test_voice_is_browser_only_and_samples_do_not_leak_into_other_models(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(self.base(), [], browser=False)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({"action": "generate", "request_id": "req-12345678", "model": "flux", "prompt": "кот"}, [], browser=True, samples=[MP3])
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({"action": "generate", "request_id": "req-12345678", "model": "flux", "prompt": "кот", "voice": "Aria"}, [], browser=True)
        with self.assertRaises(mini_app.FormError):   # no photo / document may ride along
            mini_app.validate_form(self.base(), [b"\x89PNG"], browser=True)


class VoiceBackend(Backend):
    async def quote(self, spec, chars=None):
        usd = voice_cost_usd(chars, spec.usd_per_1k)
        return SimpleNamespace(available=True, credits=(mc.CLONE_BLOCK_CREDITS * math.ceil(max(1, chars) / 1000) if spec.key == "voice_clone" else voice_price(chars, spec.usd_per_1k, CBR)), model=spec.model, api_usd=usd, live_rates=False)

    async def voice(self, mode, text, voice="", sample=None, on_request=None, resume=None, to_disk=False):
        self.voice_args = (mode, text, voice, sample)
        return await self._out()


class VoiceJobTests(JobCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        await super().asyncSetUp()
        self.backend = self.jobs.backend = VoiceBackend()
        self.backend.data = FAL_MP3

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.env.stop()

    def clone_form(self, sample=MP3, **over):
        fd = self.form(model="voice_clone", prompt="Привет, это мой голос", **over)
        fd.add_field("sample", sample, filename="me.mp3", content_type="audio/mpeg")
        return fd

    async def test_tts_job_is_priced_by_characters_and_stores_an_mp3(self):
        text = "Привет! " * 20
        n = len(text.strip())
        price = voice_price(n, mc.ALL["voice_tts"].usd_per_1k, CBR)
        r = await self.post(self.form(model="voice_tts", prompt=text, voice="Roger"))
        self.assertEqual(r.status, 202)
        gid = (await r.json())["generation_id"]
        await self.settle()
        self.assertEqual(self.backend.voice_args, ("tts", text.strip(), "Roger", None))
        self.assertEqual(self.db.wallet["paid"], 100 - price)
        dl = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1")
        self.assertEqual((dl.status, dl.headers["Content-Type"], await dl.read()), (200, "audio/mpeg", FAL_MP3))
        self.assertIn("attachment", (await self.client.get(f"/api/miniapp/history/{gid}/download?i=0")).headers["Content-Disposition"])
        row = {**self.db.by_id[gid]}
        self.db.list_generations = AsyncMock(return_value=([row], False))
        listed = await (await self.client.get("/api/miniapp/history?kind=voice")).json()
        self.assertEqual([(i["id"], i["model"], [f["mime"] for f in i["files"]]) for i in listed["items"]], [(gid, "voice_tts", ["audio/mpeg"])])
        self.assertEqual(self.db.list_generations.await_args.kwargs.get("kind"), "voice")
        self.assertEqual((await self.client.get("/api/miniapp/history?kind=bogus")).status, 400)

    def test_library_knows_the_voice_section(self):
        import database
        self.assertIn("voice", database.Database.HISTORY_KINDS)
        self.assertEqual([k for k, s in mc.ALL.items() if s.kind == "voice"], ["voice_tts", "voice_clone"])   # the slots of the library filter

    async def test_a_longer_text_costs_more(self):
        short = await self.backend.quote(mc.ALL["voice_tts"], chars=50)
        long = await self.backend.quote(mc.ALL["voice_tts"], chars=1900)
        self.assertGreater(long.credits, short.credits)

    async def test_clone_job_passes_the_sample_and_deletes_it_afterwards(self):
        r = await self.post(self.clone_form())
        self.assertEqual(r.status, 202)
        await self.settle()
        mode, text, voice, sample = self.backend.voice_args
        self.assertEqual((mode, text, voice), ("clone", "Привет, это мой голос", ""))
        self.assertEqual(sample, (MP3, "audio/mpeg"))
        leftovers = [f for _, _, files in os.walk(self.storage.root) for f in files if f.endswith(".mp3")]
        self.assertEqual(len(leftovers), 1)   # only the generated result is kept: the voice sample is private and removed

    async def test_provider_failure_refunds_everything(self):
        self.backend.error = AIError("fal failed")
        gid = (await (await self.post(self.form(model="voice_tts", prompt="Привет", voice="Aria"))).json())["generation_id"]
        await self.settle()
        self.assertEqual(self.db.wallet["paid"], 100)
        self.assertEqual((self.db.by_id[gid]["status"], self.db.by_id[gid]["refunded"]), ("failed", True))

    async def test_refusals_never_reserve_or_call_the_provider(self):
        bad = [self.form(model="voice_tts", prompt="Привет", voice="Nope"), self.form(model="voice_tts", prompt="x" * 2001, voice="Aria"),
               self.form(model="voice_clone", prompt="Привет"), self.form(model="voice_clone", prompt="x" * 301),
               self.clone_form(sample=b"RIFF....WAVE" + b"\x00" * 100), self.clone_form(voice="Aria")]
        for fd in bad:
            self.assertEqual((await self.post(fd)).status, 400)
        with patch.dict(os.environ, {"FAL_KEY": ""}):
            self.assertEqual((await self.post(self.form(model="voice_tts", prompt="Привет", voice="Aria"))).status, 503)
        self.assertEqual((self.db.wallet["paid"], self.db.ledger, self.backend.calls), (100, [], 0))

    async def test_blocked_text_is_not_voiced(self):
        with patch("moderation.is_allowed", return_value=False):
            self.assertEqual((await self.post(self.form(model="voice_tts", prompt="Привет", voice="Aria"))).status, 422)
        self.assertEqual((self.db.wallet["paid"], self.backend.calls), (100, 0))

    async def test_price_endpoint_returns_the_exact_server_price(self):
        spec = mc.ALL["voice_tts"]
        r = await self.client.get("/api/voice/quote?model=voice_tts&chars=137")
        self.assertEqual(r.status, 200)
        body = await r.json()
        self.assertEqual((body["credits"], body["chars"], body["max_chars"], body["available"]), (voice_price(137, spec.usd_per_1k, CBR), 137, 2000, True))
        clone = await (await self.client.get("/api/voice/quote?model=voice_clone&chars=300")).json()
        self.assertEqual(clone["credits"], mc.CLONE_BLOCK_CREDITS)
        for query in ("model=voice_tts&chars=0", "model=voice_tts&chars=2001", "model=voice_clone&chars=301", "model=voice_tts&chars=abc",
                      "model=voice_tts&chars=-1", "model=voice_tts&chars=1" + "0" * 8, "model=flux&chars=10", "model=nope&chars=10", "chars=10"):
            self.assertEqual((await self.client.get("/api/voice/quote?" + query)).status, 400, query)


if __name__ == "__main__":
    unittest.main()
