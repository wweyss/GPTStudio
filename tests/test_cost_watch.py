"""Cost watch: a provider cost above the reserve alerts the admins once, a cost above the quote is counted for the summary, an unknown outcome
alerts once, the primary provider link honours a verified cost above the reserve, a chain's VModel step is recorded at its own cost.
No network, no paid calls."""
import asyncio
import datetime as dt
import json
import os
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import ai_provider
import cost_watch
import models_catalog as mc
import provider_routing
from ai_provider import AIError, TransientError, UnknownOutcome
from test_sprint6_jobs import PNG, JobCase
from test_video_references import PNG as UPLOAD   # a real, decodable PNG: uploads are validated
from test_vmodel_suite import BG, TOKEN, WM

NOW = dt.datetime(2027, 1, 2, 12, 0, tzinfo=cost_watch.MSK)


class Store:
    """The two alert / settings tables a cost watch touches."""

    def __init__(self):
        self.latch, self.settings = set(), {}

    async def claim_daily_alert(self, day, kind):
        if (day, kind) in self.latch:
            return False
        self.latch.add((day, kind))
        return True

    async def release_daily_alert(self, day, kind):
        self.latch.discard((day, kind))

    async def get_settings(self, *keys):
        return {k: self.settings[k] for k in keys if k in self.settings}

    async def set_setting(self, key, value):
        self.settings[key] = value


class WatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.sent = Store(), []

    async def alert(self, text):
        self.sent.append(text)

    async def watch(self, usd, held=70, expected=None, alert=True, job="job-1"):
        return await cost_watch.watch(self.db, self.alert if alert else None, job_id=job, slot="banana_pro", provider="kie", usd=usd, held=held,
                                      usd_rub=Decimal(100), expected=expected, now=NOW)

    async def test_cost_above_the_reserve_alerts_once_per_job(self):
        self.assertEqual(await self.watch("0.9"), {"loss"})   # 70 coins = 7 RUB = $0.07
        self.assertEqual(len(self.sent), 1)
        self.assertIn("banana_pro", self.sent[0])
        self.assertEqual(await self.watch("0.9"), {"loss"})   # the same job again (a resumed worker): no second message
        self.assertEqual(len(self.sent), 1)
        await self.watch("0.9", job="job-2")
        self.assertEqual(len(self.sent), 2)

    async def test_cost_within_the_reserve_is_silent(self):
        self.assertEqual(await self.watch("0.05"), set())
        self.assertEqual(await self.watch("0.07"), set())   # exactly the reserve is not a loss
        self.assertEqual(self.sent, [])

    async def test_no_cost_no_reserve_or_a_bad_value_is_silent(self):
        for usd in (None, 0, "0", "x", "nan", "-1"):
            self.assertEqual(await self.watch(usd), set(), usd)
        self.assertEqual(await self.watch("5", held=0), set())   # a free trial reserves nothing: nothing to compare with
        self.assertEqual(self.sent, [])

    async def test_a_failed_delivery_neither_raises_nor_silences_the_job(self):
        async def broken(text):
            raise RuntimeError("telegram down")
        self.assertEqual(await cost_watch.watch(self.db, broken, job_id="j", slot="s", provider="p", usd="1", held=10, usd_rub=Decimal(100), now=NOW), {"loss"})
        self.assertEqual(self.db.latch, set())   # given back: the next attempt may deliver
        self.assertEqual(await self.watch("1", held=10, job="j"), {"loss"})
        self.assertEqual(len(self.sent), 1)

    async def test_without_a_callback_nothing_is_sent_and_nothing_breaks(self):
        self.assertEqual(await self.watch("1", alert=False), {"loss"})
        self.assertEqual(self.db.latch, set())

    async def test_cost_above_the_quote_is_counted_for_the_summary(self):
        self.assertEqual(await self.watch("0.05", held=700, expected="0.05"), set())   # on the quote
        self.assertEqual(await self.watch("0.06", held=700, expected="0.05"), set())   # x1.2: inside the tolerance
        self.assertEqual(await self.watch("0.07", held=700, expected="0.05"), {"drift"})
        self.assertEqual(await self.watch("0.10", held=700, expected="0.05", job="j2"), {"drift"})
        self.assertEqual(self.sent, [])   # a drift is a summary line, not a message
        text = await cost_watch.drift_text(self.db, NOW)
        self.assertIn("banana_pro: 2 шт., до ×2.00", text)
        self.assertEqual(await cost_watch.drift_text(self.db, NOW + dt.timedelta(days=1)), "")   # the counters are per Moscow day
        await self.watch("0.07", held=700, expected="0.05", job="j3")   # today's counters are unaffected by the lookup above
        self.assertEqual(json.loads(self.db.settings["cost_drift"])["rows"]["banana_pro"]["n"], 3)

    async def test_a_loss_is_also_a_drift_when_the_quote_is_known(self):
        self.assertEqual(await self.watch("0.9", expected="0.05"), {"loss", "drift"})

    async def test_unknown_outcome_text_and_latch(self):
        key = cost_watch.kind("unk", "job-9")
        self.assertLessEqual(len(key), 32)   # daily_alerts.kind is VARCHAR(32)
        self.assertTrue(await cost_watch.send_once(self.db, self.alert, key, cost_watch.unknown_text("job-9", "veo", 200, "UnknownOutcome")))
        self.assertFalse(await cost_watch.send_once(self.db, self.alert, key, "again"))
        self.assertEqual(len(self.sent), 1)


