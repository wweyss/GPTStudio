import asyncio
import datetime as dt
import os
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import daily_reports
import models_catalog as mc
import pricing
import provider_prices

SLUG = "google/gemini-3.1-flash-lite-image"


def snap(usd):
    return {"openrouter": {SLUG: {"image_usd": str(usd)}}}


class LiveRaiseTests(unittest.IsolatedAsyncioTestCase):
    async def quote(self, key, live):
        memory = {"snap": snap(live) if live is not None else None}
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.dict(provider_prices._memory, memory):
            return await mc.quote(mc.ALL[key], {}, Decimal(85), {})

    async def test_a_live_rise_reaches_the_customer_price(self):
        base = await self.quote("edit_speed", None)
        self.assertEqual(base.api_usd, Decimal("0.0336"))
        raised = await self.quote("edit_speed", "0.05")
        self.assertEqual(raised.api_usd, Decimal("0.05"))
        self.assertEqual(raised.credits, pricing.fixed_price(Decimal("0.05"), 85, "image"))
        self.assertGreater(raised.credits, base.credits)

    async def test_a_live_cut_never_lowers_the_price(self):
        self.assertEqual((await self.quote("edit_speed", "0.01")).credits, (await self.quote("edit_speed", None)).credits)

    async def test_an_implausible_live_value_is_ignored(self):
        self.assertEqual((await self.quote("edit_speed", "0.5")).api_usd, Decimal("0.0336"))   # > 3x the catalog figure: a parse error, not a tariff

    async def test_tier_and_video_are_untouched(self):
        spec = mc.ALL["banana3"]
        with mock.patch.object(provider_prices, "cached_override_usd", return_value=Decimal("0.1")):
            self.assertEqual(mc.live_raise_usd(mc.ALL["kling_5"], Decimal("0.3")), Decimal("0.3"))
            self.assertEqual(mc.live_raise_usd(spec, Decimal("0.045")), Decimal("0.1"))   # image slot: raised
            with mock.patch.object(provider_prices, "primary_provider", return_value="kie"):
                self.assertEqual(mc.live_raise_usd(spec, Decimal("0.045")), Decimal("0.045"))   # admin switched it away from OpenRouter


class FakeDB:
    def __init__(self, summary=None, rows=None):
        self.latch, self.summary, self.rows = set(), summary or {}, rows or []

    async def release_daily_alert(self, day, kind):
        self.latch.discard((day, kind))

    async def claim_daily_alert(self, day, kind):
        if (day, kind) in self.latch:
            return False
        self.latch.add((day, kind))
        return True

    async def margin_audit(self, start, end, usd_rub, *, only_anomalies=False):
        return {"summary": self.summary, "rows": self.rows, "low_margin_threshold_pct": 50.0}


def row(key, db, live, pct):
    return {"key": key, "name": key, "db_credits": db, "live_credits": live, "drift_pct": pct, "db_usd": 0.02, "live_usd": 0.03}


class AlertTests(unittest.IsolatedAsyncioTestCase):
    NOW = dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=3)))

    def platform(self, rows, db=None):
        async def table(snapshot):
            return rows
        return SimpleNamespace(db=db or FakeDB(), pricing_table=table, DRIFT_PCT=5)

    async def run_check(self, platform):
        sent = []

        async def notify(text):
            sent.append(text)
        with mock.patch.dict(provider_prices._memory, {"snap": {"x": 1}}), mock.patch.object(daily_reports, "get_usd_rub", mock.AsyncMock(return_value=85)):
            kinds = await daily_reports.check_price_alerts(platform, notify, self.NOW)
        return kinds, sent

    async def test_undercharging_model_alerts_once_per_set_and_day(self):
        platform = self.platform([row("edit_speed", 71, 95, 33.8), row("a", 100, 101, 1.0), row("b", 100, 80, -20.0)])
        kinds, sent = await self.run_check(platform)
        self.assertEqual(len(kinds), 1)
        self.assertIn("edit_speed", sent[0])
        self.assertNotIn("• b:", sent[0])   # a cheaper tariff is not a loss
        self.assertNotIn("• a:", sent[0])   # below the 5 % threshold
        self.assertEqual((await self.run_check(platform))[0], [])   # same set, same day: silent

    async def test_a_new_model_in_the_set_alerts_again(self):
        platform = self.platform([row("edit_speed", 71, 95, 33.8)])
        await self.run_check(platform)
        platform.pricing_table = self.platform([row("edit_speed", 71, 95, 33.8), row("flux", 70, 90, 28.0)]).pricing_table
        self.assertEqual(len((await self.run_check(platform))[0]), 1)

    async def test_flat_by_design_voice_clone_is_not_an_alert(self):
        kinds, sent = await self.run_check(self.platform([row("voice_clone", 50, 82, 64.0)]))
        self.assertEqual((kinds, sent), ([], []))

    async def test_loss_and_low_margin_sales_alert(self):
        db = FakeDB({"loss_count": 1, "low_margin_count": 2},
                    [{"model": "banana_pro", "anomalies": ["loss"]}, {"model": "flux", "anomalies": ["low_margin"]}, {"model": "zzz", "anomalies": ["missing_cost"]}])
        kinds, sent = await self.run_check(self.platform([], db))
        self.assertEqual(len(kinds), 1)
        self.assertIn("banana_pro, flux", sent[0])
        self.assertNotIn("zzz", sent[0].split("Модели:")[1])

    async def test_failed_delivery_releases_the_latch(self):
        platform = self.platform([row("edit_speed", 71, 95, 33.8)])

        async def broken(text):
            raise RuntimeError("telegram down")
        with mock.patch.dict(provider_prices._memory, {"snap": {"x": 1}}), mock.patch.object(daily_reports, "get_usd_rub", mock.AsyncMock(return_value=85)):
            with self.assertRaises(RuntimeError):
                await daily_reports.check_price_alerts(platform, broken, self.NOW)
        self.assertEqual(len((await self.run_check(platform))[0]), 1)   # the next cycle still tells the admins

    async def test_an_automatic_lift_is_announced_once_per_level(self):
        lifted = {**row("edit_speed", 95, 95, 0.0), "db_usd": 0.05, "provider_id": "openrouter"}
        platform = self.platform([lifted])
        kinds, sent = await self.run_check(platform)
        self.assertEqual(len(kinds), 1)
        self.assertIn("поднята автоматически", sent[0])
        later = dt.datetime(2027, 1, 3, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=3)))
        with mock.patch.dict(provider_prices._memory, {"snap": {"x": 1}}), mock.patch.object(daily_reports, "get_usd_rub", mock.AsyncMock(return_value=85)):
            self.assertEqual(await daily_reports.check_price_alerts(platform, mock.AsyncMock(), later), [])   # next day, same level: no repeat

    async def test_clean_day_is_silent(self):
        self.assertEqual(await self.run_check(self.platform([row("a", 100, 100, 0.0)], FakeDB({"loss_count": 0, "low_margin_count": 0}))), ([], []))


if __name__ == "__main__":
    unittest.main()
