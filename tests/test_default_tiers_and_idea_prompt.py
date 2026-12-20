"""Entry-tier defaults of multi-tier models and full Idea prompts in the public trend payload."""
import re
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import models_catalog as mc
import web_platform
from pricing import fixed_price

ROOT = Path(__file__).resolve().parents[1]


class EntryTierTests(unittest.TestCase):
    def test_first_resolution_tier_is_the_cheapest(self):
        for spec in mc.CATALOG:
            if spec.kind != "image" or not spec.res_usd:
                continue
            usd = [Decimal(str(u)) for _, u in spec.res_usd]
            self.assertEqual(usd[0], min(usd), spec.key)   # the composer opens on resolutions[0] (activeRes)

    def test_video_family_defaults_to_the_entry_quality(self):
        for group, res in (("wan", "480p"), ("seedance", "480p")):
            slots = [s for s in mc.CATALOG if s.group == group and s.kind == "video"]
            self.assertEqual(slots[0].resolution, res, group)   # collapseGroups opens the first slot of the group
            fives = [s for s in slots if s.duration == 5 or not s.duration]
            prices = [fixed_price(s.fallback_usd, 85, s.category) for s in fives]
            self.assertEqual(prices[0], min(prices), group)


class NanoBananaProTierTests(unittest.TestCase):
    def test_tiers_costs_and_coin_prices(self):
        import kie_client
        from margin_watchdog import evaluate
        from test_margin_watchdog import operation
        spec = mc.ALL["banana_pro"]
        self.assertEqual([(t, str(u)) for t, u in spec.res_usd], [("1K", "0.09"), ("2K", "0.09"), ("4K", "0.12")])
        self.assertEqual(spec.res_route, "kie")
        self.assertEqual(kie_client.KNOWN_IMAGE_ROUTES["banana_pro"], "nano-banana-pro")
        self.assertEqual(kie_client.KNOWN_KIE_COSTS["banana_pro"], {"1K": "0.09", "2K": "0.09", "4K": "0.12"})
        prices = {t: fixed_price(u, 85, spec.category) for t, u in spec.res_usd}
        self.assertEqual(prices, {"1K": 155, "2K": 155, "4K": 207})
        self.assertEqual(fixed_price(spec.fallback_usd, 85, spec.category), 231)   # no Kie route / reference photos: the OpenRouter flat price
        for usd, cbr in ((u, c) for _, u in spec.res_usd for c in (70, 85, 120)):
            row = evaluate(operation(credits_charged=fixed_price(usd, cbr, spec.category), api_usd=usd), Decimal(cbr))
            self.assertNotIn("low_margin", row["anomalies"])
        self.assertEqual(kie_client.image_payload("nano-banana-pro", "кот", "16:9", "4K"),
                         {"prompt": "кот", "output_format": "png", "resolution": "4K", "aspect_ratio": "16:9"})

    def test_paid_only_and_known_margin(self):
        import pricing
        self.assertIn("image_value", pricing.PAID_ONLY_CATEGORIES)
        self.assertEqual(pricing.MARGINS["image_value"], Decimal("0.38"))


class PublicIdeaPromptTests(unittest.TestCase):
    def row(self, prompt):
        return {"id": "1", "model_slot": "banana3", "prompt": prompt, "result": {"files": [{"mime": "image/png"}]}}

    def test_long_idea_prompt_is_not_truncated(self):
        stub = SimpleNamespace(before_file=lambda row: (None, None), style_ref_file=lambda row: (None, None))
        text = "а" * 3900
        item = web_platform.WebPlatform.trend_public(stub, self.row(text))
        self.assertEqual(item["prompt"], text)
        self.assertEqual(len(web_platform.WebPlatform.trend_public(stub, self.row("б" * 9000))["prompt"]), mc.PRODUCT_PROMPT)


class StudioHandoffSourceTests(unittest.TestCase):
    def test_trend_to_studio_and_landing_do_not_slice_the_prompt(self):
        app = (ROOT / "app.html").read_text(encoding="utf-8")
        body = app[app.index("async function trendToStudio"):app.index("function openTrend(")]
        self.assertNotIn(".slice(", body)
        self.assertIn("d.prompt=t.prompt||''", body)
        landing = (ROOT / "landing.html").read_text(encoding="utf-8")
        lb = landing[landing.index("function lbAct"):landing.index("goTo(to)}", landing.index("function lbAct"))]
        self.assertNotIn(".slice(", lb)
        self.assertIsNone(re.search(r"prompt=[^&']*encodeURIComponent", lb))   # the prompt travels in sessionStorage, never in the URL


class PriceFromLabelTests(unittest.TestCase):
    def test_picker_shows_the_lowest_tier_price(self):
        app = (ROOT / "app.html").read_text(encoding="utf-8")
        self.assertIn("function lowPrice(m)", app)
        for needle in ("(hasFrom(m)?'от ':'')+lowPrice(m)", "(hasFrom(cur)?'от ':'')+lowPrice(cur)"):
            self.assertIn(needle, app)


if __name__ == "__main__":
    unittest.main()
