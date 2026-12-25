import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

import competitor_prices as cp
import models_catalog as mc
import pricing
import provider_prices

RUB = "\u20bd"
IMG = "\u0438\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435"
SEC = "\u0441\u0435\u043a"
FROM = "\u043e\u0442"


def row(name, now, unit=IMG, was=None, promo=None, frm=True):
    cell = (f'<s class="pc-was">{was} {RUB}</s>' if was else "") + (FROM + " <!-- -->" if frm else "") + f"{now} {RUB}"
    cell += f'<span class="pc-unit"> / <!-- -->{unit}</span>'
    if promo:
        cell += f'<span class="pc-promo">\u2212<!-- -->{promo}<!-- -->%</span>'
    return (f'<tr><td><a href="x" class="price-model-link" style="font-weight:600">{name}</a></td><td class="text-secondary">{cell}</td>'
            '<td class="pc-td-calc"><button></button></td></tr>')


PAGE = "<table><thead><tr><th>M</th><th>P</th></tr></thead><tbody>" + row("Grom Art", "2,4", was="4", promo=40) + row("Nano Banana 2", "16") + \
       row("Tokens Model", "1", unit="1000 tokens") + "</tbody></table>"


class FakeDB:
    def __init__(self, rows=None, stats=None, coverage=None):
        self.rows, self.stats, self.coverage, self.audits, self.settings, self.saved = rows or [], stats or {"payers": 0, "orders": 0, "avg_order_rub": 0}, coverage, [], {}, []

    async def competitor_rows(self, keys=None, days=180):
        return list(self.rows)

    async def competitor_upsert(self, item):
        self.saved.append(item)
        return True

    async def competitor_prune(self):
        pass

    async def payer_stats(self):
        return self.stats

    async def get_settings(self, *keys):
        out = {k: self.settings[k] for k in keys if k in self.settings}
        if "marketing_coverage_from" in keys and self.coverage:
            out["marketing_coverage_from"] = self.coverage
        return out

    async def set_setting(self, k, v):
        self.settings[k] = v

    async def audit(self, *args):
        self.audits.append(args)


def obs(price, kind="scraped", promo=False, anomaly=False, days=1):
    return {"model_key": "k", "source": "gptunnel", "price_rub": price, "kind": kind, "promo_flag": promo, "anomaly_flag": anomaly,
            "observed_at": datetime.now(timezone.utc) - timedelta(days=days), "unit": "image", "tier": "min", "note": ""}


class ParseTests(unittest.TestCase):
    def test_parses_list_price_promo_and_skips_token_rows(self):
        got = {r["name"]: r for r in cp.parse_prices(PAGE)}
        self.assertEqual(set(got), {"Grom Art", "Nano Banana 2"})
        self.assertEqual((got["Grom Art"]["list_rub"], got["Grom Art"]["now_rub"], got["Grom Art"]["promo_pct"]), (Decimal("4"), Decimal("2.4"), 40))
        self.assertEqual((got["Nano Banana 2"]["list_rub"], got["Nano Banana 2"]["unit"], got["Nano Banana 2"]["from_tier"]), (Decimal("16"), "image", True))

    def test_video_per_second_unit(self):
        got = cp.parse_prices(row("Grom TV", "5", unit=SEC))
        self.assertEqual((got[0]["unit"], got[0]["now_rub"]), ("sec", Decimal("5")))

    def test_broken_and_empty_pages_are_rejected(self):
        self.assertEqual(cp.parse_prices("<html>captcha</html>"), [])
        self.assertIn("empty", cp.sanity([], 10))
        self.assertIn("2 of 10", cp.sanity([1, 2], 10))
        self.assertIsNone(cp.sanity([1] * 5, 10))
        self.assertIsNone(cp.sanity([1], None))

    def test_site_promo_is_stored_at_the_standard_price(self):
        items, miss = cp.plan_observations(cp.parse_prices(PAGE), {(cp.norm("Grom Art"), "image"): "grom_art"}, {})
        self.assertEqual(miss, ["Nano Banana 2"])
        self.assertEqual((items[0]["price_rub"], items[0]["promo_flag"]), (Decimal("4"), False))
        self.assertIn("2.4", items[0]["note"])


