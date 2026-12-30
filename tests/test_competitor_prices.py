import asyncio
import json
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
        self.assertEqual((got["stored"], len(got["errors"])), (0, 4))   # GPTunneL image + video, 24AI, ProxyAPI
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


class AdvisorRulesAndUnpinTests(unittest.IsolatedAsyncioTestCase):
    async def test_advisor_publishes_the_rules_the_server_enforces(self):
        import margin_watchdog
        with mock.patch.object(cp.openrouter_pricing, "get_catalog", return_value={}), mock.patch.object(cp.openrouter_pricing, "get_media_catalog", return_value={}):
            data = await cp.advisor(FakeDB(), Decimal(90))
        self.assertEqual(data["rules"], {"net_factor": float(margin_watchdog.TOPUP_NET_FACTOR),
                                         "min_gross_pct": float(margin_watchdog.LOW_MARGIN_PCT), "max_raise": float(cp.MAX_RAISE)})

    async def test_save_pin_none_removes_only_that_pin(self):
        saved = {}

        class DB:
            async def set_setting(self, k, v):
                saved[k] = v
        provider_prices.set_pins({"a": 100, "b": 200})
        try:
            await provider_prices.save_pin(DB(), "a", None)
            self.assertEqual((provider_prices.price_pin("a"), provider_prices.price_pin("b")), (None, 200))
            self.assertEqual(json.loads(saved[provider_prices.PINS_SETTING]), {"b": 200})
        finally:
            provider_prices.set_pins({})


class ActualMarginTests(unittest.TestCase):
    def test_gross_from_captured_charges_and_known_costs(self):
        row = {"n": 4, "credits": 1000, "api_usd": Decimal("1"), "unknown": 0}      # 100 RUB revenue, 1 USD * 90 = 90 RUB cost
        got = cp.actual_margin(row, Decimal(90))
        self.assertEqual(got["n"], 4)
        self.assertAlmostEqual(got["gross"], 10.0, places=6)

    def test_too_few_or_unknown_cost_gives_no_percentage(self):
        self.assertEqual(cp.actual_margin(None, 90), {"n": 0, "gross": None})
        self.assertIsNone(cp.actual_margin({"n": 2, "credits": 500, "api_usd": Decimal("0.1"), "unknown": 0}, 90)["gross"])
        self.assertIsNone(cp.actual_margin({"n": 5, "credits": 500, "api_usd": Decimal("0.1"), "unknown": 1}, 90)["gross"])   # never counted as a zero cost


