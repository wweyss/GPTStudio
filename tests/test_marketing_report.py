import csv
import io
import unittest
from datetime import datetime, timedelta, timezone

from marketing.report import (COUNT_FIELDS, CoverageUnavailable, cohort_csv,
                              performance_csv, performance_row, report_period, safe_text_cell)


class ReportTests(unittest.TestCase):
    def test_bounds_and_coverage(self):
        start = "2026-12-01T00:00:00+03:00"
        end = "2026-12-02T00:00:00+03:00"
        cutoff = "2026-12-03T00:00:00+03:00"
        with self.assertRaises(CoverageUnavailable):
            report_period(start, end, cutoff, None)
        with self.assertRaises(CoverageUnavailable):
            report_period(start, end, cutoff, end)
        with self.assertRaises(ValueError):
            report_period(start, cutoff, end, start)
        with self.assertRaises(ValueError):
            report_period(start, end, "2028-01-01T00:00:00+03:00", start)
        period = report_period(start, end, cutoff, start)
        self.assertEqual(period["start"], datetime(2026, 11, 30, 21, tzinfo=timezone.utc))

    def test_csv_escapes_excel_formulas_and_preserves_known_zero(self):
        rows = list(csv.reader(io.StringIO(cohort_csv([dict(
            campaign_name="  =HYPERLINK(1)", platform_name="Канал",
            utm_source="@test", new_registrations=0, activated_users=0,
        )]).lstrip("\ufeff")), delimiter=";"))
        self.assertEqual(rows[1][:6], ["", "'  =HYPERLINK(1)", "Канал", "'@test", "0", "0"])
        self.assertEqual(safe_text_cell("\nhello"), "'\nhello")
        self.assertEqual(safe_text_cell(None), "")

    def test_performance_known_zero_and_incomplete_coverage(self):
        cutoff = datetime(2026, 12, 18, tzinfo=timezone.utc)
        common = dict.fromkeys(COUNT_FIELDS, 0)
        common.update(created_at=cutoff-timedelta(days=1), complete_coverage=True,
                      spend_kopecks=120000, actual_views=1000, campaign_name="=1+1")
        current = performance_row(common, cutoff)
        self.assertEqual(current["eligible_clicks"], 0)
        self.assertEqual(current["repeat_topups"], 0)
        self.assertEqual(current["cpm_rub"], 1200)
        self.assertEqual(current["ctr_pct"], 0)
        self.assertIsNone(current["cac_rub"])
        self.assertIsNone(current["roas_pct"])
        old = performance_row(dict(common, complete_coverage=False), cutoff)
        self.assertTrue(all(old[k] is None for k in COUNT_FIELDS))
        self.assertEqual(old["cpm_rub"], 1200)
        self.assertIsNone(old["ctr_pct"])
        self.assertIn("'=1+1", performance_csv([current]))

    def test_cash_roas_uses_real_rub_received_from_acquired_accounts(self):
        cutoff = datetime(2026, 12, 18, tzinfo=timezone.utc)
        data = dict.fromkeys(COUNT_FIELDS, 0)
        data.update(created_at=cutoff-timedelta(days=1), complete_coverage=True, spend_kopecks=100000, actual_views=1000,
                    received_rub_kopecks=250000, refunded_rub_kopecks=0, refunded_stars=0, received_stars=0)
        self.assertEqual(performance_row(data, cutoff)["cash_roas_pct"], 250)
        self.assertIsNone(performance_row(dict(data, spend_kopecks=None), cutoff)["cash_roas_pct"])
        self.assertIsNone(performance_row(dict(data, complete_coverage=False), cutoff)["cash_roas_pct"])
        self.assertIsNone(performance_row(dict(data, received_rub_kopecks=None), cutoff)["cash_roas_pct"])

    def test_performance_denominators_and_browser_expiry(self):
        cutoff = datetime(2026, 12, 18, tzinfo=timezone.utc)
        data = dict.fromkeys(COUNT_FIELDS, 0)
        data.update(created_at=cutoff-timedelta(days=31), complete_coverage=True,
                    spend_kopecks=150000, actual_views=1000, eligible_clicks=100,
                    observed_browsers=80, new_registrations=20, activated_users=10,
                    new_paying_users=5, completed_topups=9)
        row = performance_row(data, cutoff)
        self.assertEqual(row["repeat_topups"], 4)
        self.assertEqual(row["cac_rub"], 300)
        self.assertEqual(row["cpl_rub"], 75)
        self.assertEqual(row["ctr_pct"], 10)
        self.assertIsNone(row["observed_browsers"])
        self.assertIsNone(row["cr_registration_pct"])
        self.assertIsNone(row["romi_pct"])

    def test_nominal_projection_excludes_bonus_and_blocks_missing_cost(self):
        from marketing.facts import nominal
        row = dict(complete_coverage=True, unknown_paid=0, paid_credits=100,
                   unknown_cost=0, api_actual_usd="0.02", api_estimated_usd="0.01", spend_kopecks=100)
        valued = nominal(row, 100)
        self.assertEqual(float(valued["nominal_paid_rub"]), 10)
        self.assertEqual(float(valued["api_cost_rub"]), 3)
        self.assertEqual(float(valued["nominal_result_rub"]), 4.75)
        self.assertIsNone(nominal(dict(row, unknown_cost=1),100)["nominal_romi_pct"])
        self.assertIsNone(nominal(dict(row, unknown_paid=1),100)["nominal_paid_rub"])
        self.assertEqual(nominal(dict(row, complete_coverage=False),100),{})
