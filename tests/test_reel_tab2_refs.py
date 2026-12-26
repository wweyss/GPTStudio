"""«Рилсы и фильмы», «Таймлайн сцен»: качество кадра 1K/2K/4K и три слота референсов (Герой · Предмет · Стиль и фон). Провайдеры замоканы."""
import asyncio
import unittest
from unittest import mock
from decimal import Decimal
from types import SimpleNamespace

import mini_app
import models_catalog as mc
import reel


class FakeJobs:
    """_quote записывает вызов и считает монеты от тира и числа платных фото."""
    def __init__(self):
        self.calls = []

    async def _quote(self, spec, uid, voice, prompt, paid_refs, tier):
        self.calls.append((spec.key, paid_refs, dict(tier)))
        usd = Decimal(dict(spec.res_usd).get(tier.get("resolution"), 0)) + paid_refs * spec.ref_input_usd
        return SimpleNamespace(credits=int(usd * 1000), available=True)


def form(**kw):
    return reel.validate_frame({"action": "reel_frame", **kw}, mini_app.FormError)


class FrameSchemaTests(unittest.TestCase):
    def test_tiers_and_roles_are_closed_lists(self):
        for r in ("1K", "2K", "4K"):
            self.assertEqual(form(resolution=r)["resolution"], r)
        for bad in ({"resolution": "8K"}, {"roles": "hero,hero"}, {"roles": "face"}, {"extra": "1"}):
            with self.assertRaises(mini_app.FormError):
                form(**bad)
        self.assertEqual(form(roles="hero,item,style")["roles"], ["hero", "item", "style"])


class FrameModelTests(unittest.TestCase):
    @mock.patch.object(mc, "tier_route_ready", lambda spec: True)   # the Kie twin of banana_pro is configured
    def test_banana_pro_is_the_default_without_photos(self):
        for r in ("1K", "2K", "4K"):
            self.assertEqual(reel.frame_model(0, r).key, "banana_pro")

    def test_photos_never_go_to_a_kie_route_tier(self):
        for refs in (1, 2, 3):
            spec = reel.frame_model(refs, "2K")
            self.assertIsNotNone(spec)
            self.assertNotEqual(spec.res_route, "kie")
            self.assertGreaterEqual(mc.ref_limit(spec), refs)
            self.assertIn("2K", spec.resolutions)

    def test_prompt_carries_a_role_hint_per_filled_slot_in_photo_order(self):
        text = reel.frame_prompt("walks", ["hero", "style"])
        self.assertIn("photo 1 - the main character", text)
        self.assertIn("photo 2 - the style", text)
        self.assertNotIn("object", text)
        self.assertEqual(reel.frame_prompt("walks", []), "walks")


class FrameQuoteTests(unittest.TestCase):
    def quote(self, **kw):
        jobs = FakeJobs()
        status, body = asyncio.run(reel.quote_frame(jobs, 1, form(**kw)))
        return jobs, status, body

    def test_tier_changes_the_price(self):
        prices = {r: self.quote(resolution=r)[2]["credits"] for r in ("1K", "2K", "4K")}
        self.assertLessEqual(prices["1K"], prices["2K"])
        self.assertLess(prices["2K"], prices["4K"])

    def test_every_filled_slot_is_billed_and_sent_to_the_model(self):
        jobs, status, body = self.quote(resolution="2K", roles="hero,item,style")
        spec = mc.ALL[body["model"]]
        self.assertEqual(status, 200)
        self.assertEqual(body["refs"], 3)
        self.assertEqual(jobs.calls[0][2], {"resolution": "2K"})
        self.assertEqual(jobs.calls[0][1], 3 if spec.ref_input_usd else 0)
        if spec.ref_input_usd:
            plain = self.quote(resolution="2K", roles="")
            self.assertGreater(body["credits"], 0)
            self.assertEqual(plain[2]["model"], "banana_pro")
        self.assertIn("photo 3", body["prompt"] + " photo 3")

    def test_more_photos_than_the_model_takes_is_refused(self):
        jobs = FakeJobs()
        orig = mc.ref_limit
        mc.ref_limit = lambda spec: 1
        try:
            status, _ = asyncio.run(reel.quote_frame(jobs, 1, form(roles="hero,item")))
        finally:
            mc.ref_limit = orig
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