class RevertTests(ApplyTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.log = []

        async def history(key, limit=5):
            return [{"id": i, "details": d} for i, (_, action, k, d) in reversed(list(enumerate(self.db.audits, 1)))
                    if k == key and action in ("competitor_price_apply", "price_unpin", "price_revert")][:limit]
        self.db.price_history = history

    async def revert(self, audit_id):
        with mock.patch.object(cp.openrouter_pricing, "get_catalog", return_value={}), mock.patch.object(cp.openrouter_pricing, "get_media_catalog", return_value={}):
            return await cp.revert_price(self.db, 7, self.spec.key, audit_id, self.cbr)

    async def test_latest_change_can_be_undone_and_is_audited(self):
        target = self.formula + 3
        if target > self.q.credits * 3:
            self.skipTest("model too cheap for the 3x guard")
        await self.apply(target)
        self.assertEqual(provider_prices.price_pin(self.spec.key), target)
        got = await self.revert(1)
        self.assertTrue(got["ok"], got)
        self.assertIsNone(provider_prices.price_pin(self.spec.key))
        self.assertEqual(self.db.audits[-1][1], "price_revert")

    async def test_only_the_latest_entry_is_accepted(self):
        target = self.formula + 3
        if target > self.q.credits * 3:
            self.skipTest("model too cheap for the 3x guard")
        await self.apply(target)
        await self.apply(self.formula + 4)
        got = await self.revert(1)                       # the first entry is no longer the latest
        self.assertFalse(got["ok"])
        self.assertEqual(provider_prices.price_pin(self.spec.key), self.formula + 4)


class FetchRedirectTests(unittest.IsolatedAsyncioTestCase):
    class _Resp:
        def __init__(self, status, headers=None, body=b"ok"):
            self.status, self.headers = status, headers or {}
            self.content = self
            self._b = body

        async def iter_chunked(self, n):
            for i in range(0, len(self._b), 3):   # several small chunks: the whole body must be read, not just the first one
                yield self._b[i:i + 3]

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

    async def test_proxy_is_passed_explicitly_to_every_hop(self):
        kws = []
        outer = self

        class S:
            def get(self, url, **kw):
                kws.append(kw.get("proxy"))
                return outer._Resp(*{"https://24ai.tech/a": (301, {"Location": "https://www.24ai.tech/a"}), "https://www.24ai.tech/a": (200, {}, b"ok")}[url])
        self.assertEqual(await cp.fetch_page(S(), "https://24ai.tech/a", proxy="http://xray:1081"), "ok")
        self.assertEqual(kws, ["http://xray:1081", "http://xray:1081"])

    async def test_no_proxy_keyword_when_not_configured(self):
        s, _ = self._session({"https://24ai.tech/a": (200, {}, b"ok")})
        s2_kw = []
        orig = s.get
        s.get = lambda url, **kw: (s2_kw.append(kw), orig(url, **kw))[1]
        await cp.fetch_page(s, "https://24ai.tech/a")
        self.assertNotIn("proxy", s2_kw[0])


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
        self.assertEqual([e for e in got["errors"] if not e.startswith(("24ai", "proxyapi"))], [])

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


AI24 = ('<ul>'
        '<li class="mgrp__item" data-mcat-row data-id="nano-banana-2" data-name="Nano Banana 2" data-group="Nano Banana" data-tasks="image" '
        'data-cost="13.28" data-cost-label="\u043e\u0442 13,28 \u20bd"><a class="mgrp__row"></a></li>'
        '<li class="mgrp__item" data-mcat-row data-id="seedream-4.5" data-name="Seedream 4.5" data-group="Doubao" data-tasks="image" '
        'data-cost="7.89" data-cost-label="7,89 \u20bd"></li>'
        '<li class="mgrp__item" data-mcat-row data-id="veo-3.1-fast" data-name="Veo 3.1 Fast" data-group="Google" data-tasks="video" '
        'data-cost="180.16" data-cost-label="180,16 \u20bd"></li>'
        '<li class="mgrp__item" data-mcat-row data-id="grok-4.2" data-name="Grok 4.2" data-group="Grok" data-tasks="text code docs" '
        'data-cost="0.2463" data-cost-label="\u043e\u0442 0,25 \u20bd"></li>'
        '<li class="mgrp__item" data-mcat-row data-name="Broken" data-tasks="image" data-cost="n/a"></li></ul>')


def card(name, body):
    return (f'<article class="relative"><a aria-label="{name}" href="/models/x/y"></a><div><h3 class="truncate" title="{name}">{name}</h3>'
            f'<p><span>x</span>/<!-- -->y</p></div><div>{body}</div></article>')


PROXYAPI = ("<main>"
            + card("Kling 4.5", '<span>\u043e\u0442 </span><span>Kling</span><span>720p</span><span>\u0412\u0438\u0434\u0435\u043e 720p <span>33 \u20bd<!-- --> \u0437\u0430 1 \u0441\u0435\u043a\u0443\u043d\u0434\u0443</span></span>')
            + card("Veo 3.1", '<span>\u043e\u0442 </span><span>\u0412\u0438\u0434\u0435\u043e 1080p \u0441\u043e \u0437\u0432\u0443\u043a\u043e\u043c <span>1 054,5 \u20bd<!-- --> \u0437\u0430 1 \u0441\u0435\u043a\u0443\u043d\u0434\u0443</span></span>')
            + card("Gemini Nano Banana 3", '<span>\u0412\u0432\u043e\u0434 <span>350 \u20bd \u0437\u0430 1\u041c \u0442\u043e\u043a\u0435\u043d\u043e\u0432</span></span>')
            + card("Speech", '<span>12 \u20bd \u0437\u0430 1 \u043c\u0438\u043d\u0443\u0442\u0443</span>')
            + "</main>")


class NewSourceParserTests(unittest.TestCase):
    def test_24ai_keeps_image_rows_only_with_from_flag(self):
        got = cp.parse_24ai(AI24)
        self.assertEqual([(r["name"], r["unit"], r["list_rub"], r["from_tier"]) for r in got],
                         [("Nano Banana 2", "image", Decimal("13.28"), True), ("Seedream 4.5", "image", Decimal("7.89"), False)])
        self.assertEqual(cp.parse_24ai("<html>shell</html>"), [])
        self.assertEqual(cp.parse_24ai(None), [])

    def test_proxyapi_keeps_per_second_video_only(self):
        got = cp.parse_proxyapi(PROXYAPI)
        self.assertEqual([(r["name"], r["unit"], r["list_rub"], r["from_tier"]) for r in got],
                         [("Kling 4.5", "sec", Decimal("33"), True), ("Veo 3.1", "sec", Decimal("1054.5"), True)])
        self.assertEqual(cp.parse_proxyapi("<html>shell</html>"), [])

    def test_new_sources_are_registered_and_hosts_allowed(self):
        self.assertIn("proxyapi", cp.SOURCES)
        for host in ("24ai.tech", "proxyapi.ru"):
            self.assertTrue(cp._safe_url(f"https://{host}/x"))
        self.assertFalse(cp._safe_url("http://24ai.tech/x"))

    def test_manual_price_is_kept_for_scraped_sources(self):
        keys = cp.match_keys(None)
        parsed = cp.parse_24ai(AI24)
        history = {("24ai", "gemini_image"): [dict(obs(20, kind="manual", days=3), source="24ai", model_key="gemini_image")]}
        skipped = []
        items, _ = cp.plan_observations(parsed, keys, history, source="24ai", keep_manual=True, skipped=skipped)
        self.assertEqual(skipped, ["Nano Banana 2"])
        self.assertNotIn("gemini_image", [i["model_key"] for i in items])
        items, _ = cp.plan_observations(parsed, keys, history, source="24ai")   # without the guard it would be stored
        self.assertIn("gemini_image", [i["model_key"] for i in items])
        self.assertTrue(all(i["source"] == "24ai" and i["kind"] == "scraped" for i in items))


class ScrapeSourcesTests(unittest.TestCase):
    GPT = "<table><tbody>" + row("Nano Banana 2", "16") + "</tbody></table>"

    def pages(self, url):
        if "24ai.tech" in url:
            return AI24
        if "proxyapi.ru" in url:
            return PROXYAPI
        return self.GPT

    def test_all_three_sources_are_stored_with_their_own_summary(self):
        db = FakeDB()

        async def fetch(session, url, proxy=None):
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value=None):
            got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual({i["source"] for i in db.saved}, {"gptunnel", "24ai", "proxyapi"})
        self.assertEqual(got["by_source"]["24ai"]["parsed"], 2)
        self.assertEqual(got["by_source"]["proxyapi"]["parsed"], 2)
        self.assertEqual(got["by_source"]["proxyapi"]["via"], "direct")
        self.assertEqual(got["errors"], [])
        self.assertGreater(got["by_source"]["gptunnel"]["stored"], 0)
        self.assertGreater(got["by_source"]["proxyapi"]["stored"], 0)

    def test_new_aliases_resolve_to_active_keys(self):
        import models_catalog as mc
        keys, active = cp.match_keys(None), {s.key for s in mc.CATALOG}
        for title, key in (("Gen-4.5", "runway45"), ("HappyWan", "wan"),
                           ("Grok Imagine Video 1.5 Lite", "grok_video_lite"), ("Wan 3.0", "wan3"), ("Kling 4.0", "kling4_5")):
            self.assertEqual(keys.get((cp.norm(title), "video")) or keys.get(cp.norm(title)), key)
            self.assertIn(key, active)

    def test_one_failing_site_never_breaks_the_others(self):
        db = FakeDB()

        async def fetch(session, url, proxy=None):
            if "24ai.tech" in url:
                raise RuntimeError("HTTP 403")
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value=None):
            got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual({i["source"] for i in db.saved}, {"gptunnel", "proxyapi"})
        self.assertEqual(got["errors"], ["24ai: HTTP 403"])
        self.assertEqual(got["by_source"]["24ai"]["errors"], ["24ai: HTTP 403"])
        self.assertEqual(got["by_source"]["24ai"]["stored"], 0)

    def test_a_failing_save_is_isolated_per_source(self):
        class DB(FakeDB):
            async def competitor_upsert(self, item):
                if item["source"] == "proxyapi":
                    raise RuntimeError("constraint")
                return await super().competitor_upsert(item)
        db = DB()

        async def fetch(session, url, proxy=None):
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value=None):
            got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual({i["source"] for i in db.saved}, {"gptunnel", "24ai"})
        self.assertEqual(got["errors"], ["proxyapi: constraint"])

    def test_falls_back_to_the_explicit_proxy_when_direct_fails(self):
        db, calls = FakeDB(), []

        async def fetch(session, url, proxy=None):
            calls.append((url, proxy))
            if proxy is None:
                raise RuntimeError("HTTP 403")
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value="http://xray:1081"):
            got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual(got["errors"], [])
        self.assertTrue(got["proxy"])
        self.assertEqual({i["source"] for i in db.saved}, {"gptunnel", "24ai", "proxyapi"})
        self.assertEqual({v["via"] for v in got["by_source"].values()}, {"proxy"})
        self.assertTrue(any(p == "http://xray:1081" for _, p in calls))

    def test_direct_success_never_uses_the_proxy(self):
        db, calls = FakeDB(), []

        async def fetch(session, url, proxy=None):
            calls.append(proxy)
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value="http://xray:1081"):
            asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual(set(calls), {None})

    def test_direct_fetch_without_a_proxy_does_not_pass_the_keyword(self):
        db = FakeDB()

        async def fetch(session, url):   # legacy signature: must still work while no proxy is configured
            return self.pages(url)
        with mock.patch.object(cp, "scrape_proxy", return_value=None):
            got = asyncio.run(cp.scrape(db, Decimal(90), fetch=fetch))
        self.assertEqual(got["errors"], [])


class SavePersistenceTests(unittest.TestCase):
    def test_gptunnel_tier_titles_persist(self):
        page = "<table><tbody>" + row("Nano Banana 2 [4K]", "30") + row("Nano Banana 2 [2K]", "20") + row("Nano Banana 3", "40") + "</tbody></table>"
        parsed = cp.parse_prices(page)
        self.assertEqual(len(parsed), 3)
        items, miss = cp.plan_observations(parsed, cp.match_keys(None), {})
        got = {i["model_key"]: i["price_rub"] for i in items}
        self.assertEqual(got, {"gemini_image": Decimal("20"), "banana3": Decimal("40")})
        self.assertEqual(miss, [])

    def test_proxyapi_rows_persist(self):
        page = "<article><h3>Veo 3.1</h3><p>0,5 \u20bd \u0437\u0430 1 \u0441\u0435\u043a\u0443\u043d\u0434\u0443</p></article>"
        parsed = cp.parse_proxyapi(page)
        self.assertEqual(len(parsed), 1)
        items, _ = cp.plan_observations(parsed, cp.match_keys(None), {}, source="proxyapi")
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["model_key"].startswith("veo31"))
