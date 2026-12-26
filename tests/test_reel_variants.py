"""«Рилсы и фильмы»: выбор из 2 вариантов кадра (variants / picks). Провайдеры замоканы: ничего платного не вызывается."""
import unittest

import mini_app
import reel
from test_reel import START, ReelBackend, ReelCase, WizardTests
from test_reel_story import StoryBackend
from test_sprint6_jobs import REAL_PNG


class MarkedBackend(StoryBackend):
    """Every drawn frame ends with its own number, so a test can tell which one was animated."""
    bible = None

    async def image(self, model, prompt, ratio, refs=None):
        out = await super().image(model, prompt, ratio, refs)
        self.drawn = getattr(self, "drawn", 0) + 1
        out.data = REAL_PNG + bytes([self.drawn])
        return out

    async def video(self, model, prompt, duration, resolution, first_frame=None, **kw):
        self.starts = getattr(self, "starts", []) + [first_frame[0][-1]]
        kw.pop("to_disk", None)
        return await super().video(model, prompt, duration, resolution, first_frame, **kw)


def fields(**extra):
    return {"action": "reel_draft", "request_id": "q", "prompt": "x", "ratio": "9:16", "count": "3", "model": "flux", **extra}


class VariantsTests(ReelCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend = self.jobs.backend = MarkedBackend()

    async def draft_two(self, **over):
        response = await self.post(self.form(**{"action": "reel_draft", "model": "flux", "prompt": "мальчик", "ratio": "9:16", "count": "3", "variants": "2", **over}))
        return response, await response.json()

    def test_variants_field_is_strict(self):
        self.assertEqual(reel.validate_form(fields(), mini_app.FormError)["variants"], 1)
        self.assertEqual(reel.validate_form(fields(variants="2"), mini_app.FormError)["variants"], 2)
        for bad in ("0", "3", "x", ""):
            with self.assertRaises(mini_app.FormError):
                reel.validate_form(fields(variants=bad), mini_app.FormError)

    async def test_two_variants_cost_twice_the_frames(self):
        one = await reel.quote_draft(self.jobs, START, reel.validate_form(fields(), mini_app.FormError))
        two = await reel.quote_draft(self.jobs, START, reel.validate_form(fields(variants="2"), mini_app.FormError))
        script, frame = one[0]["script"]["credits"], one[0]["keyframe"]["credits"]
        self.assertEqual(one[1], script + 3 * frame)
        self.assertEqual(two[1], script + 6 * frame)
        status, quoted = await WizardTests.quote(self, action="reel_draft", ratio="9:16", count="3", model="flux", variants="2")
        self.assertEqual((status, quoted["credits"]), (200, two[1]))

    async def test_anchor_price_applies_to_both_variants(self):
        form = reel.validate_form(fields(model="seedream55", variants="2"), mini_app.FormError)
        steps, total, _ = await reel.quote_draft(self.jobs, START, form)
        self.assertEqual(total, steps["script"]["credits"] + 2 * (steps["keyframe"]["credits"] + 2 * steps["keyframe_ref"]["credits"]))

    async def test_draft_makes_two_frames_per_scene_with_one_card_and_anchor(self):
        response, body = await self.draft_two(model="seedream55")
        self.assertEqual(response.status, 202, body)
        await self.settle()
        job = self.row(body["generation_id"])
        self.assertEqual(job["params"]["quote"]["total"], job["params"]["quote"]["total"])
        self.assertEqual(len(self.backend.images), 6)
        self.assertEqual(len(job["result"]["files"]), 6)
        meta = job["result"]["reel"]
        self.assertEqual((meta["variants"], len(meta["scenes"])), (2, 3))
        by_prompt = [p for _, p, _ in self.backend.images]
        self.assertEqual(by_prompt[0] + reel.VARIANT_HINT, by_prompt[1], "variant 2 is the same prompt with another framing")
        self.assertTrue(all("Consistent story" not in p for p in by_prompt) or meta["bible"] == {})
        refs = [r for _, _, r in self.backend.images]
        self.assertEqual([bool(r) for r in refs], [False, False, True, True, True, True], "scene 1 anchors scenes 2..N in both variants")

    async def test_legacy_draft_still_loads_with_one_frame_per_scene(self):
        response, body = await self.draft()
        await self.settle()
        draft = await reel.load_draft(self.jobs, self.row(body["generation_id"])["user_id"], body["generation_id"])
        self.assertEqual((draft.variants, len(draft[3])), (1, 3))
        meta = self.row(body["generation_id"])["result"]["reel"]
        meta.pop("variants")   # a draft made before the choice existed
        self.assertEqual(len((await reel.load_draft(self.jobs, self.row(body["generation_id"])["user_id"], body["generation_id"]))[3]), 3)

    async def test_picks_are_validated(self):
        response, body = await self.draft_two()
        await self.settle()
        draft = body["generation_id"]
        for bad, status in (("[1,2]", 400), ("[1,2,3]", 400), ("[0,1,1]", 400), ("[1,1,true]", 400), ("[1.0,1,1]", 400), ("nope", 400), ("[1,2,1,1,1,1,1]", 400)):
            response, out = await self.render(draft, picks=bad)
            self.assertEqual(response.status, status, (bad, out))
        legacy_response, legacy = await self.draft()
        await self.settle()
        response, out = await self.render(legacy["generation_id"], picks="[1,2,1]")
        self.assertEqual(response.status, 400, "a one-frame draft has no variant 2")

    async def test_render_animates_only_the_chosen_frames(self):
        response, body = await self.draft_two()
        await self.settle()
        response, out = await self.render(body["generation_id"], picks="[2,1,2]")
        self.assertEqual(response.status, 202, out)
        await self.settle()
        self.assertEqual(self.backend.starts, [2, 3, 6], "frames 2 (scene 1 v2), 3 (scene 2 v1), 6 (scene 3 v2)")
        status, one = await WizardTests.quote(self, action="reel_render", draft=body["generation_id"])
        self.assertEqual(self.row(out["generation_id"])["params"]["quote"]["total"], one["credits"], "the render price does not depend on the choice")

    async def test_render_without_picks_takes_the_first_variant(self):
        response, body = await self.draft_two()
        await self.settle()
        response, out = await self.render(body["generation_id"])
        self.assertEqual(response.status, 202, out)
        await self.settle()
        self.assertEqual(self.backend.starts, [1, 3, 5])


if __name__ == "__main__":
    unittest.main()
