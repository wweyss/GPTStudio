"""«Рилсы и фильмы», вкладка «Сценарий из идеи»: модель оживления на шаге 1 и режим «Чистое видео (без титров)». Провайдеры замоканы."""
import unittest

import mini_app
import models_catalog as mc
import reel
from test_reel import START, ReelCase, WizardTests
from test_reel_story import StoryBackend


def draft_fields(**extra):
    return {"action": "reel_draft", "request_id": "q", "prompt": "x", "ratio": "9:16", "count": "3", "model": "flux", **extra}


def render_fields(**extra):
    return {"action": "reel_render", "request_id": "q", "draft": "6f0c5b0e-7a5e-4f0e-9c6e-3f3b9b1c1a11", **extra}


class SchemaTests(unittest.TestCase):
    def test_every_offered_model_is_sold_and_takes_a_start_frame(self):
        self.assertEqual({m["key"] for m in reel.video_choices()}, set(reel.VIDEO_CHOICES))
        for key in reel.VIDEO_CHOICES:
            self.assertIn("start_frame", mc.ALL[key].inputs, key)
        self.assertNotIn("kling45p_480", reel.VIDEO_CHOICES, "Kling 4.5 Preview (Kie) is text-only: it cannot animate a keyframe")

    def test_vmodel_is_a_closed_list(self):
        self.assertIsNone(reel.validate_form(draft_fields(), mini_app.FormError)["vmodel"])
        self.assertEqual(reel.validate_form(draft_fields(vmodel="seedance"), mini_app.FormError)["vmodel"], "seedance")
        for bad in ("kling45p_480", "flux", "nope"):
            with self.assertRaises(mini_app.FormError):
                reel.validate_form(draft_fields(vmodel=bad), mini_app.FormError)

    def test_pace_follows_the_model_and_the_script_prompt(self):
        self.assertIn("динамичный", reel.script_system(3, "9:16", None, "dynamic"))
        self.assertIn("плавный", reel.script_system(3, "9:16", None, "smooth"))
        self.assertEqual(reel.script_system(3, "9:16", None, None), reel.script_system(3, "9:16"))
        self.assertEqual(reel.script_system(3, "9:16", None, "x"), reel.script_system(3, "9:16"))

    def test_subs_is_strict_and_clean_forces_no_voice(self):
        self.assertTrue(reel.validate_form(render_fields(), mini_app.FormError)["subs"])
        clean = reel.validate_form(render_fields(subs="0", voice=mc.DEFAULT_VOICE), mini_app.FormError)
        self.assertEqual((clean["subs"], clean["voice"]), (False, reel.NO_VOICE))
        for bad in ("2", "", "true"):
            with self.assertRaises(mini_app.FormError):
                reel.validate_form(render_fields(subs=bad), mini_app.FormError)

    def test_estimate_schema(self):
        ok = reel.validate_estimate({"action": "reel_estimate", "model": "wan", "count": "3", "subs": "0"}, mini_app.FormError)
        self.assertEqual((ok["voice"], ok["count"]), (reel.NO_VOICE, 3))
        for bad in ({"model": "kling45p_480"}, {"model": "flux"}, {"count": "0"}, {"count": "7"}, {"subs": "x"}, {"draft": "x"}):
            with self.assertRaises(mini_app.FormError):
                reel.validate_estimate({"action": "reel_estimate", "model": "wan", "count": "3", **bad}, mini_app.FormError)


class FlowTests(ReelCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend = self.jobs.backend = StoryBackend()

    async def test_pace_reaches_the_script_and_is_frozen_in_the_job(self):
        fd = self.form(**{"action": "reel_draft", "model": "flux", "prompt": "кот", "ratio": "9:16", "count": "3", "vmodel": "veo31_fast_720_m"})
        response = await self.post(fd)
        body = await response.json()
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual(self.row(body["generation_id"])["params"]["pace"], "smooth")
        self.assertIn("плавный", self.backend.system)

    async def test_estimate_matches_the_real_render_quote_and_reserves_nothing(self):
        status, quoted = await WizardTests.quote(self, action="reel_estimate", model="wan", count="3", subs="1")
        self.assertEqual((status, self.paid()), (200, START))
        clean_status, clean = await WizardTests.quote(self, action="reel_estimate", model="wan", count="3", subs="0")
        self.assertEqual(clean_status, 200)
        self.assertLess(clean["credits"], quoted["credits"], "no narration: cheaper")
        self.assertEqual((await WizardTests.quote(self, action="reel_estimate", model="kling45p_480", count="3"))[0], 400)
        self.assertEqual((await WizardTests.quote(self, action="reel_estimate", model="wan", count="3", prompt="x"))[0], 400)

    async def test_clean_video_has_no_voice_no_subtitles_and_costs_less(self):
        draft = await self.ready_draft()
        full, body = await self.render(draft)
        self.assertEqual(full.status, 202, body)
        await self.settle()
        self.assertTrue(all(scene["text"] for scene in self.rendered[0]))
        draft = await self.ready_draft()
        response, clean = await self.render(draft, subs="0")
        self.assertEqual(response.status, 202, clean)
        self.assertLess(clean["credits"], body["credits"])
        row = self.row(clean["generation_id"])
        self.assertEqual((row["params"]["subs"], row["params"]["voice"], row["params"]["quote"]["steps"]["tts"]), (False, "none", []))
        await self.settle()
        scenes, music, _ = self.rendered
        self.assertEqual([x["text"] for x in scenes], ["", "", ""])
        self.assertEqual([x["narration"] for x in scenes], [None] * 3)
        self.assertTrue(music, "music stays")
        self.assertEqual(self.row(clean["generation_id"])["status"], "succeeded")

    async def test_old_jobs_without_subs_keep_their_subtitles(self):
        draft = await self.ready_draft()
        response, body = await self.render(draft, voice="none")
        await self.settle()
        self.assertEqual(response.status, 202, body)
        self.assertTrue(all(scene["text"] for scene in self.rendered[0]), "«Без озвучки» alone keeps the subtitles")


if __name__ == "__main__":
    unittest.main()
