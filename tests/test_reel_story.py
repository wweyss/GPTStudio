"""«Рилсы и фильмы»: карточка истории (bible), опорный первый кадр, смены плана (shot), готовые истории (PRESETS) и обрезка клипов
под диктора. Провайдеры и ffmpeg замоканы: ничего платного не вызывается."""
import json
import os
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

import mini_app
import models_catalog as mc
import reel
import video_stitch
from ai_provider import AIError
from test_reel import START, ReelBackend, ReelCase, WizardTests
from test_sprint6_jobs import MP4, REAL_PNG

BIBLE = {"hero": "red-haired boy, 8 y.o.", "outfit": "yellow raincoat", "world": "rainy old town", "light": "warm dusk"}
SHOTS = [{"visual": f"мальчик идёт по двору {i}", "shot": f"1) wide, 2) close-up {i}", "narration": f"Кадр {i}."} for i in range(1, 4)]


class StoryBackend(ReelBackend):
    scenes, bible = SHOTS, BIBLE

    async def reel_script(self, spec, q, system, prompt):
        self.system = system
        await self._step("script", None)
        data = {"scenes": self.scenes, **({"bible": self.bible} if self.bible else {})}
        return json.dumps(data, ensure_ascii=False), Decimal("0.001"), False

    async def video(self, model, prompt, duration, resolution, first_frame=None, on_request=None, resume=None, ratio=None, audio=False):
        self.prompts = getattr(self, "prompts", []) + [prompt]
        return await super().video(model, prompt, duration, resolution, first_frame, on_request, resume, ratio, audio)


class ParseTests(unittest.TestCase):
    def script(self, **extra):
        return json.dumps({"scenes": SHOTS, **extra}, ensure_ascii=False)

    def test_bible_is_parsed_and_trimmed(self):
        card = reel.parse_bible("```json\n" + self.script(bible={**BIBLE, "light": "x" * 500, "junk": "no"}) + "\n```")
        self.assertEqual(set(card), set(reel.BIBLE_KEYS))
        self.assertEqual(len(card["light"]), reel.MAX_BIBLE)

    def test_legacy_script_without_a_bible_or_shots_still_works(self):
        legacy = json.dumps({"scenes": [{"visual": "кот", "narration": "Привет."}]}, ensure_ascii=False)
        self.assertEqual(reel.parse_bible(legacy), {})
        self.assertEqual(reel.parse_script(legacy, 3), [{"visual": "кот", "narration": "Привет."}])
        for bad in ('{"scenes":[{"visual":"a","narration":"b"}],"bible":"text"}', '{"scenes":[{"visual":"a","narration":"b"}],"bible":[1]}', "no json"):
            self.assertEqual(reel.parse_bible(bad), {})
        self.assertEqual(reel.bible_prefix({}) + reel.bible_prefix(None) + reel.bible_prefix("x"), "")

    def test_shot_is_kept_and_capped(self):
        scenes = reel.parse_script(self.script(), 3)
        self.assertEqual(scenes[0]["shot"], "1) wide, 2) close-up 1")
        long = json.dumps({"scenes": [{"visual": "a", "narration": "b", "shot": "s" * 900}]})
        self.assertEqual(len(reel.parse_script(long, 1)[0]["shot"]), reel.MAX_SHOT)
        self.assertNotIn("shot", reel.parse_script(json.dumps({"scenes": [{"visual": "a", "narration": "b", "shot": 5}]}), 1)[0])

    def test_prompts_carry_the_card_and_the_camera_plan(self):
        self.assertTrue(reel.styled("кот", "pixar", BIBLE).startswith("Consistent story: red-haired boy"))
        self.assertEqual(reel.styled("кот", None, None), "кот")
        text = reel.motion_prompt(SHOTS[0], BIBLE)
        self.assertIn("yellow raincoat", text)
        self.assertTrue(text.endswith("Camera: 1) wide, 2) close-up 1"))
        capped = reel.motion_prompt({"visual": "в" * 2000, "shot": "1) wide"}, BIBLE, 300)
        self.assertLessEqual(len(capped), 300)
        self.assertTrue(capped.endswith("Camera: 1) wide"))
        self.assertEqual(reel.motion_prompt({"visual": "кот"}), "кот")

    def test_system_asks_for_the_card_and_the_camera_plan(self):
        system = reel.script_system(3, "9:16")
        for part in ('"bible"', '"shot"', "2–3"):
            self.assertIn(part, system)


