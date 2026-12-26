"""«Таймлайн сцен»: 1 / 2 / 3 кадра в сцене и движение камеры. Провайдеры и ffmpeg замоканы."""
import unittest
from unittest import mock

import mini_app
import models_catalog as mc
import reel
import video_stitch
from test_reel import COINS, MP4, START, TimelineCase, scene_models
from test_sprint6_jobs import REAL_PNG

OK = "seedance"                                    # takes a last frame
NO_END = next(k for k in scene_models() if mc.ALL[k].model not in mc.END_FRAME_MODELS)   # start frame only (Kie Kling 4.5 and the like)


def check(**kw):
    return reel.validate_form({"action": "reel_scene", "request_id": "r", "prompt": "кот", "ratio": "9:16", "model": OK, **kw}, mini_app.FormError)


class SchemaTests(unittest.TestCase):
    def test_defaults_and_closed_lists(self):
        self.assertEqual((check()["keyframes"], check()["camera"]), (1, ""))
        for n in ("1", "2", "3"):
            self.assertEqual(check(keyframes=n)["keyframes"], int(n))
        for cam in reel.CAMERA:
            self.assertEqual(check(camera=cam)["camera"], cam)
        for bad in ({"keyframes": "4"}, {"keyframes": "0"}, {"camera": "zoom"}):
            with self.assertRaises(mini_app.FormError):
                check(**bad)

    def test_models_without_a_last_frame_are_refused_for_2_and_3_not_downgraded(self):
        for n in ("2", "3"):
            with self.assertRaises(mini_app.FormError) as ctx:
                check(model=NO_END, keyframes=n)
            self.assertIn("Seedance 2.5, Veo 3.1 и HappyWan", str(ctx.exception))
        self.assertEqual(check(model=NO_END, keyframes="1")["keyframes"], 1)
        for key in ("wan", "seedance", "veo31_fast_720_m"):
            self.assertEqual(check(model=key, keyframes="3")["model"], key)

    def test_clip_count(self):
        self.assertEqual([reel.clip_count({"keyframes": n}) for n in (1, 2, 3)], [1, 1, 2])


class MultishotCase(TimelineCase):
    async def asyncSetUp(self):
        self.calls, self.concat = [], None

        async def concat(paths, out_path):
            self.concat = list(paths)
            with open(out_path, "wb") as handle:
                handle.write(MP4 + b"scene")

        patch = mock.patch.object(video_stitch, "concat_files", mock.AsyncMock(side_effect=concat))
        patch.start()
        self.addCleanup(patch.stop)
        await super().asyncSetUp()
        original = self.backend.video

        async def video(model, prompt, duration, resolution, first_frame=None, on_request=None, resume=None, ratio=None, audio=False, last_frame=None):
            self.calls.append({"prompt": prompt, "first": first_frame, "last": last_frame})
            return await original(model, prompt, duration, resolution, first_frame=first_frame, on_request=on_request, resume=resume, ratio=ratio, audio=audio)

        self.backend.video = video

    def frames(self, count, **over):
        fd = self.form(action="reel_scene", model=OK, prompt="кот идёт", ratio="9:16", **over)
        for n in range(count):
            fd.add_field("images[]", REAL_PNG, filename=f"f{n}.png", content_type="image/png")
        return fd


class KeyframeFlowTests(MultishotCase):
    async def test_one_keyframe_is_one_clip_and_never_sends_a_last_frame(self):
        response = await self.post(self.frames(1, keyframes="1"))
        body = await response.json()
        self.assertEqual((response.status, body["credits"]), (202, COINS["video"]))
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNotNone(self.calls[0]["first"])
        self.assertIsNone(self.calls[0]["last"])

    async def test_two_keyframes_are_one_clip_with_a_last_frame_and_the_camera_hint(self):
        response = await self.post(self.frames(2, keyframes="2", camera="orbit"))
        body = await response.json()
        self.assertEqual((response.status, body["credits"]), (202, COINS["video"]))
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNotNone(self.calls[0]["first"])
        self.assertIsNotNone(self.calls[0]["last"])
        self.assertIn(reel.CAMERA["orbit"], self.calls[0]["prompt"])
        self.assertTrue(self.calls[0]["prompt"].startswith("кот идёт"))
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"], row["result"]["reel"]["keyframes"]), ("succeeded", COINS["video"], 2))
        self.assertIsNone(self.concat)

    async def test_three_keyframes_make_two_transition_clips_joined_into_one_segment(self):
        response = await self.post(self.frames(3, keyframes="3"))
        body = await response.json()
        self.assertEqual((response.status, body["credits"]), (202, 2 * COINS["video"]))   # exact stage-2 price up front
        await self.settle()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0]["last"], self.calls[1]["first"])   # F2 closes clip one and opens clip two
        self.assertNotEqual(self.calls[0]["first"], None)
        self.assertIsNotNone(self.calls[1]["last"])
        self.assertEqual(len(self.concat), 2)
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"], len(row["result"]["files"])), ("succeeded", 2 * COINS["video"], 1))
        self.assertEqual(self.paid(), START - 2 * COINS["video"])

    async def test_missing_keyframes_are_refused_and_nothing_is_reserved(self):
        for count in (1, 2):
            response = await self.post(self.frames(count, keyframes="3"))
            self.assertEqual(response.status, 400)
        self.assertEqual(self.paid(), START)

    async def test_unsupported_model_is_refused_server_side(self):
        response = await self.post(self.form(action="reel_scene", model=NO_END, prompt="кот", ratio="9:16", keyframes="2"))
        self.assertEqual(response.status, 400)
        self.assertEqual(self.paid(), START)

    async def test_a_failed_second_clip_returns_the_whole_reserve(self):
        self.backend.fail = {"video2"}
        response = await self.post(self.frames(3, keyframes="3"))
        body = await response.json()
        await self.settle()
        self.assertEqual((self.row(body["generation_id"])["status"], self.paid()), ("failed", START))

    async def test_quote_endpoint_prices_one_two_and_three(self):
        prices = []
        for n in ("1", "2", "3"):
            r = await self.client.post("/api/web/reel/quote", json={"action": "reel_scene", "prompt": "quote", "model": OK, "ratio": "9:16", "keyframes": n},
                                       headers={**__import__("test_sprint6").ORIGIN, "X-CSRF-Token": self.csrf_value})
            prices.append((await r.json())["credits"])
        self.assertEqual(prices, [COINS["video"], COINS["video"], 2 * COINS["video"]])


if __name__ == "__main__":
    unittest.main()
