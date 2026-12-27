"""POST /api/prompts/enhance (auth, CSRF, moderation, 1-credit billing, fast/creative), history kind filter, migration 0013."""
import re
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

import database
import enhance_pricing
import models_catalog as mc
import openrouter_pricing as orp
from enhance_pricing import EnhancePricing
from pricing import MARGINS as pricing_margins, calc_credits, text_price
from test_sprint6 import ORIGIN, FakeDB, PlatformCase, ROOT


class Res:
    def __init__(self, total):
        self.total = total


class BillingDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.balance, self.calls, self.kinds = 5, [], []

    async def reserve_credits(self, uid, amount, reason, *, paid_only=False, budget=None):
        self.calls.append(("reserve", amount))
        if self.balance < amount:
            return None
        self.balance -= amount
        return Res(amount)

    async def capture_credits(self, uid, reservation, final, reason, **kw):
        self.calls.append(("capture", final, kw.get("model")))
        return final

    async def refund_credits(self, uid, reservation, reason):
        self.balance += reservation.total
        self.calls.append(("refund", reservation.total))

    async def list_generations(self, uid, limit=20, cursor=None, kind=None):
        self.kinds.append(kind)
        return [], False


class EnhanceCase(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = BillingDB
        self.db.balance, self.db.calls, self.db.kinds = 5, [], []
        self.seen = []

        async def enhancer(mode, kind, prompt):
            self.seen.append((mode, kind, prompt))
            return f"Улучшено[{mode}/{kind}]: {prompt}", "0.0004", False, "deepseek/deepseek-chat"
        self.platform.enhancer = enhancer

    async def post(self, body, *, csrf=True, origin=True):
        headers = dict(ORIGIN) if origin else {}
        if csrf:
            headers["X-CSRF-Token"] = await self.csrf()
        return await self.client.post("/api/prompts/enhance", json=body, headers=headers)

    GOOD = {"prompt": "кот на крыше", "mode": "fast", "kind": "image"}

    async def test_requires_login(self):
        r = await self.client.post("/api/prompts/enhance", json=self.GOOD, headers=ORIGIN)
        self.assertEqual(r.status, 401)
        self.assertEqual(self.db.calls, [])

    async def test_requires_csrf_and_origin(self):
        await self.login()
        self.assertEqual((await self.post(self.GOOD, csrf=False)).status, 403)
        self.assertEqual((await self.post(self.GOOD, origin=False)).status, 403)
        self.assertEqual(self.db.calls, [])
        self.assertEqual(self.seen, [])

    async def test_moderation_blocks_before_any_charge(self):
        await self.login()
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=False)):
            r = await self.post(self.GOOD)
        self.assertEqual(r.status, 422)
        self.assertEqual((self.db.calls, self.seen), ([], []))

    async def test_fast_and_creative_charge_one_credit(self):
        await self.login()
        for mode, kind in (("fast", "image"), ("creative", "video")):
            with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
                r = await self.post({"prompt": "кот", "mode": mode, "kind": kind})
            body = await r.json()
            self.assertEqual((r.status, body["ok"], body["credits"]), (200, True, 1))
            self.assertIn(f"{mode}/{kind}", body["prompt"])
        self.assertEqual([c[:2] for c in self.db.calls], [("reserve", 1), ("capture", 1)] * 2)
        self.assertEqual(self.db.balance, 3)
        self.assertEqual([s[:2] for s in self.seen], [("fast", "image"), ("creative", "video")])

    async def test_invalid_input_rejected_without_charge(self):
        await self.login()
        for bad in ({"prompt": "", "mode": "fast", "kind": "image"}, {"prompt": "x" * 4001, "mode": "fast", "kind": "image"},
                    {"prompt": "x", "mode": "turbo", "kind": "image"}, {"prompt": "x", "mode": "fast", "kind": "chat"},
                    {"prompt": 5, "mode": "fast", "kind": "image"}, [1]):
            self.assertEqual((await self.post(bad)).status, 400)
        self.assertEqual(self.db.calls, [])

    async def test_insufficient_funds(self):
        await self.login()
        self.db.balance = 0
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
            r = await self.post(self.GOOD)
        self.assertEqual(r.status, 402)
        self.assertEqual(self.seen, [])

    async def test_provider_failure_refunds(self):
        await self.login()

        async def boom(mode, kind, prompt):
            raise RuntimeError("provider down: secret-detail")
        self.platform.enhancer = boom
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
            r = await self.post(self.GOOD)
        body = await r.json()
        self.assertEqual(r.status, 502)
        self.assertNotIn("secret", str(body))
        self.assertEqual(self.db.balance, 5)
        self.assertEqual([c[0] for c in self.db.calls], ["reserve", "refund"])

    async def test_modes_are_priced_separately_and_creative_is_paid_only(self):
        await self.login()
        self.platform.enhance_prices = lambda: {"fast": 1, "creative": 4}
        flags = []
        original = self.db.reserve_credits

        async def spy(uid, amount, reason, *, paid_only=False, budget=None):
            flags.append(paid_only)
            return await original(uid, amount, reason, paid_only=paid_only)
        self.db.reserve_credits = spy
        for mode, price in (("fast", 1), ("creative", 4)):
            with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
                body = await (await self.post({"prompt": "кот", "mode": mode, "kind": "image"})).json()
            self.assertEqual((body["ok"], body["credits"]), (True, price))
        self.assertEqual([c[:2] for c in self.db.calls], [("reserve", 1), ("capture", 1), ("reserve", 4), ("capture", 4)])
        self.assertEqual(flags, [False, True])
        me = await (await self.client.get("/api/auth/me")).json()
        self.assertEqual(me["enhance_prices"], {"fast": 1, "creative": 4})

    async def test_broken_price_source_falls_back_to_one_credit(self):
        self.platform.enhance_prices = lambda: {"fast": 0, "creative": "x"}
        self.assertEqual(self.platform.enhance_price_map(), {"fast": 1, "creative": 1})