class GuardTests(unittest.TestCase):
    def test_flash_promo_minus_70_never_moves_the_baseline(self):
        history = [obs(100, days=d) for d in (5, 4, 3)]
        promo, anomaly = cp.classify(30, cp.baseline_of(history))
        self.assertEqual((promo, anomaly), (True, False))
        flagged = [obs(30, promo=True, days=0)] + history
        self.assertEqual(cp.baseline_of(flagged), Decimal(100))

    def test_five_times_jump_is_an_anomaly_and_ignored(self):
        self.assertEqual(cp.classify(600, Decimal(100)), (False, True))
        self.assertEqual(cp.classify(10, Decimal(100)), (False, True))
        self.assertEqual(cp.baseline_of([obs(600, anomaly=True, days=0), obs(100)]), Decimal(100))

    def test_normal_drift_is_not_a_promo(self):
        self.assertEqual(cp.classify(92, Decimal(100)), (False, False))

    def test_newest_manual_price_wins_and_old_data_expires(self):
        self.assertEqual(cp.baseline_of([obs(80, kind="manual", days=0), obs(100, days=2)]), Decimal(80))
        self.assertEqual(cp.baseline_of([obs(100, days=1), obs(70, kind="manual", days=9)]), Decimal(100))
        self.assertIsNone(cp.baseline_of([obs(100, days=60)]))

    def test_scrape_keeps_baseline_when_page_is_broken(self):
        db = FakeDB()
        db.settings[cp.LAST_SCRAPE] = '{"counts":{"image":10,"video":10}}'

        async def fetch(session, url):
            return "<html>blocked</html>"
        got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual((got["stored"], len(got["errors"])), (0, 2))
        self.assertEqual(db.saved, [])


class RecommendTests(unittest.TestCase):
    base = dict(api_usd=Decimal("0.05"), cbr=Decimal(90), category="image", units=1, undercut_pct=0, share=Decimal(0))

    def test_floor_keeps_gross_margin_at_50_percent(self):
        api_rub = Decimal("0.05") * 90
        self.assertEqual(cp.floor_credits(api_rub, "image"), 90)
        r = cp.recommend(current=100, formula=100, market_unit_rub=Decimal(1), **self.base)   # a market far below cost
        self.assertEqual(r["recommended"], 90)
        gross, net, bad = cp.check(r["recommended"], Decimal("0.05"), 90)
        self.assertEqual((gross, bad), (50.0, []))
        self.assertIn("low_margin", cp.check(89, Decimal("0.05"), 90)[2])

    def test_clamp_to_20_percent_of_current(self):
        down = cp.recommend(current=200, formula=200, market_unit_rub=Decimal(10), **self.base)
        self.assertEqual(down["recommended"], 160)
        up = cp.recommend(current=200, formula=400, market_unit_rub=None, **self.base)
        self.assertEqual(up["recommended"], 240)

    def test_market_caps_the_formula_and_undercut_applies(self):
        r = cp.recommend(current=200, formula=200, market_unit_rub=Decimal(18), **self.base)   # 18 RUB = 180 coins
        self.assertEqual((r["market"], r["recommended"]), (180, 180))
        r = cp.recommend(current=200, formula=200, market_unit_rub=Decimal(18), **{**self.base, "undercut_pct": 10})
        self.assertEqual(r["market"], 162)

    def test_cac_load_is_capped_and_missing_without_coverage(self):
        self.assertEqual(cp.cac_share(0, 1.5, 500), 0)
        self.assertEqual(cp.cac_share(100000, 1.5, 500), cp.CAC_LOAD_MAX)
        self.assertEqual(cp.cac_share(75, 1.5, 500), Decimal("0.1"))
        r = cp.recommend(current=100, formula=100, market_unit_rub=None, **{**self.base, "share": Decimal("0.1")})
        self.assertEqual((r["cac_load"], r["recommended"]), (10, 110))

    def test_assumptions_use_history_with_10_payers_and_cac_needs_coverage(self):
        few = asyncio.run(cp.assumptions(FakeDB(stats={"payers": 9, "orders": 40, "avg_order_rub": 700}), 2))
        self.assertEqual((few["orders_per_payer"], few["from_history"], few["cac_covered"]), (2.0, False, False))
        many = asyncio.run(cp.assumptions(FakeDB(stats={"payers": 10, "orders": 25, "avg_order_rub": 700}, coverage="2026-01-01T00:00:00+00:00"), 2))
        self.assertEqual((many["orders_per_payer"], many["avg_order_rub"], many["cac_covered"]), (2.5, 700.0, True))
        self.assertEqual(asyncio.run(cp.assumptions(FakeDB(), None))["orders_per_payer"], 1.5)


class ApplyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        provider_prices.set_pins({})
        provider_prices.set_price_margins({})
        self.db = FakeDB()
        self.saved = {}

        async def save_setting(k, v):
            self.saved[k] = v
        self.db.set_setting = save_setting
        self.spec = next(s for s in mc.CATALOG if s.kind == "image" and not s.hidden and s.category in pricing.MARGINS)
        self.cbr = Decimal(90)
        q = await mc.quote(self.spec, {}, self.cbr, {})
        self.q = q
        self.formula = pricing.fixed_price(q.api_usd, self.cbr, self.spec.category)
        self.floor = cp.floor_credits(q.api_usd * self.cbr, self.spec.category)

    async def asyncTearDown(self):
        provider_prices.set_pins({})
        provider_prices.set_price_margins({})

    async def apply(self, credits, key=None):
        with mock.patch.object(cp.openrouter_pricing, "get_catalog", return_value={}), mock.patch.object(cp.openrouter_pricing, "get_media_catalog", return_value={}):
            return await cp.apply_prices(self.db, 7, [{"key": key or self.spec.key, "credits": credits}], self.cbr)

    async def test_below_floor_is_rejected_and_nothing_is_saved_or_audited(self):
        got = await self.apply(self.floor - 1)
        self.assertFalse(got[0]["ok"])
        self.assertEqual((self.saved, self.db.audits), ({}, []))

    async def test_manual_price_above_formula_becomes_a_pin_and_is_audited(self):
        target = self.formula + 3
        if target > self.q.credits * 3:
            self.skipTest("model too cheap for the 3x guard")
        got = await self.apply(target)
        self.assertEqual((got[0]["ok"], got[0]["mode"]), (True, "pin"))
        self.assertEqual(provider_prices.price_pin(self.spec.key), target)
        self.assertEqual((self.db.audits[0][1], self.db.audits[0][2]), ("competitor_price_apply", self.spec.key))

    async def test_cut_uses_price_at_margin_and_lands_on_the_target(self):
        target = max(self.floor, self.formula - 5)
        if target >= self.formula:
            self.skipTest("no room for a cut")
        got = await self.apply(target)
        self.assertEqual((got[0]["ok"], got[0]["mode"], got[0]["credits"]), (True, "margin", target))
        self.assertIsNone(provider_prices.price_pin(self.spec.key))
        self.assertIsNotNone(provider_prices.price_margin(self.spec.key))
        self.assertEqual(len(self.db.audits), 1)

    async def test_unknown_model_and_typo_price_are_rejected(self):
        self.assertFalse((await self.apply(100, key="nope"))[0]["ok"])
        self.assertFalse((await self.apply(self.q.credits * 10))[0]["ok"])
        self.assertEqual(self.db.audits, [])


if __name__ == "__main__":
    unittest.main()


