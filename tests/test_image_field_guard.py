"""422 retry-without-field guard for image endpoints (fal.ai and Kie.ai): an optional field the schema rejects is dropped once; nothing else is."""
import os
import unittest
from unittest.mock import patch

import fal_client as fc
import kie_client
from ai_provider import AIError
from test_fal_provider import FakeSession, Resp, Q, ENV, job_routes, patched

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
FLUX_FAST = "blackforestlabs/flux-3.1/fast/text-to-image"


class TextResp(Resp):
    async def text(self):
        return self._body


def reject(field):
    return TextResp(422, '{"detail":[{"loc":["body","%s"],"msg":"unexpected value","type":"value_error"}]}' % field)


class DropRule(unittest.TestCase):
    def test_drops_only_the_named_optional_field(self):
        b = {"prompt": "x", "aspect_ratio": "4:5", "output_format": "png", "resolution": "1k"}
        self.assertEqual(fc.drop_rejected_field(b, 'loc ["body","aspect_ratio"]'), "aspect_ratio")
        self.assertEqual(b, {"prompt": "x", "output_format": "png", "resolution": "1k"})
        self.assertIsNone(fc.drop_rejected_field(b, "something else"))
        self.assertIsNone(fc.drop_rejected_field({"prompt": "x"}, "prompt is required"))   # never the prompt / references
        self.assertIsNone(fc.drop_rejected_field({"image_urls": ["u"], "image_size": {}}, "image_urls image_size"))

    def test_paid_tier_is_never_dropped(self):
        b = {"prompt": "x", "resolution": "2k"}
        self.assertIsNone(fc.drop_rejected_field(b, "resolution"))
        self.assertEqual(b["resolution"], "2k")
        self.assertEqual(fc.drop_rejected_field({"prompt": "x", "resolution": "1K"}, "resolution"), "resolution")


class FalGuard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)

    async def run_flux(self, submits, body=None):
        routes = job_routes(endpoint=FLUX_FAST, app="blackforestlabs/flux-3.1", result={"images": [{"url": "https://v3.fal.media/files/out"}]}, file=PNG)
        routes[("POST", f"{Q}/{FLUX_FAST}")] = submits + [routes[("POST", f"{Q}/{FLUX_FAST}")]]
        s = FakeSession(routes)
        _, b = fc.image_request(FLUX_FAST, "кот", "4:5")
        with patched(s):
            data, _ = await fc.run(FLUX_FAST, body or b, "images", "изображение", interval=0)
        return data, [c[2]["json"] for c in s.calls if c[0] == "POST"]

    async def test_flux_fast_retries_without_rejected_resolution(self):
        data, posts = await self.run_flux([reject("resolution")])
        self.assertEqual(data, PNG)
        self.assertEqual(len(posts), 2)
        self.assertIn("resolution", posts[0])
        self.assertNotIn("resolution", posts[1])
        self.assertEqual(posts[1]["aspect_ratio"], "4:5")

    async def test_two_fields_then_success_and_a_third_rejection_fails(self):
        _, posts = await self.run_flux([reject("aspect_ratio"), reject("resolution")])
        self.assertEqual(len(posts), 3)
        self.assertTrue(not {"aspect_ratio", "resolution"} & set(posts[2]))
        with self.assertRaises(AIError):
            await self.run_flux([reject("aspect_ratio"), reject("resolution"), reject("output_format")])

    async def test_priced_tier_rejection_fails_without_resending(self):
        _, body = fc.image_request("blackforestlabs/flux-3.1/text-to-image", "x", "1:1", resolution="2K")
        s = FakeSession({("POST", f"{Q}/blackforestlabs/flux-3.1/text-to-image"): reject("resolution")})
        with patched(s), self.assertRaises(AIError):
            await fc.run("blackforestlabs/flux-3.1/text-to-image", body, "images", "изображение", interval=0)
        self.assertEqual(len(s.calls), 1)

    async def test_non_image_runs_and_other_422_are_not_retried(self):
        for key, field in (("video", "resolution"), ("images", "prompt")):
            s = FakeSession({("POST", f"{Q}/{FLUX_FAST}"): reject(field)})
            with patched(s), self.assertRaises(AIError):
                await fc.run(FLUX_FAST, {"prompt": "x", "resolution": "1k"}, key, "x", interval=0)
            self.assertEqual(len(s.calls), 1)

    async def test_flux_dev_img2img_drops_strength(self):
        ep, body = fc.flux_request("x", "1:1", [(PNG, "image/png")])
        s = FakeSession({**job_routes(endpoint=ep, app="fal-ai/flux", result={"images": [{"url": "https://v3.fal.media/files/out"}]}, file=PNG),
                         ("POST", f"{Q}/{ep}"): [reject("strength"), job_routes(endpoint=ep, app="fal-ai/flux")[("POST", f"{Q}/{ep}")]]})
        async def same(b, session): return b

        with patched(s), patch.object(fc, "externalize_references", same):
            await fc.run(ep, body, "images", "изображение", interval=0)
        posts = [c[2]["json"] for c in s.calls if c[0] == "POST"]
        self.assertIn("strength", posts[0])
        self.assertNotIn("strength", posts[1])


class KieGuard(unittest.IsolatedAsyncioTestCase):
    async def run_kie(self, errors, label="изображение", payload=None):
        sent = []

        async def create(sess, model_id, body):
            sent.append(dict(body))
            if errors:
                code, msg = errors.pop(0)
                err = AIError("Сервис отклонил запрос.")
                err.status, err.raw = code, msg
                raise err
            return "task1"

        class Sess:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False

        async def wait(*a, **k): return ["https://x/y.png"]

        async def dl(*a, **k): return PNG

        with patch.object(kie_client, "media_route", lambda key: "nano-banana-3"), patch.object(kie_client, "session", lambda t: Sess()), \
                patch.object(kie_client, "create_task", create), patch.object(kie_client, "wait_task", wait), patch.object(kie_client, "download", dl):
            await kie_client.run_media("banana3", payload or {"prompt": "x", "aspect_ratio": "4:5", "resolution": "1K", "output_format": "png"}, label)
        return sent

    async def test_rejected_aspect_ratio_is_retried_without_it(self):
        sent = await self.run_kie([(422, "aspect_ratio is not valid")])
        self.assertEqual(len(sent), 2)
        self.assertNotIn("aspect_ratio", sent[1])
        self.assertIn("resolution", sent[1])

    async def test_priced_tier_video_and_unrelated_errors_fail(self):
        for errors, label, payload in (([(422, "resolution invalid")], "изображение", {"prompt": "x", "resolution": "4K"}),
                                       ([(422, "aspect_ratio invalid")], "видео", None),
                                       ([(422, "prompt too long")], "изображение", None)):
            with self.assertRaises(AIError):
                await self.run_kie(errors, label, payload)


if __name__ == "__main__":
    unittest.main()
