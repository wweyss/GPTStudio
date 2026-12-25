"""Graduated margin of expensive video / image operations: continuous, strictly monotonic, above the margin watchdog floor."""
import unittest
from decimal import Decimal

import models_catalog as mc
import pricing
from margin_watchdog import evaluate
from pricing import fixed_price, price_at_margin

from test_margin_watchdog import NOW, operation

RATES = (Decimal(70), Decimal(85), Decimal(120))


def usd_grid(start, stop, step):
    value = Decimal(start)
    while value <= Decimal(stop):
        yield value
        value += Decimal(step)


class GraduatedPriceTests(unittest.TestCase):
    def test_thresholds_and_softer_margins(self):
        self.assertEqual(pricing.TIERS["video"], (Decimal("0.45"), Decimal("0.38")))
        self.assertEqual(pricing.TIERS["image"], (Decimal("0.10"), Decimal("0.62")))
        self.assertEqual(pricing.TIERS["image_pro"], (Decimal("0.10"), Decimal("0.62")))

    def test_below_threshold_unchanged(self):
        for category, usd in (("video", "0.45"), ("video", "0.2"), ("image", "0.10"), ("image_pro", "0.05")):
            self.assertEqual(fixed_price(usd, 85, category), pricing.calc_credits(usd, 85, pricing.MARGINS[category]))

    def test_known_prices_at_85(self):
        # video: 0.45 at 0.48 plus the rest at 0.38; image(_pro): first 0.10 at the base margin, the rest at 0.62; ceil once
        self.assertEqual(fixed_price("1.00", 85, "video"), 1871)
        self.assertEqual(fixed_price("2.61", 85, "video"), 4643)
        self.assertEqual(fixed_price("1.60", 85, "video"), 2904)
        self.assertEqual(fixed_price("0.134", 85, "image_pro"), 430)
        self.assertEqual(fixed_price("0.28", 85, "image"), 795)
        self.assertEqual(fixed_price("0.08", 85, "image"), 231)   # below the threshold: unchanged

    def test_text_and_other_categories_untouched(self):
        for category in ("mass_text", "flagship_text", "music", "voice"):
            self.assertEqual(fixed_price("0.5", 85, category), max(1, pricing.CATEGORY_MIN.get(category, 0), pricing.calc_credits("0.5", 85, pricing.MARGINS[category])))

    def test_strictly_monotonic_across_threshold(self):
        for category, start, stop, step in (("video", "0.4400", "0.4600", "0.0001"), ("image", "0.0900", "0.1100", "0.0001"), ("image_pro", "0.0900", "0.1100", "0.0001")):
            for cbr in RATES:
                prev = 0
                for usd in usd_grid(start, stop, step):
                    price = fixed_price(usd, cbr, category)
                    self.assertGreaterEqual(price, prev, (category, usd, cbr))
                    prev = price

    def test_wide_range_never_decreases_and_has_no_cliff(self):
        for category, top, step in (("video", "6", "0.01"), ("image", "0.5", "0.001"), ("image_pro", "0.5", "0.001")):
            prev = 0
            for usd in usd_grid("0.001", top, step):
                price = fixed_price(usd, 85, category)
                self.assertGreaterEqual(price, prev)
                self.assertLessEqual(price - prev, 2 + int(Decimal(step) * 4500), (category, usd))   # a step of `step` USD moves the price by its slope only
                prev = price

    def test_grok_reference_photos_strictly_increase(self):
        grok = mc.ALL["grok_image"]
        for tier in ("1K", "2K"):
            base = dict(grok.res_usd)[tier]
            prices = [fixed_price(Decimal(str(base)) + pricing.ref_surcharge_usd(grok.ref_input_usd, n), 85, grok.category) for n in range(0, 5)]
            self.assertEqual(prices, sorted(set(prices)), (tier, prices))
        two_k = Decimal("0.08")
        prices = [fixed_price(two_k + pricing.ref_surcharge_usd(grok.ref_input_usd, n), 85, grok.category) for n in range(1, 5)]
        self.assertTrue(all(b > a for a, b in zip(prices, prices[1:])), prices)   # 0.09 .. 0.12: the 4th photo used to be a cliff

    def test_catalog_ladders_never_invert(self):
        for key, spec in mc.ALL.items():
            if spec.kind not in ("image", "video") or not getattr(spec, "res_usd", None):
                continue
            tiers = sorted(spec.res_usd, key=lambda item: Decimal(str(item[1])))
            prices = [fixed_price(Decimal(str(usd)), 85, spec.category) for _, usd in tiers]
            self.assertEqual(prices, sorted(prices), key)

    def test_price_at_margin_keeps_shape(self):
        for category, usd in (("video", "1.00"), ("image", "0.28"), ("image_pro", "0.134")):
            self.assertEqual(price_at_margin(usd, 85, category, pricing.MARGINS[category]), fixed_price(usd, 85, category))
            prev = 0
            for step in range(1, 120):
                price = price_at_margin(Decimal(step) / 100, 85, category, "0.75")
                self.assertGreaterEqual(price, prev)
                prev = price
        self.assertGreater(price_at_margin("1.00", 85, "video", "0.80"), fixed_price("1.00", 85, "video"))   # experiment arms still raise prices

    def test_margin_watchdog_stays_above_floor(self):
        for category, grid in (("video", usd_grid("0.05", "8", "0.05")), ("image", usd_grid("0.005", "1", "0.005")), ("image_pro", usd_grid("0.005", "1", "0.005"))):
            for usd in grid:
                for cbr in RATES:
                    coins = fixed_price(usd, cbr, category)
                    row = evaluate(operation(credits_charged=coins, api_usd=usd), cbr)
                    self.assertNotIn("low_margin", row["anomalies"], (category, usd, cbr, row["gross_margin_pct"]))
                    self.assertNotIn("loss", row["anomalies"], (category, usd, cbr))

    def test_invalid_margin_rejected(self):
        with self.assertRaises(ValueError):
            price_at_margin("1", 85, "video", "1")


if __name__ == "__main__":
    unittest.main()
