"""Kie-only models (Kling 4.5 Preview, PixVerse V7, Qwen Image 3, upscale), live-verified payloads and the photo-editor step chain."""
import os
import unittest
from decimal import Decimal
from unittest import mock

import kie_client
import mini_app
import models_catalog as mc
from web_jobs import WebJobs

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


class KiePayloadTests(unittest.TestCase):
    def test_payloads_follow_the_live_schemas(self):
        self.assertEqual(kie_client.video_payload("kling-4.5-preview/text-to-video", "кот", 5, "1080p", True),
                         {"prompt": "кот", "duration": 5, "aspect_ratio": "auto", "resolution": "1080p"})   # audio is always on: no switch
        self.assertEqual(kie_client.video_payload("pixverse-v7/text-to-video", "кот", 10, "720p", True),
                         {"prompt": "кот", "duration": 10, "quality": "720p", "aspect_ratio": "16:9", "generate_audio_switch": True})
        self.assertEqual(kie_client.video_payload("wan/3-0-video", "кот", 5, "480p", False)["resolution"], "480P")
        self.assertIs(kie_client.video_payload("wan/3-0-video", "кот", 5, "480p", False)["audio"], False)
        self.assertEqual(kie_client.video_payload("other/model", "кот", 5, "720p", True), {"prompt": "кот", "duration": "5", "resolution": "720p", "generate_audio": True})
        self.assertEqual(kie_client.image_payload("qwen3/text-to-image", "кот", "4:5"), {"prompt": "кот", "image_size": "3:4", "resolution": "1K", "output_format": "png"})
        self.assertEqual(kie_client.upscale_payload("https://x/y", 2), {"image_url": "https://x/y", "upscale_factor": "2"})   # the schema enum is a STRING

    def test_default_routes_need_a_key_and_the_admin_id_wins(self):
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "", "KIE_MEDIA_MODELS": ""}):
            self.assertIsNone(kie_client.media_route("kling45p_5"))
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": ""}):
            self.assertEqual(kie_client.media_route("kling45p_5"), "kling-4.5-preview/text-to-video")
            self.assertEqual(kie_client.media_route("edit_upscale"), "kie/image-upscale")
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"pixverse7_5":"pixverse-v7/other"}'}):
            self.assertEqual(kie_client.media_route("pixverse7_5"), "pixverse-v7/other")


class KieCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_kie_only_slots_are_sellable_only_with_a_kie_route(self):
        for key, usd in (("kling45p_5", "0.885"), ("pixverse7_10", "0.71"), ("qwen_image3", "0.024"), ("edit_upscale", "0.02")):
            spec = mc.ALL[key]
            self.assertEqual(spec.provider, "kie")
            with mock.patch.dict(os.environ, {"KIE_API_KEY": "", "KIE_MEDIA_MODELS": ""}):
                self.assertFalse((await mc.quote(spec, {}, Decimal(90), {})).available, key)
            with mock.patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": ""}):
                q = await mc.quote(spec, {}, Decimal(90), {})
                self.assertTrue(q.available and q.credits > 0, key)
                self.assertEqual(q.api_usd, Decimal(usd), key)

    def test_kie_video_takes_no_start_frame_and_upscale_is_not_a_picker_tier(self):
        self.assertEqual(mc.ref_limit(mc.ALL["kling45p_5"]), 0)
        self.assertNotIn("upscale", mc.PICKER_TIERS)
        self.assertTrue(mc.edit_tier_enabled("upscale"))
        self.assertEqual(mc.default_edit_tier(), "speed")


