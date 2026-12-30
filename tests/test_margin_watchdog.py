"""Watchdog arithmetic, full-window versus filtered rows, and guarded HTTP route."""
import datetime as dt
import os
import unittest
from decimal import Decimal
from unittest import mock

import anti_abuse
from margin_watchdog import MarginAudit, evaluate
from test_perf_auth_privacy import PanelCase, ADMIN

NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)


def operation(**kwargs):
    return dict(job_id="job", ledger_id=8, user_id=123, source="web", model="m",
                provider_used="kie", created_at=NOW, observed_at=NOW,
                credits_charged=100, api_usd=Decimal("0.02"),
                api_usd_estimated=False) | kwargs


class MarginMathTests(unittest.TestCase):
    def test_credit_rate_and_fee(self):
        row = evaluate(operation(), Decimal(100))
        self.assertEqual(row["revenue_rub"], Decimal(10))
        self.assertEqual(row["api_cost_rub"], Decimal(2))
        self.assertEqual(row["gross_margin_pct"], Decimal(80))
        self.assertEqual(row["net_revenue_rub"], Decimal("8.75"))
        self.assertEqual(row["net_profit_rub"], Decimal("6.75"))
        self.assertEqual(row["net_margin_pct"], Decimal("6.75") / Decimal("8.75") * 100)
        self.assertEqual(row["anomalies"], [])

    def test_loss_low_margin_and_exact_boundary(self):
        rate = Decimal(100)
        loss = evaluate(operation(api_usd=Decimal("0.100001")), rate)
        self.assertEqual(loss["anomalies"], ["loss", "low_margin"])
        self.assertLess(loss["gross_profit_rub"], 0)
        self.assertEqual(evaluate(operation(api_usd=Decimal("0.05")), rate)["anomalies"], [])
        self.assertEqual(evaluate(operation(api_usd=Decimal("0.050001")), rate)["anomalies"], ["low_margin"])
        self.assertEqual(evaluate(operation(api_usd=Decimal("0.1")), rate)["anomalies"], ["low_margin"])
        net_loss = evaluate(operation(api_usd=Decimal("0.095")), rate)
        self.assertGreater(net_loss["gross_profit_rub"], 0)
        self.assertLess(net_loss["net_profit_rub"], 0)

    def test_unknown_cost_not_treated_as_zero_margin(self):
        for value in (None, Decimal(0), Decimal("-1")):
            row = evaluate(operation(api_usd=value), Decimal(100))
            self.assertIn("missing_cost", row["anomalies"])
            self.assertIsNone(row["api_cost_rub"])
            self.assertIsNone(row["gross_margin_pct"])
        free = evaluate(operation(credits_charged=0, api_usd=Decimal(".01")), Decimal(100))
        self.assertEqual(free["anomalies"], [])  # free generation: acquisition cost, not a loss
        self.assertIsNone(free["gross_margin_pct"])
        self.assertEqual(free["net_profit_rub"], Decimal(-1))

    def test_full_scope_summary_filters_only_latest_rows(self):
        audit = MarginAudit(100, only_anomalies=True)
        for i in range(60):
            audit.add(operation(job_id=str(i), api_usd=Decimal(".01") if i < 55 else Decimal(".15")))
        p = audit.payload()
        self.assertEqual(p["summary"]["total_requests"], 60)
        self.assertEqual(p["summary"]["revenue_rub"], 600)
        self.assertEqual(p["summary"]["loss_count"], 5)
        self.assertEqual(p["summary"]["low_margin_count"], 5)
        self.assertEqual(p["summary"]["anomaly_count"], 5)
        self.assertEqual([x["job_id"] for x in p["rows"]], ["55","56","57","58","59"])
        self.assertEqual(p["summary"]["api_cost_rub"], 130)
        self.assertEqual(p["summary"]["net_profit_rub"], 395)
        all_rows = MarginAudit(100)
        for i in range(60):
            all_rows.add(operation(job_id=str(i)))
        self.assertEqual(len(all_rows.payload()["rows"]), 50)
        self.assertEqual(all_rows.payload()["summary"]["total_requests"], 60)

    def test_estimates_and_partial_coverage(self):
        audit = MarginAudit(100)
        audit.add(operation(api_usd_estimated=True))
        result = audit.payload()["summary"]
        self.assertEqual(result["estimated_api_cost_rub"], 2)
        self.assertEqual(result["gross_margin_pct"], 80)
        self.assertIsNone(result["actual_margin_pct"])
        audit.add(operation(api_usd=None))
        result = audit.payload()["summary"]
        self.assertIsNone(result["api_cost_rub"])
        self.assertEqual(result["known_api_cost_rub"], 2)
        self.assertEqual(result["unknown_cost_count"], 1)
        self.assertIsNone(result["net_profit_rub"])
        self.assertEqual(result["missing_cost_count"], 1)

    def test_empty_and_mismatch(self):
        audit = MarginAudit(100)
        empty = audit.payload()["summary"]
        self.assertEqual(empty["total_requests"], 0)
        self.assertEqual(empty["api_cost_rub"], 0)
        self.assertIsNone(empty["gross_margin_pct"])
        self.assertEqual(evaluate(operation(settlement_mismatch=True), Decimal(100))["anomalies"],
                         ["settlement_mismatch"])