class AnchorTests(ReelCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend = self.jobs.backend = StoryBackend()

    async def draft_with(self, hero=False, **over):
        fd = self.form(**{"action": "reel_draft", "model": None, "prompt": "мальчик", "ratio": "9:16", "count": "3", **over})
        if hero:
            fd.add_field("images", REAL_PNG, filename="hero.png", content_type="image/png")
        response = await self.post(fd)
        return response, await response.json()

    async def test_scene_one_is_the_reference_of_the_next_scenes(self):
        response, body = await self.draft_with(model="seedream55", genre="pixar")
        self.assertEqual(response.status, 202, body)
        await self.settle()
        refs = [r for _, _, r in self.backend.images]
        self.assertIsNone(refs[0])
        self.assertEqual([[mime for _, mime in r] for r in refs[1:]], [["image/png"], ["image/png"]])
        reel_meta = self.row(body["generation_id"])["result"]["reel"]
        self.assertEqual((reel_meta["bible"], reel_meta["anchor"]), (BIBLE, True))
        for _, prompt, _ in self.backend.images:
            self.assertIn("Consistent story: red-haired boy", prompt)
        self.assertEqual(reel_meta["scenes"], SHOTS, "the saved script text is not changed by the card")

    async def test_quote_prices_the_reference_like_the_charge(self):
        status, quoted = await WizardTests.quote(self, action="reel_draft", ratio="9:16", count="3", model="seedream55")
        self.assertEqual(status, 200, quoted)
        self.assertIn(("seedream55", 1), self.backend.quoted)
        response, body = await self.draft_with(model="seedream55")
        job = self.row(body["generation_id"])
        steps, total, _ = await reel.quote_draft(self.jobs, job["user_id"], reel.validate_form(
            {"action": "reel_draft", "request_id": "q", "prompt": "x", "ratio": "9:16", "count": "3", "model": "seedream55"}, mini_app.FormError))
        self.assertEqual(set(steps), {"script", "keyframe", "keyframe_ref"})
        self.assertEqual(total, steps["script"]["credits"] + steps["keyframe"]["credits"] + 2 * steps["keyframe_ref"]["credits"])
        self.assertEqual((job["params"]["quote"]["total"], quoted["credits"]), (total, total))

    async def test_no_anchor_without_a_reference_model_or_with_the_users_own_hero(self):
        response, body = await self.draft_with(model="flux")
        await self.settle()
        self.assertEqual([r for _, _, r in self.backend.images], [None] * 3)
        self.assertFalse(self.row(body["generation_id"])["result"]["reel"]["anchor"])
        self.backend.images = []
        response, body = await self.draft_with(hero=True)
        await self.settle()
        self.assertEqual(len({len(r) for _, _, r in self.backend.images}), 1, "the hero photo alone, no anchor on top")
        self.assertNotIn("keyframe_ref", self.row(body["generation_id"])["params"]["quote"]["steps"])

    async def test_legacy_script_without_a_card_makes_plain_prompts(self):
        self.backend.bible, self.backend.scenes = None, [{"visual": "кот", "narration": "Привет."}]
        response, body = await self.draft_with(count="1")
        await self.settle()
        self.assertEqual(self.backend.images[0][1], "кот")
        self.assertEqual(self.row(body["generation_id"])["result"]["reel"]["bible"], {})

    async def test_render_sends_visual_and_shot_with_the_card(self):
        response, body = await self.draft_with()
        await self.settle()
        draft = body["generation_id"]
        response, body = await self.render(draft)
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual(len(self.backend.prompts), 3)
        for prompt, scene in zip(self.backend.prompts, SHOTS):
            self.assertIn("yellow raincoat", prompt)
            self.assertIn(scene["visual"], prompt)
            self.assertIn("Camera: " + scene["shot"], prompt)

    async def test_an_old_draft_renders_with_plain_prompts(self):
        response, body = await self.draft_with()
        await self.settle()
        meta = self.row(body["generation_id"])["result"]["reel"]
        meta.pop("bible")
        for scene in meta["scenes"]:
            scene.pop("shot")
        response, body = await self.render(body["generation_id"])
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual(self.backend.prompts, [s["visual"] for s in SHOTS])


class PresetTests(ReelCase):
    def test_five_valid_presets(self):
        self.assertEqual(len(reel.PRESETS), 5)
        for key, item in reel.PRESETS.items():
            form = reel.validate_form({"action": reel.DRAFT, "request_id": "q", "prompt": item["idea"], "ratio": item["ratio"],
                                       "count": str(item["count"]), "genre": item["genre"]}, mini_app.FormError)
            self.assertEqual(form, {**form, "count": item["count"]})
            self.assertIn(item["genre"], reel.GENRES, key)
            self.assertTrue(reel.scene_model_ok(mc.ALL.get(item["video"])), key)
            self.assertTrue(1 <= item["count"] <= reel.MAX_SCENES and item["ratio"] in reel.FORMATS and len(item["idea"]) <= reel.MAX_IDEA)
            self.assertEqual(reel.preset_form(key)["count"], item["count"])
        self.assertIsNone(reel.preset_form("nope"))
        self.assertEqual([p["count"] for p in reel.PRESETS.values()], [4, 4, 3, 3, 3])

    async def test_endpoint_returns_cards_with_live_prices(self):
        await self.csrf()
        response = await self.client.get("/api/web/reel/presets")
        body = await response.json()
        self.assertEqual(response.status, 200, body)
        self.assertEqual([p["key"] for p in body["presets"]], list(reel.PRESETS))
        for card in body["presets"]:
            self.assertGreater(card["credits"], 0)
            self.assertEqual(card["video"], reel.PRESETS[card["key"]]["video"])
        self.assertEqual(self.paid(), START, "a quote reserves nothing")

    async def test_guest_gets_cards_without_prices(self):
        cards = await reel.preset_quotes(self.jobs, None)
        self.assertEqual(len(cards), 5)
        self.assertEqual({c["credits"] for c in cards}, {None})

    async def test_a_preset_runs_through_the_normal_flow(self):
        item = reel.PRESETS["noir"]
        response, body = await self.draft(prompt=item["idea"], ratio=item["ratio"], count=str(item["count"]), genre=item["genre"])
        self.assertEqual(response.status, 202, body)
        await self.settle()
        response, body = await self.render(body["generation_id"], model=item["video"])
        self.assertEqual(response.status, 202, body)


class TrimTests(unittest.IsolatedAsyncioTestCase):
    def test_scene_length_follows_the_narration(self):
        self.assertAlmostEqual(video_stitch.scene_seconds(5.0, 2.0), 2.4)
        self.assertAlmostEqual(video_stitch.scene_seconds(5.0, 7.0), 7.4)      # a longer narration holds the last frame
        self.assertEqual(video_stitch.scene_seconds(5.0, 0.0), 5.0)           # no narration: the whole clip
        self.assertEqual(video_stitch.scene_seconds(5.0, 0.2), video_stitch.REEL_MIN_SCENE)
        self.assertEqual(video_stitch.scene_seconds(1.0, 0.2), 1.0)

    def test_zoom_alternates(self):
        push, pull = video_stitch.zoom_filter(0, 1080, 1920, 2.4), video_stitch.zoom_filter(1, 1080, 1920, 2.4)
        self.assertIn("min(zoom+", push)
        self.assertIn("if(eq(on,1)", pull)
        self.assertIn("s=1080x1920", push)

    async def test_clip_is_trimmed_to_the_narration_and_zoomed(self):
        graphs, durations = [], {"a.mp4": 5.0, "b.mp4": 5.0, "v.mp3": 2.0}

        async def fake(*args, timeout=None, cwd=None):
            if "-filter_complex" in args:
                graphs.append(args[args.index("-filter_complex") + 1])
            with open(os.path.join(cwd, args[-1]), "wb") as handle:
                handle.write(b"data")

        async def probe(path):
            return {"duration": durations[os.path.basename(path)], "video": True, "audio": True}

        scenes = [{"video": "a.mp4", "narration": "v.mp3", "text": "Раз"}, {"video": "b.mp4", "narration": "v.mp3", "text": "Два"}]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", fake), mock.patch.object(video_stitch, "probe", probe):
            total = await video_stitch.render_reel(scenes, None, os.path.join(tmp, "o.mp4"), "9:16")
        self.assertAlmostEqual(total, 4.8, places=3)
        self.assertIn("trim=duration=2.400", graphs[0])
        self.assertIn("min(zoom+", graphs[0])
        self.assertIn("if(eq(on,1)", graphs[1])
        self.assertLess(graphs[0].index("zoompan"), graphs[0].index("subtitles"), "the zoom never moves the subtitles")


if __name__ == "__main__":
    unittest.main()
