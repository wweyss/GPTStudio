import asyncio
import io
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image

import ai_provider
from ai_provider import AIError, image_request_body, parse_image
from web_jobs import WebJobs, classify_error, ERROR_SAFETY

PNG = io.BytesIO()
Image.new("RGB", (8, 8), "red").save(PNG, "PNG")
PNG = PNG.getvalue()


def heavy(size=(2600, 1800)):
    out = io.BytesIO()
    Image.effect_noise(size, 80).convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue()


class FakeContent:
    def __init__(self, data):
        self.data = data

    async def iter_chunked(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i + n]


class FakeResponse:
    def __init__(self, status=200, data=b"", payload=None):
        self.status, self.content, self._payload = status, FakeContent(data), payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, reply_json, image):
        self.reply_json, self.image, self.urls = reply_json, image, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, *a, **k):
        import json
        return FakeResponse(200, json.dumps(self.reply_json).encode())

    def get(self, url, **k):
        self.urls.append(url)
        return FakeResponse(200, self.image)


class ImageProviderTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_error_text_reaches_raw(self):
        payload = {"error": {"message": "content policy violation", "metadata": {"raw": "blocked by safety"}}}
        with self.assertRaises(AIError) as ctx:
            parse_image(payload)
        self.assertIn("content policy violation", ctx.exception.raw)
        self.assertIn("blocked by safety", ctx.exception.raw)
        self.assertEqual(classify_error(ctx.exception)[0], ERROR_SAFETY)

    async def test_https_image_is_downloaded(self):
        reply = {"choices": [{"message": {"images": [{"image_url": {"url": "https://cdn.example/x.png"}}]}}]}
        session = FakeSession(reply, PNG)
        with mock.patch.object(ai_provider, "client_session", lambda total: session):
            out = await ai_provider._image_once(SimpleNamespace(api_key="k"), {})
        self.assertEqual(out.data, PNG)
        self.assertEqual(session.urls, ["https://cdn.example/x.png"])

    def test_image_only_models_send_only_the_image_modality(self):
        for model in ("bytedance-seed/seedream-5-0-flash", "bytedance/seedream-5.5", "black-forest-labs/flux.2-pro"):
            self.assertEqual(ai_provider.image_modalities(model), ["image"], model)
            self.assertEqual(image_request_body(model, "cat")["modalities"], ["image"], model)
        for model in ("google/gemini-3-pro-image-preview", "openai/gpt-image-2", "google/gemini-nano-banana-3"):
            self.assertEqual(ai_provider.image_modalities(model), ["image", "text"], model)

    async def test_unknown_image_only_model_retries_once_with_image_modality(self):
        seen, always = [], False
        failure = AIError("x")
        failure.status, failure.raw = 404, "HTTP 404: No endpoints found that support the requested output modalities: image, text"

        async def post(config, body, url=ai_provider.URL):
            seen.append(body["modalities"])
            if "text" in body["modalities"] or always:
                raise failure
            return "ok"
        with mock.patch.object(ai_provider, "_image_post", post):
            self.assertEqual(await ai_provider._image_once(SimpleNamespace(api_key="k"), {"modalities": ["image", "text"]}), "ok")
            self.assertEqual(seen, [["image", "text"], ["image"]])
            seen.clear()   # an unrelated 404 / another status / already image-only: no retry
            for status, raw in ((404, "HTTP 404: model not found"), (500, "output modalities")):
                failure.status, failure.raw = status, raw
                with self.assertRaises(AIError):
                    await ai_provider._image_once(SimpleNamespace(api_key="k"), {"modalities": ["image", "text"]})
            self.assertEqual(len(seen), 2)
            failure.status, failure.raw, always = 404, "output modalities", True
            seen.clear()
            with self.assertRaises(AIError):
                await ai_provider._image_once(SimpleNamespace(api_key="k"), {"modalities": ["image"]})
            self.assertEqual(seen, [["image"]])

    async def test_https_non_image_rejected(self):
        reply = {"choices": [{"message": {"images": [{"image_url": {"url": "https://cdn.example/x"}}]}}]}
        with mock.patch.object(ai_provider, "client_session", lambda total: FakeSession(reply, b"<html>")):
            with self.assertRaises(AIError):
                await ai_provider._image_once(SimpleNamespace(api_key="k"), {})

    def test_three_heavy_refs_are_compressed(self):
        raw = heavy()
        body = image_request_body("google/gemini-3-pro-image-preview", "cat", "auto", [(raw, "image/jpeg")] * 3)
        parts = body["messages"][0]["content"][1:]
        self.assertEqual(len(parts), 3)
        import base64
        for part in parts:
            data = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
            self.assertLess(len(data), len(raw))
            self.assertLessEqual(max(Image.open(io.BytesIO(data)).size), 1536)
        self.assertNotIn("image_config", body)
        self.assertEqual(body["modalities"], ["image", "text"])

    def test_refs_with_ratio(self):
        body = image_request_body("google/gemini-3-pro-image-preview", "cat", "3:4", [(PNG, "image/png")])
        self.assertEqual(body["image_config"], {"aspect_ratio": "3:4"})

    def test_exif_orientation_applied(self):
        img = Image.new("RGB", (200, 100), "blue")
        exif = img.getexif()
        exif[274] = 6
        out = io.BytesIO()
        img.save(out, "JPEG", exif=exif)
        data, mime = ai_provider.compress_reference(out.getvalue(), "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(data)).size, (100, 200))


class ProvideSplitTests(unittest.IsolatedAsyncioTestCase):
    def test_methods_exist(self):
        for name in ("_provide_text", "_provide_image", "_provide_photo_edit", "_provide_video", "_provide_music", "_provide_voice"):
            self.assertTrue(asyncio.iscoroutinefunction(getattr(WebJobs, name)), name)

    async def test_routing_and_default_ratio(self):
        jobs = object.__new__(WebJobs)
        jobs._pin = lambda q, p: q
        calls = []
        for name in ("text", "image", "photo_edit", "video", "music", "voice"):
            async def fake(job, spec, q, params, name=name):
                calls.append(name)
            setattr(jobs, f"_provide_{name}", fake)
        for action, kind, want in (("generate", "image", "image"), ("generate", "voice", "voice"), ("generate", "music", "music"),
                                   ("generate", "video", "video"), ("photo_edit", "image", "photo_edit"), ("chat", "text", "text")):
            await jobs._provide({"action": action}, SimpleNamespace(kind=kind), object(), {})
            self.assertEqual(calls[-1], want)

        seen = {}
        async def image(model, prompt, ratio, **kw):
            seen["ratio"] = ratio
            return SimpleNamespace(data=PNG, filename="a.png")
        del jobs._provide_image
        jobs.storage = SimpleNamespace(read=lambda k: None)
        jobs.backend = SimpleNamespace(image=image)
        jobs._api_slots = asyncio.Semaphore(1)
        jobs._media = lambda *a: "ok"
        q = SimpleNamespace(model="m", credits=1)
        await jobs._provide_image({"prompt": "x"}, SimpleNamespace(kind="image"), q, {})
        self.assertEqual(seen["ratio"], "auto")


class HonestErrorReasonTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_timeout_keeps_raw_reason(self):
        class Boom(FakeSession):
            def post(self, *a, **k):
                raise TimeoutError("read timed out")
        with mock.patch.object(ai_provider, "client_session", lambda total: Boom({}, b"")):
            with self.assertRaises(ai_provider.UnknownOutcome) as ctx:
                await ai_provider._image_once(SimpleNamespace(api_key="k"), {})
        self.assertIn("TimeoutError", ctx.exception.raw)
        self.assertIn("read timed out", ctx.exception.raw)

    async def test_reconciliation_reason_is_packed_and_still_needs_review(self):
        import web_jobs
        stored = web_jobs.pack_error(web_jobs.NEEDS_REVIEW, classify_error(ai_provider.UnknownOutcome("x"))[1])
        self.assertTrue(stored.startswith(web_jobs.NEEDS_REVIEW))
        self.assertIn("UnknownOutcome", web_jobs.split_error(stored)[1])
        self.assertLessEqual(len(stored), 800)


if __name__ == "__main__":
    unittest.main()
