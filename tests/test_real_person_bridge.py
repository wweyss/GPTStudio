"""Seedance «may contain real person» -> one Seedream re-render of the photo (sent unmodified), its cost in api_usd, else a clear Russian error."""
import base64
import io
import tempfile
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import ai_provider
import models_catalog as mc
import web_jobs
from ai_provider import AIError
from web_storage import ResultStorage

REFUSAL = ("HTTP 400: The request failed because the input image 'content' may contain real person. To use a face, generate it with "
           "bytedance-seed/seedream-5-5 or bytedance-seed/seedream-5-0-lite on OpenRouter")


def photo(size=3000):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (size, size), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


class ClassifyTests(unittest.TestCase):
    def test_real_person_has_its_own_message(self):
        text, tech = web_jobs.classify_error(AIError(REFUSAL))
        self.assertEqual(text, web_jobs.ERROR_REAL_PERSON)
        self.assertIn("Kling 2.6", text)
        self.assertIn("real person", tech)

    def test_raw_reason_is_enough_and_other_errors_unchanged(self):
        exc = AIError("Не удалось запустить генерацию.")
        exc.raw = "HTTP 400 may contain real person"
        self.assertEqual(web_jobs.classify_error(exc)[0], web_jobs.ERROR_REAL_PERSON)
        self.assertEqual(web_jobs.classify_error(AIError("invalid image format"))[0], web_jobs.ERROR_REFERENCE)


class RawBodyTests(unittest.TestCase):
    def test_raw_frame_is_not_recompressed(self):
        data = photo()
        body = ai_provider.video_request_body("bytedance/seedance-2.5", "x", 5, "480p", (data, "image/png", ai_provider.RAW_IMAGE))
        sent = body["frame_images"][0]["image_url"]["url"]
        self.assertEqual(base64.b64decode(sent.split(",", 1)[1]), data)
        plain = ai_provider.video_request_body("bytedance/seedance-2.5", "x", 5, "480p", (data, "image/png"))
        self.assertNotEqual(plain["frame_images"][0]["image_url"]["url"], sent)   # ordinary photos are still compressed

    def test_raw_ref_image_is_not_recompressed(self):
        data = photo()
        body = ai_provider.video_request_body("bytedance/seedance-2.5", "x", 5, "480p", references=[("ref_image", (data, "image/png", ai_provider.RAW_IMAGE))])
        self.assertEqual(base64.b64decode(body["input_references"][0]["image_url"]["url"].split(",", 1)[1]), data)

    def test_bridge_uses_images_api_with_the_photo(self):
        self.assertTrue(ai_provider.uses_images_api(ai_provider.REAL_PERSON_BRIDGE_MODEL))


class Backend:
    def __init__(self, refuse_times=1, bridge_fails=False):
        self.refuse, self.bridge_fails, self.calls, self.bridged = refuse_times, bridge_fails, [], []

    async def video(self, model, prompt, duration, resolution, **kw):
        self.calls.append(kw)
        if self.refuse > 0:
            self.refuse -= 1
            raise AIError(REFUSAL)
        return SimpleNamespace(data=b"\x00\x00\x00\x18ftypmp42", api_usd=Decimal("0.40"), filename="v.mp4")

    async def real_person_bridge(self, data, mime):
        if self.bridge_fails:
            raise AIError("images api down")
        self.bridged.append((data, mime))
        return b"SEEDREAM-PNG", "image/png", ai_provider.RAW_IMAGE, Decimal("0.035")


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def run_job(self, backend, extra):
        spec = mc.ALL["seedance"]
        q = SimpleNamespace(model=spec.model, api_usd=Decimal("0.52"), credits=120)
        with tempfile.TemporaryDirectory() as d:
            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage, jobs.backend = ResultStorage(d), backend
            jobs._strip_ref_audio = mock.AsyncMock()
            with mock.patch.object(web_jobs.WebJobs, "actual_credits", mock.AsyncMock(return_value=120)):
                return await jobs._provide_video_with({"prompt": "p", "id": "j"}, spec, q, {}, extra, None)

    async def test_refusal_is_retried_once_with_the_rendered_photo_and_cost_is_added(self):
        backend = Backend()
        result = await self.run_job(backend, {"first_frame": (b"orig", "image/jpeg")})
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(backend.bridged, [(b"orig", "image/jpeg")])
        self.assertEqual(backend.calls[1]["first_frame"], (b"SEEDREAM-PNG", "image/png", ai_provider.RAW_IMAGE))
        self.assertEqual(Decimal(str(result["usd"])), Decimal("0.435"))   # video 0.40 + Seedream 0.035
        self.assertFalse(result["estimated"])

    async def test_ref_image_is_bridged_too(self):
        backend = Backend()
        await self.run_job(backend, {"references": [("ref_image", (b"orig", "image/png")), ("ref_video", "https://x/clip.mp4")]})
        refs = backend.calls[1]["references"]
        self.assertEqual(refs[0][1][2], ai_provider.RAW_IMAGE)
        self.assertEqual(refs[1], ("ref_video", "https://x/clip.mp4"))

    async def test_second_refusal_and_failed_bridge_end_with_the_real_person_error(self):
        for backend in (Backend(refuse_times=2), Backend(bridge_fails=True)):
            with self.assertRaises(AIError) as ctx:
                await self.run_job(backend, {"first_frame": (b"orig", "image/jpeg")})
            self.assertEqual(web_jobs.classify_error(ctx.exception)[0], web_jobs.ERROR_REAL_PERSON)
            self.assertLessEqual(len(backend.calls), 2)   # never more than one retry

    async def test_text_to_video_and_other_models_are_not_bridged(self):
        backend = Backend()
        with self.assertRaises(AIError):
            await self.run_job(backend, {})
        self.assertEqual((len(backend.calls), backend.bridged), (1, []))


class PollGraceTests(unittest.IsolatedAsyncioTestCase):
    """The «takes longer than usual» plate used to appear after ~45 s: 15 quick status 5xx were enough for UnknownOutcome."""
    class Session:
        def __init__(self, failures):
            self.left = failures

        def get(self, *a, **k):
            outer = self

            class Ctx:
                async def __aenter__(self):
                    if outer.left > 0:
                        outer.left -= 1
                        return SimpleNamespace(status=503)
                    return SimpleNamespace(status=200, json=mock.AsyncMock(return_value={"status": "COMPLETED"}))

                async def __aexit__(self, *a):
                    return False
            return Ctx()

    async def test_short_status_outage_is_survived(self):
        import fal_client
        with mock.patch("asyncio.sleep", mock.AsyncMock()):
            await fal_client._wait(self.Session(40), "https://queue.fal.run/x/status", 1800, 3.0)   # 40 failures x 3 s = 2 min

    async def test_long_outage_still_goes_to_review(self):
        import fal_client
        with mock.patch("asyncio.sleep", mock.AsyncMock()), self.assertRaises(ai_provider.UnknownOutcome):
            await fal_client._wait(self.Session(10_000), "https://queue.fal.run/x/status", 1800, 3.0)


if __name__ == "__main__":
    unittest.main()