class MarginHttpTests(PanelCase):
    async def test_only_admin_and_valid_query_can_read(self):
        self.db.margin_audit = mock.AsyncMock(return_value=MarginAudit(100).payload())
        with mock.patch.dict(os.environ, ADMIN), mock.patch("web_admin.get_usd_rub", new_callable=mock.AsyncMock, return_value=Decimal(100)):
            self.db.tg[self.uid] = 5
            res = await self.client.get("/api/admin/margin-audit?window=24h")
            self.assertEqual(res.status, 404)
            self.db.margin_audit.assert_not_awaited()
            self.db.tg[self.uid] = 777
            for query in ("window=7h", "only_anomalies=true", "window=1h&window=24h", "junk=1"):
                res = await self.client.get("/api/admin/margin-audit?" + query)
                self.assertEqual(res.status, 400)
            self.db.margin_audit.assert_not_awaited()
            res = await self.client.get("/api/admin/margin-audit?window=24h&only_anomalies=0")
            self.assertEqual(res.status, 200)
            self.assertIn("no-store", res.headers["Cache-Control"])
            body = await res.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["window"], "24h")
            args = self.db.margin_audit.await_args
            self.assertEqual(args.args[1] - args.args[0], dt.timedelta(hours=24))
            self.assertFalse(args.kwargs["only_anomalies"])
            self.client.session.cookie_jar.clear()
            self.assertEqual((await self.client.get("/api/admin/margin-audit")).status, 404)

    async def test_rate_limit_and_failure(self):
        # The platform fixture may name the instance platform differently;
        # locate the registered bound handler, not a bypass of authorization.
        handler = next(r.handler for r in self.client.server.app.router.routes()
                       if r.resource.canonical == "/api/admin/margin-audit")
        platform = handler.__self__
        platform.guard = anti_abuse.AbuseGuard(self.db, ip_limit=1, ip_window=600)
        self.db.margin_audit = mock.AsyncMock(side_effect=RuntimeError("db unavailable"))
        with mock.patch.dict(os.environ, ADMIN), mock.patch("web_admin.get_usd_rub", new_callable=mock.AsyncMock, return_value=Decimal(100)):
            self.db.tg[self.uid] = 777
            response = await self.client.get("/api/admin/margin-audit")
            self.assertEqual(response.status, 503)
            self.assertNotIn("db unavailable", await response.text())
            response = await self.client.get("/api/admin/margin-audit")
            self.assertEqual(response.status, 429)
            self.assertEqual(self.db.margin_audit.await_count, 1)