class FetchRedirectTests(unittest.IsolatedAsyncioTestCase):
    class _Resp:
        def __init__(self, status, headers=None, body=b"ok"):
            self.status, self.headers = status, headers or {}
            self.content = self
            self._b = body

        async def read(self, n):
            return self._b

        charset = "utf-8"

        def _unused(self):
            return "utf-8"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    def _session(self, routes):
        seen = []
        outer = self

        class S:
            def get(self, url, **kw):
                seen.append(url)
                return outer._Resp(*routes[url])
        return S(), seen

    async def test_follows_301_to_www(self):
        s, seen = self._session({"https://gptunnel.ru/ru/prices/image": (301, {"Location": "https://www.gptunnel.ru/ru/prices/image"}),
                                 "https://www.gptunnel.ru/ru/prices/image": (200, {}, b"page")})
        self.assertEqual(await cp.fetch_page(s, "https://gptunnel.ru/ru/prices/image"), "page")
        self.assertEqual(len(seen), 2)

    async def test_foreign_or_http_redirect_is_refused(self):
        for loc in ("https://evil.example/x", "http://www.gptunnel.ru/x"):
            s, _ = self._session({"https://gptunnel.ru/a": (301, {"Location": loc})})
            with self.assertRaises(RuntimeError):
                await cp.fetch_page(s, "https://gptunnel.ru/a")

    async def test_redirect_loop_is_bounded(self):
        s, _ = self._session({"https://gptunnel.ru/a": (301, {"Location": "/a"})})
        with self.assertRaises(RuntimeError):
            await cp.fetch_page(s, "https://gptunnel.ru/a")


class AliasTests(unittest.TestCase):
    def test_exact_aliases_only(self):
        m = cp.match_keys(None)
        self.assertEqual(m[cp.norm("Image 2")], "gpt_image")
        self.assertEqual(m[cp.norm("Grok Imagine 1.5")], "grok_video15")
        for name in ("Seedream 5 Pro", "Kling v3", "FLUX 3", "Nano Banana 2 Lite"):
            self.assertNotIn(cp.norm(name), m)


class VendorAndChadTests(unittest.TestCase):
    def test_vendor_subpages_scraped_and_404_is_skipped(self):
        db, seen = FakeDB(), []
        page = "<table><tbody>" + row("Nano Banana 2", "16") + "</tbody></table>"

        async def fetch(session, url):
            seen.append(url)
            if url.endswith("/video/minimax"):
                raise RuntimeError("HTTP 404")
            if url.endswith("/image/grok"):
                return "<html>no table</html>"
            return page
        got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        for _, url in cp.VENDOR_PAGES:
            self.assertIn(url, seen)
        self.assertEqual(len(cp.VENDOR_PAGES), 7)
        self.assertTrue(db.saved and all(i["model_key"] == "gemini_image" for i in db.saved))
        self.assertFalse([e for e in got["errors"] if "minimax" in e or "grok" in e])
        self.assertEqual(got["errors"], [])

    def test_exact_aliases_match_scraped_rows(self):
        keys = cp.match_keys(None)
        for name, key in (("Nano Banana 3", "banana3"), ("Nano Banana Pro", "banana_pro"), ("Seedream 5.0", "seedream"), ("Seedream 5.5", "seedream55"),
                          ("Kling 4.0", "kling4_5"), ("Kling 4.5", "kling45p_480"), ("Hailuo", "hailuo"), ("MiniMax", "hailuo"), ("Veo 3.1", "veo31")):
            self.assertEqual(keys.get(cp.norm(name)) or keys.get((cp.norm(name), "image")) or keys.get((cp.norm(name), "video")), key, name)
        items, miss = cp.plan_observations([{"name": "Kling 4.5", "unit": "sec", "list_rub": Decimal(5), "now_rub": Decimal(5), "promo_pct": 0, "from_tier": True},
                                            {"name": "Image 2", "unit": "image", "list_rub": Decimal(9), "now_rub": Decimal(9), "promo_pct": 0, "from_tier": True}], keys, {})
        self.assertEqual(sorted(i["model_key"] for i in items), ["gpt_image", "kling45p_480"])
        self.assertEqual(miss, [])

    def test_four_competitor_baseline_uses_median_and_chad_is_accepted(self):
        self.assertIn("chad", cp.SOURCES)
        rows = [dict(obs(p, kind="manual", days=1), source=s) for s, p in (("gptunnel", 10), ("syntx", 20), ("24ai", 30), ("chad", 40))]
        src = cp.benchmarks(rows)["k"]
        self.assertEqual(set(src), {"gptunnel", "syntx", "24ai", "chad"})
        self.assertEqual(cp.market_rub(src), Decimal(25))