class EditChainTests(unittest.TestCase):
    def test_chain_rules(self):
        self.assertEqual(mc.parse_edit_chain("rmbg"), ["rmbg"])
        self.assertEqual(mc.parse_edit_chain("rmbg,anime"), ["rmbg", "anime"])
        self.assertEqual(mc.parse_edit_chain("upscale"), ["upscale"])
        for bad in ("", "rmbg,", "rmbg,rmbg", "rmbg,hd,erase,anime", "rmbg,hd", "hd,anime", "rmbg,upscale", "rmbg,clothes", "clothes,face", "nope", "rmbg,nope", None):
            self.assertIsNone(mc.parse_edit_chain(bad), bad)
        self.assertIsNone(mc.parse_edit_chain("rmbg,anime", browser=False))   # the Telegram flows keep one scenario
        self.assertIsNone(mc.parse_edit_chain("upscale", browser=False))

    def test_units_and_label_of_a_chain(self):
        spec = mc.EDIT_TIERS["speed"]
        form = {"action": "photo_edit", "edit_preset": "rmbg,anime", "count": 1}
        self.assertEqual(WebJobs.units(spec, form), 2)                       # one reservation = one unit per step
        self.assertEqual(WebJobs.units(spec, {**form, "edit_preset": "rmbg,anime,erase"}), 3)
        self.assertIsNone(WebJobs.units(spec, {**form, "count": 2}))         # a chain is never combined with a batch
        self.assertIsNone(WebJobs.units(mc.EDIT_TIERS["upscale"], {**form, "edit_preset": "upscale", "count": 4}))
        self.assertEqual(WebJobs.units(spec, {**form, "edit_preset": "anime"}), 1)
        self.assertIsNone(WebJobs.units(spec, {**form, "edit_preset": "rmbg,upscale"}))
        self.assertIn("Удалить фон", WebJobs.label(spec, form))
        self.assertIn("Аниме", WebJobs.label(spec, form))

    def _form(self, **extra):
        base = {"action": "photo_edit", "request_id": "req-12345678", "prompt": "", "edit_tier": "speed", "edit_preset": "rmbg,anime"}
        return mini_app.validate_form({**base, **extra}, [PNG], browser=True)

    def test_form_validation(self):
        with mock.patch("ai_provider.sniff_image_mime", return_value="image/png"):
            self.assertEqual(self._form()["edit_preset"], "rmbg,anime")
            self.assertEqual(self._form(edit_tier="upscale", edit_preset="upscale")["edit_tier"], "upscale")
            for bad in ({"edit_preset": "rmbg,upscale"}, {"edit_preset": "upscale"}, {"edit_tier": "upscale"}, {"edit_preset": "clothes,face"}, {"edit_preset": "rmbg,rmbg"}):
                with self.assertRaises(mini_app.FormError, msg=str(bad)):
                    self._form(**bad)
            with self.assertRaises(mini_app.FormError):   # a chain edits ONE photo
                mini_app.validate_form({"action": "photo_edit", "request_id": "req-12345678", "prompt": "", "edit_tier": "speed", "edit_preset": "rmbg,anime"}, [PNG, PNG], browser=True)
            with self.assertRaises(mini_app.FormError):   # Telegram Mini App: a single scenario only
                mini_app.validate_form({"action": "photo_edit", "request_id": "req-12345678", "prompt": "", "edit_tier": "speed", "edit_preset": "rmbg,anime"}, [PNG], browser=False)


class _Out:
    def __init__(self, data):
        self.data, self.filename = data, "r.png"


class _Backend:
    def __init__(self, fail_at=None):
        self.systems, self.inputs, self.fail_at, self.links = [], [], fail_at, []

    async def edit(self, model, system, photos):
        if self.fail_at == len(self.systems):
            raise RuntimeError("provider down")
        self.systems.append(system)
        self.inputs.append(photos[0][0])
        return _Out(PNG + bytes([len(self.systems)]))

    async def vmodel(self, model, links, prompt="", **kw):   # VModel serves the `rmbg` / `erase` steps of a chain
        self.vmodel_calls = getattr(self, "vmodel_calls", []) + [(model, links)]
        self.inputs.append(b"vmodel")
        return _Out(PNG + b"v")

    async def upscale(self, link):
        self.links.append(link)
        return _Out(PNG + b"u")


class _Storage:
    def save(self, data, mime):
        return "key"

    def delete(self, key):
        pass


class ChainExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test"})
        env.start()
        self.addCleanup(env.stop)

    def jobs(self, backend):
        import asyncio
        obj = WebJobs.__new__(WebJobs)
        obj._api_slots, obj.backend, obj.storage = asyncio.Semaphore(2), backend, _Storage()
        return obj

    async def test_steps_run_one_after_another_and_are_charged_once_per_step(self):
        backend = _Backend()
        q = mock.Mock(credits=7, api_usd=Decimal("0.025"), model="m")
        out = await self.jobs(backend)._edit_chain({"prompt": ""}, q, ["anime", "rmbg"], [(PNG, "image/png")])
        self.assertEqual(out["stored"]["final"], 14)                       # never more than the reservation: 7 x 2 steps
        self.assertEqual(out["usd"], Decimal("0.050"))
        self.assertEqual(len(backend.systems), 1)                          # `anime` runs on the LLM ...
        self.assertEqual([m for m, _ in backend.vmodel_calls], [mc.BG_REMOVE_MODEL])   # ... `rmbg` on VModel, on the RESULT of step 1
        self.assertTrue(backend.vmodel_calls[0][1]["ref_image"].startswith("https://example.test/api/public/job-input/"))

    async def test_a_failing_step_fails_the_whole_job_so_nothing_is_charged(self):
        backend = _Backend(fail_at=0)
        q = mock.Mock(credits=7, api_usd=Decimal("0.025"), model="m")
        with self.assertRaises(RuntimeError):
            await self.jobs(backend)._edit_chain({"prompt": ""}, q, ["anime", "rmbg"], [(PNG, "image/png")])

    async def test_upscale_needs_a_signed_link(self):
        backend = _Backend()
        q = mock.Mock(credits=3, api_usd=Decimal("0.02"), model="kie/image-upscale")
        params = {"inputs": [{"key": "abc", "mime": "image/png"}]}
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": ""}):
            with self.assertRaises(Exception):
                await self.jobs(backend)._provide_upscale({}, mc.UPSCALE, q, params)
        self.assertEqual(backend.links, [])
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40}):
            out = await self.jobs(backend)._provide_upscale({}, mc.UPSCALE, q, params)
        self.assertTrue(backend.links[0].startswith("https://") and "/api/public/job-input/" in backend.links[0])
        self.assertLessEqual(out["stored"]["final"], 3)


if __name__ == "__main__":
    unittest.main()