class FakePriceDB:
    def __init__(self, rows=None):
        self.rows, self.saved = rows or {}, 0

    async def load_price_cache(self):
        return dict(self.rows)

    async def save_price_cache(self, rows):
        self.saved += 1
        now = datetime.now(timezone.utc)
        self.rows = {m: {"model": mod, "prompt_usd": p, "completion_usd": c, "credits": cr, "synced_at": now}
                     for m, mod, p, c, cr in rows}


CATALOG = {"deepseek/deepseek-v4.1-flash-1214": {"prompt": "0.00000015", "completion": "0.0000006"},
           "deepseek/deepseek-chat": {"prompt": "0.0000003", "completion": "0.0000012"},
           "anthropic/claude-sonnet-5.6": {"prompt": "0.000002", "completion": "0.00001"}}


def pricing_for(db, catalog, *, now=None):
    async def fetch():
        if isinstance(catalog, Exception):
            raise catalog
        return catalog
    async def cbr():
        return Decimal("90")
    return EnhancePricing(db, fetch=fetch, get_cbr=cbr, now=now)


class DailyPriceCache(unittest.IsolatedAsyncioTestCase):
    async def test_sync_prices_modes_separately_with_the_project_formula(self):
        db = FakePriceDB()
        pricing = pricing_for(db, CATALOG)
        await pricing.start()
        self.assertEqual(pricing.prices(), {"fast": 5, "creative": 15})
        self.assertEqual(db.saved, 1)

    async def test_fresh_cache_is_not_refetched_before_24h(self):
        db = FakePriceDB()
        await pricing_for(db, CATALOG).start()
        again = pricing_for(db, ConnectionError("must not be called"))
        await again.start()
        self.assertEqual((db.saved, again.prices()), (1, {"fast": 5, "creative": 15}))
        self.assertFalse(again.stale())
        later = pricing_for(db, CATALOG, now=lambda: datetime.now(timezone.utc) + timedelta(hours=25))
        await later.start()
        self.assertEqual(db.saved, 2)

    async def test_network_error_keeps_previous_valid_cache(self):
        old = datetime.now(timezone.utc) - timedelta(hours=30)
        db = FakePriceDB({m: {"model": "x", "prompt_usd": 1, "completion_usd": 1, "credits": c, "synced_at": old}
                          for m, c in (("fast", 2), ("creative", 7))})
        pricing = pricing_for(db, ConnectionError("down"))
        await pricing.start()
        self.assertEqual((pricing.prices(), db.saved), ({"fast": 2, "creative": 7}, 0))

    async def test_zero_or_missing_tariff_is_rejected(self):
        for bad in ({**CATALOG, "anthropic/claude-sonnet-5.6": {"prompt": "0", "completion": "0.00001"}},
                    {"deepseek/deepseek-chat": CATALOG["deepseek/deepseek-chat"]}, {}):
            db = FakePriceDB()
            pricing = pricing_for(db, bad)
            await pricing.start()
            self.assertEqual(db.saved, 0)
            self.assertGreaterEqual(min(pricing.prices().values()), 1)   # static/fallback prices, never zero

    async def test_no_cache_and_no_network_uses_catalog_fallback(self):
        pricing = pricing_for(FakePriceDB(), ConnectionError("down"))
        await pricing.start()
        self.assertEqual(pricing.prices(), {"fast": 5, "creative": 15})   # catalog fallback rates of DeepSeek Flash / Sonnet 5.6