class Quoted:
    async def quote(self, spec, **kw):
        return SimpleNamespace(available=True, credits=7, model=spec.model, api_usd=Decimal("0.01"), live_rates=False)


class JobWatchTests(JobCase):
    """The hook in WebJobs._execute: the reported cost of a finished job against the reserve (7 coins) and the quote ($0.01)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        store = Store()
        for name in ("claim_daily_alert", "release_daily_alert", "set_setting"):
            setattr(self.db, name, getattr(store, name))
        self.db.get_settings, self.store, self.alerts = store.get_settings, store, []

        async def alert(text):
            self.alerts.append(text)
        self.jobs.alert = alert
        rate = mock.patch.object(mc, "get_usd_rub", mock.AsyncMock(return_value=Decimal(1)))   # 7 coins = 0.7 RUB = $0.70 at 1 RUB/$
        rate.start()
        self.addCleanup(rate.stop)

    async def run_job(self, api_usd):
        async def image(*args, audio=None):
            self.backend.calls += 1
            return SimpleNamespace(data=PNG, filename="x.png", api_usd=api_usd)
        self.backend.image = image
        r = await self.post(self.form())
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        return self.db.by_id[(await r.json())["generation_id"]]

    async def test_a_reported_cost_above_the_reserve_alerts_once_and_the_job_still_settles(self):
        row = await self.run_job(Decimal("1.5"))
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", 7))   # the customer pays the reserve at most
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("резерва", self.alerts[0])
        await self.jobs._watch_cost(row, {"usd": Decimal("1.5"), "estimated": False, "provider": "kie"}, None)   # a second pass over the same job
        self.assertEqual(len(self.alerts), 1)

    async def test_a_cost_within_the_reserve_is_silent(self):
        row = await self.run_job(Decimal("0.02"))
        self.assertEqual((row["status"], self.alerts), ("succeeded", []))
        self.assertIn("flux", json.loads(self.store.settings["cost_drift"])["rows"])   # $0.02 > 1.25 x $0.01: a drift line

    async def test_an_estimated_cost_is_never_compared(self):
        row = await self.run_job(None)   # the provider reported nothing: the estimate is the quote itself
        self.assertEqual((row["status"], self.alerts, self.store.settings), ("succeeded", [], {}))

    async def test_a_broken_alert_channel_does_not_fail_the_job(self):
        async def broken(text):
            raise RuntimeError("telegram down")
        self.jobs.alert = broken
        row = await self.run_job(Decimal("1.5"))
        self.assertEqual(row["status"], "succeeded")

    async def test_an_unknown_outcome_alerts_once_and_keeps_the_reserve(self):
        async def image(*args, audio=None):
            raise UnknownOutcome("timeout after the request was accepted")
        self.backend.image = image
        r = await self.post(self.form())
        await self.settle()
        row = self.db.by_id[(await r.json())["generation_id"]]
        self.assertEqual(row["status"], "reconciliation")
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("неизвестен", self.alerts[0])
        await self.jobs._alert_unknown(row, UnknownOutcome("x"))   # the same job again
        self.assertEqual(len(self.alerts), 1)


class ChainStepCostTests(JobCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test", **TOKEN})
        env.start()
        self.addCleanup(env.stop)

    async def test_a_vmodel_step_is_recorded_at_its_own_cost_not_the_tiers(self):
        usd = {BG: Decimal("0.03"), WM: Decimal("0.05")}

        async def quote(spec, **kw):
            return SimpleNamespace(available=True, credits=7, model=spec.model, api_usd=usd.get(spec.key, Decimal("0.01")), live_rates=False)

        async def vmodel(model, links, prompt="", on_request=None, resume=None):
            return SimpleNamespace(data=PNG, filename="v.png", api_usd=None)
        self.backend.quote, self.backend.vmodel = quote, vmodel
        saved = {}
        original = self.db.save_job_result

        async def save(jid, result, **kw):
            saved.update(kw)
            return await original(jid, result, **kw)
        self.db.save_job_result = save
        fd = self.form(action="photo_edit", model=None, edit_tier="speed", edit_preset="erase,rmbg", prompt="")
        fd.add_field("images[]", UPLOAD, filename="0.png", content_type="image/png")
        r = await self.post(fd)
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        self.assertEqual(saved["api_usd"], Decimal("0.08"))   # 0.05 (erase) + 0.03 (rmbg), never 2 x the tier's 0.01
        self.assertTrue(saved["estimated"])


class PrimaryLinkCapTests(unittest.IsolatedAsyncioTestCase):
    COSTS = json.dumps({"banana_pro": {"kie": 0.5, "fal": 0.01}, "text:vendor/model": {"openrouter": 0.5}})

    async def chain(self, max_usd, **env):
        calls = []

        def link(name):
            async def call():
                calls.append(name)
                return name
            return call
        with mock.patch.dict(os.environ, {"PROVIDER_COSTS_JSON": self.COSTS, **env}):
            try:
                result = await provider_routing.run_chain("banana_pro", {"kie": link("kie"), "fal": link("fal")}, "kie", pinned="kie", max_usd=max_usd)
            except AIError as error:
                return calls, error
        return calls, result

    async def test_a_verified_primary_cost_above_the_reserve_is_skipped(self):
        calls, result = await self.chain(0.07)
        self.assertEqual((calls, result[1]), (["fal"], "fal"))   # the verified $0.50 primary is never called, the cheap verified link serves

    async def test_every_link_above_the_reserve_fails_without_a_call(self):
        with mock.patch.dict(os.environ, {"PROVIDER_COSTS_JSON": json.dumps({"banana_pro": {"kie": 0.5, "fal": 0.6}})}):
            calls = []

            async def call():
                calls.append(1)
            with self.assertRaises(AIError):
                await provider_routing.run_chain("banana_pro", {"kie": call, "fal": call}, "kie", max_usd=0.07)
        self.assertEqual(calls, [])   # nothing was sent: the job is refunded in full

    async def test_an_unknown_cost_or_no_ceiling_never_blocks_the_primary(self):
        calls, result = await self.chain(None)
        self.assertEqual((calls, result[1]), (["kie"], "kie"))   # outside a job there is no ceiling
        with mock.patch.dict(os.environ, {"PROVIDER_COSTS_JSON": ""}):
            calls = []

            async def call():
                calls.append(1)
                return "ok"
            result = await provider_routing.run_chain("banana_pro", {"kie": call}, "kie", max_usd=0.0001)
        self.assertEqual((calls, result[1]), ([1], "kie"))   # no operator price: never guessed, never blocked

    async def test_a_primary_cost_inside_the_reserve_is_called(self):
        calls, result = await self.chain(1.0)
        self.assertEqual((calls, result[1]), (["kie"], "kie"))   # the pinned link is verified at $0.50 <= $1.00: it serves, the cheaper one stays a fallback

    async def test_text_primary_link_above_the_reserve_is_skipped(self):
        sent = []

        async def once(config, model, *args, **kw):
            sent.append(model)
            return ai_provider.TextResult(text="x", usage={}, finish_reason="stop") if hasattr(ai_provider, "TextResult") else "x"
        holder = {"max_usd": 0.07}
        token = ai_provider.PROVIDER_USED.set(holder)
        try:
            with mock.patch.dict(os.environ, {"PROVIDER_COSTS_JSON": self.COSTS}), mock.patch.object(ai_provider, "_generate_once", once):
                with self.assertRaises(AIError):
                    await ai_provider.generate_with_usage(ai_provider.AIConfig(api_key="k"), "vendor/model", "fast", [], "hi", chain=["openrouter"])
        finally:
            ai_provider.PROVIDER_USED.reset(token)
        self.assertEqual(sent, [])   # the verified text cost is above the reserve: nothing was sent


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_evening_summary_lists_jobs_that_cost_more_than_quoted(self):
        import daily_reports
        db = Store()
        await cost_watch.watch(db, None, job_id="j", slot="flux", provider="kie", usd="0.09", held=7000, usd_rub=Decimal(100), expected="0.03", now=NOW)

        async def report(now):
            return {"day": "d", "total_usd": 1.0, "openrouter_usd": 1.0, "fal_usd": 0.0, "estimated_usd": 0.0, "topup_stars": 1, "topup_rub": 1.0,
                    "spent_credits": 10, "margin_usd": 0.5}
        sent = []

        async def notify(text):
            sent.append(text)
        platform = SimpleNamespace(db=db, daily_report_data=report)
        self.assertTrue(await daily_reports.send_summary(platform, notify, NOW))
        self.assertIn("Себестоимость выше котировки", sent[0])
        self.assertIn("flux: 1 шт., до ×3.00", sent[0])
        clean = Store()
        sent.clear()
        self.assertTrue(await daily_reports.send_summary(SimpleNamespace(db=clean, daily_report_data=report), notify, NOW))
        self.assertNotIn("Себестоимость выше котировки", sent[0])   # nothing over the quote: the summary is unchanged


if __name__ == "__main__":
    unittest.main()