class CheapestFastModel(unittest.IsolatedAsyncioTestCase):
    """«Быстро» takes the cheapest fast model of the fetched OpenRouter list (not a fixed one); «Креативно» is Claude Sonnet 5.6."""

    FAST = {"deepseek/deepseek-v4.1-flash-1214": {"prompt": "0.000000018", "completion": "0.0000003"},
            "deepseek/deepseek-chat": {"prompt": "0.00000032", "completion": "0.00000089"},
            "anthropic/claude-haiku-5.5": {"prompt": "0.0000001", "completion": "0.0000005"},
            "google/gemini-2.5-flash-lite": {"prompt": "0.0000001", "completion": "0.0000004"},
            "openai/gpt-4o-mini": {"prompt": "0.00000015", "completion": "0.0000006"},
            "anthropic/claude-sonnet-5.6": {"prompt": "0.000002", "completion": "0.00001"}}

    def test_candidates_are_real_fast_models_and_creative_is_the_current_sonnet(self):
        self.assertEqual(enhance_pricing.MODES["creative"], "sonnet56")
        self.assertEqual(mc.TEXT_BY_KEY["sonnet56"].model, "anthropic/claude-sonnet-5.6")
        families = {slug.split("/")[1].split("-")[0] for slug in enhance_pricing.FAST_CANDIDATES}
        self.assertTrue({"deepseek", "claude", "gemini", "gpt"} <= families)
        self.assertEqual(enhance_pricing.FAST_CANDIDATES[0], mc.TEXT_BY_KEY[enhance_pricing.MODES["fast"]].model)   # offline default

    def test_cheapest_candidate_wins_by_the_live_tariff(self):
        slug, rates = enhance_pricing.cheapest_fast(orp.parse_models({"data": [{"id": k, "pricing": v} for k, v in self.FAST.items()]}))
        self.assertEqual(slug, "deepseek/deepseek-v4.1-flash-1214")
        cheaper = {**self.FAST, "google/gemini-2.5-flash-lite": {"prompt": "0.000000001", "completion": "0.000000002"}}
        slug, _ = enhance_pricing.cheapest_fast(orp.parse_models({"data": [{"id": k, "pricing": v} for k, v in cheaper.items()]}))
        self.assertEqual(slug, "google/gemini-2.5-flash-lite")      # the winner follows the prices, nothing is hard-wired

    def test_missing_or_zero_tariffs_are_skipped_and_none_means_no_choice(self):
        zero = {**self.FAST, "deepseek/deepseek-v4.1-flash-1214": {"prompt": "0", "completion": "0.0000003"}}
        slug, _ = enhance_pricing.cheapest_fast(orp.parse_models({"data": [{"id": k, "pricing": v} for k, v in zero.items()]}))
        self.assertEqual(slug, "google/gemini-2.5-flash-lite")   # a zero tariff is never "cheapest"
        self.assertIsNone(enhance_pricing.cheapest_fast(orp.parse_models({"data": [{"id": "x/y", "pricing": {"prompt": "1", "completion": "1"}}]})))
        self.assertIsNone(enhance_pricing.cheapest_fast({}))

    async def test_sync_stores_the_picked_model_and_prices_come_from_the_margin_formula(self):
        db = FakePriceDB()
        pricing = pricing_for(db, orp.parse_models({"data": [{"id": k, "pricing": v} for k, v in self.FAST.items()]}))
        await pricing.start()
        self.assertEqual(pricing.model("fast"), "deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(pricing.model("creative"), "anthropic/claude-sonnet-5.6")
        fast_usd = Decimal("0.000000018") * 300 + Decimal("0.0000003") * 250
        creative_usd = Decimal("0.000002") * 300 + Decimal("0.00001") * 250
        self.assertEqual(pricing.prices(), {"fast": max(5, calc_credits(fast_usd, Decimal(90), pricing_margins["mass_text"])),
                                            "creative": max(15, calc_credits(creative_usd, Decimal(90), pricing_margins["flagship_text"]))})
        # a new daily tariff moves the pick and the price
        pricing2 = pricing_for(FakePriceDB(), orp.parse_models({"data": [{"id": k, "pricing": v} for k, v in {
            **self.FAST, "deepseek/deepseek-v4.1-flash-1214": {"prompt": "0.000005", "completion": "0.00002"},
            "anthropic/claude-sonnet-5.6": {"prompt": "0.00001", "completion": "0.00005"}}.items()]}))
        await pricing2.start()
        self.assertEqual(pricing2.model("fast"), "google/gemini-2.5-flash-lite")
        self.assertGreater(pricing2.prices()["creative"], pricing.prices()["creative"])

    def test_no_cache_model_is_the_catalog_default(self):
        pricing = EnhancePricing(FakePriceDB())
        self.assertEqual((pricing.model("fast"), pricing.model("creative")),
                         ("deepseek/deepseek-v4.1-flash-1214", "anthropic/claude-sonnet-5.6"))


class HistoryKind(PlatformCase):
    async def test_kind_filter_is_validated_and_passed(self):
        self.db.__class__ = BillingDB
        self.db.balance, self.db.calls, self.db.kinds = 0, [], []
        await self.login()
        self.assertEqual((await self.client.get("/api/miniapp/history?kind=image")).status, 200)
        self.assertEqual((await self.client.get("/api/miniapp/history?kind=bogus")).status, 400)
        self.assertEqual(self.db.kinds, ["image"])


class Migration0013(unittest.TestCase):
    def test_grants_are_minimal_and_guarded(self):
        text = (ROOT / "migrations/versions/0013_grant_hidden_at_privileges.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "0012_history_retention"', text)
        self.assertIn("IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gptstudio_app')", text)
        self.assertIn("GRANT SELECT, INSERT, UPDATE ON dialogs TO gptstudio_app;", text)
        self.assertIn("GRANT UPDATE (hidden_at) ON generation_jobs TO gptstudio_app;", text)
        self.assertNotRegex(text, r"(?i)\bDELETE\b|\bTRUNCATE\b|DROP\s|ALL PRIVILEGES")
        self.assertEqual(re.search(r'^revision = "([^"]+)"', text, re.M).group(1), "0013_grant_hidden_at_privileges")


if __name__ == "__main__":
    unittest.main()


class EnhanceStyleTests(EnhanceCase):
    """«Стили»: the optional style id reaches the enhancer; unknown ids are rejected before any charge."""

    async def test_style_id_reaches_the_enhancer_as_server_text(self):
        await self.login()
        seen = []

        async def enhancer(mode, kind, prompt, style=None):
            seen.append((mode, kind, prompt, style))
            return "Готовый промпт", "0.0004", False, "deepseek/deepseek-chat"
        self.platform.enhancer = enhancer
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
            r = await self.post({"prompt": "кот", "mode": "creative", "kind": "image", "style": "cyberpunk"})
        self.assertEqual(r.status, 200)
        self.assertEqual(seen, [("creative", "image", "кот", self.platform.ENHANCE_STYLES["cyberpunk"])])

    async def test_without_style_the_enhancer_is_called_as_before(self):
        await self.login()
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
            r = await self.post({**self.GOOD, "style": ""})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.seen, [("fast", "image", "кот на крыше")])

    async def test_unknown_or_malformed_style_is_rejected_without_charge(self):
        await self.login()
        for bad in ("<script>", "CYBERPUNK", "x" * 500, 5, ["cyberpunk"], {"a": 1}):
            self.assertEqual((await self.post({**self.GOOD, "style": bad})).status, 400, bad)
        self.assertEqual((self.db.calls, self.seen), ([], []))

    def test_server_style_modifiers_match_the_studio_table(self):
        app = (ROOT / "app.html").read_text(encoding="utf-8")
        for sid, modifier in self.platform.ENHANCE_STYLES.items():
            self.assertIn(f"['{sid}',", app)
            self.assertIn(modifier, app, sid)
            self.assertTrue((ROOT / "static" / "styles" / f"{sid}.webp").is_file(), sid)
        self.assertEqual(len(self.platform.ENHANCE_STYLES), 12)


class WebEnhanceLiveLLMTests(unittest.IsolatedAsyncioTestCase):
    """Both modes call the LLM with their own system instruction and temperature (no static template)."""

    async def run_mode(self, mode, style=None):
        import main
        calls = []

        async def fake(config, model, kind, context, prompt, **options):
            calls.append((model, prompt, options))
            return mock.Mock(text="ответ модели", usage={}, finish_reason="stop")
        rates = (Decimal("0.000001"), Decimal("0.000002"), Decimal("0"), None, Decimal("0"))
        with mock.patch.object(main, "ai_config", object()), mock.patch.object(main, "generate_with_usage", fake), \
                mock.patch.object(main.openrouter_pricing, "get_catalog", mock.AsyncMock(return_value={})), \
                mock.patch.object(main.openrouter_pricing, "ceiling", return_value=rates), \
                mock.patch.object(main, "api_cost", return_value=(Decimal("0.0001"), False)):
            out = await main.web_enhance(mode, "image", "кот", style) if style else await main.web_enhance(mode, "image", "кот")
        return out, calls[0]

    async def test_modes_differ_in_system_instruction_and_temperature(self):
        (fast_out, _, _, _), (_, _, fast_opts) = await self.run_mode("fast")
        (creative_out, _, _, _), (_, _, creative_opts) = await self.run_mode("creative")
        self.assertEqual((fast_out, creative_out), ("ответ модели", "ответ модели"))
        self.assertNotEqual(fast_opts["system"], creative_opts["system"])
        self.assertLess(fast_opts["temperature"], creative_opts["temperature"])
        self.assertTrue(0 <= fast_opts["temperature"] <= 2 and 0 <= creative_opts["temperature"] <= 2)

    async def test_selected_style_is_part_of_the_system_instruction(self):
        _, (_, prompt, opts) = await self.run_mode("fast", "Киберпанк, неоновые огни")
        self.assertEqual(prompt, "кот")
        self.assertIn("Киберпанк, неоновые огни", opts["system"])
        _, (_, _, plain) = await self.run_mode("fast")
        self.assertNotIn("визуальный стиль", plain["system"])

    def test_temperature_is_clamped_in_the_request_body(self):
        import ai_provider
        cfg = ai_provider.AIConfig(api_key="k") if hasattr(ai_provider, "AIConfig") else None
        if cfg is None:
            self.skipTest("AIConfig unavailable")
        body = ai_provider.request_body(cfg, "deepseek/deepseek-chat", "fast", [], "x", temperature=9)
        self.assertEqual(body["temperature"], 2.0)
        self.assertNotIn("temperature", ai_provider.request_body(cfg, "deepseek/deepseek-chat", "fast", [], "x"))
