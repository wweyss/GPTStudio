"""Cohort counts and CSV; financial data deliberately stays unavailable until billing integration."""
import csv
import io
from decimal import Decimal
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from .attribution import ACCOUNT_CTES
from .facts import CONFIRMED_FACTS, STORED_FACTS, FINANCE_USER, FINANCE_KEYS, NOMINAL_KEYS, nominal
from .domain import aware_datetime, placement_metrics, uuid_value, required_text

FIELDS = (
    "placement_id", "campaign_name", "platform_name", "utm_source",
    "new_registrations", "activated_users", "new_paying_users",
    "repeat_paying_users", "completed_topups",
)


# Lifetime placement totals and costs intentionally share the same scope. A date
# filter on registrations alone must not be used to calculate lifetime CAC.
COUNT_FIELDS = ("raw_clicks", "suspicious_clicks", "eligible_clicks", "observed_browsers",
                "unidentified_clicks", "new_registrations", "activated_users",
                "new_paying_users", "repeat_paying_users", "completed_topups",
                "repeat_topups", "existing_reengaged_users")
METRIC_FIELDS = ("cpm_rub", "ctr_pct", "cpc_rub", "cpl_rub", "cpa_rub", "cac_rub",
                 "cr_registration_pct", "cr_activation_pct", "cr_payment_pct",
                 "arppu_rub", "roas_pct", "romi_pct")
PERFORMANCE_FIELDS = (
    "placement_id", "campaign_id", "campaign_name", "platform_name",
    "utm_source", "creative_name", "published_at", "spend_kopecks",
    "actual_views", "complete_coverage", *COUNT_FIELDS, *METRIC_FIELDS, *FINANCE_KEYS, *NOMINAL_KEYS,
)


def performance_row(row, cutoff, usd_rub=None):
    """Prepare a placement snapshot, never present incomplete coverage as zero."""
    row = dict(row)
    if not row["complete_coverage"]:
        for key in (*COUNT_FIELDS, *FINANCE_KEYS):
            row[key] = None
    elif (row["created_at"] < cutoff - timedelta(days=30)
          or row["unidentified_clicks"] != 0):
        # The browser cookie/identifier is intentionally temporary.
        row["observed_browsers"] = None
    if row["complete_coverage"]:
        row["repeat_topups"] = row["completed_topups"] - row["new_paying_users"]
    row.update(placement_metrics(
        spend_kopecks=row["spend_kopecks"], views=row["actual_views"],
        clicks=row["eligible_clicks"], registrations=row["new_registrations"],
        activations=row["activated_users"], new_payers=row["new_paying_users"],
    ))
    # A browser is not a canonical user; registration CR across destinations
    # cannot use observed browsers as its denominator.
    # Cash ROAS: real RUB received from the placement's acquired accounts (payment_intents, first touch) / entered spend; Stars are not converted.
    received, spend = row.get("received_rub_kopecks"), row.get("spend_kopecks")
    row["cash_roas_pct"] = None if not row["complete_coverage"] or received is None or not spend else Decimal(received) / Decimal(spend) * 100
    if row.get("unknown_paid") is not None:
        row.update(nominal(row, usd_rub))
    return {key: row.get(key) for key in PERFORMANCE_FIELDS}


def report_period(cohort_from, cohort_to, observed_to, coverage_from):
    """Separate acquisition period [from,to) from observation cutoff.

    coverage_from must be the operator-confirmed start of complete attributed
    account and successful-operation collection; no historical zeros invented.
    """
    if coverage_from is None:
        raise CoverageUnavailable("Сбор полной статистики ещё не подключён")
    start = aware_datetime(cohort_from)
    end = aware_datetime(cohort_to)
    cutoff = aware_datetime(observed_to)
    coverage = aware_datetime(coverage_from)
    if start < coverage:
        raise CoverageUnavailable("Период начинается до подключения полной статистики")
    if not start < end <= cutoff or cutoff - start > timedelta(days=366):
        raise ValueError("Период наблюдения: до 366 дней, окончание после периода привлечения")
    return dict(start=start, end=end, cutoff=cutoff)


class CoverageUnavailable(ValueError):
    pass


class MarketingReport:
    def __init__(self, *, confirmed=False, usd_rub=None):
        self.confirmed = confirmed
        self.facts = CONFIRMED_FACTS if confirmed else STORED_FACTS
        self.usd_rub = usd_rub

    async def cohorts(self, conn, *, cohort_from, cohort_to, observed_to, coverage_from):
        args = report_period(cohort_from, cohort_to, observed_to, coverage_from)
        # Preaggregate per canonical user before joining campaign data: avoids
        # N*M multiplication between payment rows, jobs and account aliases.
        result = await conn.execute(text(f"""
            WITH RECURSIVE {ACCOUNT_CTES}, {self.facts},
            acquired AS (
                SELECT a.canonical_id, a.registered_at, f.placement_id
                  FROM accounts a LEFT JOIN first_touches f USING (canonical_id)
                 WHERE a.registered_at>=:start AND a.registered_at<:end
            ),
            lifecycle AS (
                SELECT c.canonical_id,
                       count(*) FILTER (WHERE e.event_type='generation_completed') AS successful_generations,
                       count(*) FILTER (WHERE e.event_type='topup_completed') AS successful_topups
                  FROM acquired c JOIN account_map m USING (canonical_id)
                  JOIN operation_facts e ON e.user_id=m.original_id
                 WHERE e.occurred_at>=c.registered_at AND e.occurred_at<:cutoff
                   AND e.event_type IN ('generation_completed','topup_completed')
                 GROUP BY c.canonical_id
            )
            SELECT c.placement_id, mc.name AS campaign_name, p.platform_name, p.utm_source,
                   count(*) AS new_registrations,
                   count(*) FILTER (WHERE l.successful_generations>0) AS activated_users,
                   count(*) FILTER (WHERE l.successful_topups>0) AS new_paying_users,
                   count(*) FILTER (WHERE l.successful_topups>1) AS repeat_paying_users,
                   COALESCE(sum(l.successful_topups),0)::bigint AS completed_topups
              FROM acquired c LEFT JOIN lifecycle l USING (canonical_id)
              LEFT JOIN marketing_placements p ON p.id=c.placement_id
              LEFT JOIN marketing_campaigns mc ON mc.id=p.campaign_id
             GROUP BY c.placement_id, mc.name, p.platform_name, p.utm_source
             ORDER BY new_registrations DESC, c.placement_id NULLS LAST
        """), args)
        return [dict(row) for row in result.mappings()]


    async def placement_snapshot(self, conn, *, coverage_from, campaign_id=None,
                                 placement_id=None, source=None, creative=None):
        """One current, lifetime snapshot. Only complete coverage enables CAC/CPA.

        All spend/actual views refer to the whole placement, not a selected
        signup or operation date window. Source/creative/IDs filter whole rows.
        """
        if coverage_from is None:
            raise CoverageUnavailable("Сбор полной статистики ещё не подключён")
        cutoff = datetime.now(timezone.utc)
        coverage = aware_datetime(coverage_from)
        if coverage >= cutoff:
            raise CoverageUnavailable("Период полной статистики ещё не начался")
        args = {"coverage": coverage, "cutoff": cutoff}
        conditions = []
        for field, value, validator in (
            ("campaign_id", campaign_id, uuid_value),
            ("id", placement_id, uuid_value),
            ("utm_source", source, lambda v: required_text(v, "Источник", 100)),
            ("creative_name", creative, lambda v: required_text(v, "Креатив", 200)),
        ):
            if value is not None:
                args[field] = validator(value)
                conditions.append(f"p.{field}=:{field}")
        where = " AND ".join(["p.created_at<:cutoff", *conditions])
        user_finance = ", " + FINANCE_USER if self.confirmed else ""
        grouped_finance = "".join(f", COALESCE(sum(l.{k}),0) AS {k}" for k in FINANCE_KEYS[:7]) if self.confirmed else ""
        output_finance = "".join(f", COALESCE(v.{k},0) AS {k}" for k in FINANCE_KEYS[:7]) if self.confirmed else ""
        cash_cte = """,
            cash AS (
                SELECT c.placement_id,
                    COALESCE(sum(p.amount_minor) FILTER (WHERE p.currency='RUB' AND p.paid_at>=c.registered_at AND p.paid_at<:cutoff),0) AS received_rub_kopecks,
                    COALESCE(sum(CASE
                        WHEN p.refund_events <> '[]'::jsonb THEN (
                            SELECT sum(CAST(event->>'minor' AS bigint)) FROM jsonb_array_elements(p.refund_events) AS event
                            WHERE CAST(event->>'at' AS timestamptz)>=c.registered_at AND CAST(event->>'at' AS timestamptz)<:cutoff)
                        WHEN p.status='refunded' AND p.refunded_at>=c.registered_at AND p.refunded_at<:cutoff THEN p.amount_minor
                    END) FILTER (WHERE p.currency='RUB'),0) AS refunded_rub_kopecks,
                    COALESCE(sum(p.amount_minor) FILTER (WHERE p.currency='XTR' AND p.refunded_at>=c.registered_at AND p.refunded_at<:cutoff),0) AS refunded_stars
                FROM acquired c JOIN account_map m USING (canonical_id)
                JOIN payment_intents p ON p.user_id=m.original_id
                WHERE p.paid_at>=c.registered_at AND p.paid_at<:cutoff
                GROUP BY c.placement_id
            )""" if self.confirmed else ""
        cash_join = "LEFT JOIN cash h ON h.placement_id=s.id" if self.confirmed else ""
        if self.confirmed:
            output_finance += "".join(f", COALESCE(h.{k},0) AS {k}" for k in FINANCE_KEYS[7:])
        result = await conn.execute(text(f"""
            WITH RECURSIVE {ACCOUNT_CTES}, {self.facts},
            selected AS (
                SELECT p.*, mc.name AS campaign_name
                  FROM marketing_placements p JOIN marketing_campaigns mc ON mc.id=p.campaign_id
                 WHERE {where}
            ),
            click_counts AS (
                SELECT c.placement_id, count(*) AS raw_clicks,
                       count(*) FILTER (WHERE c.suspected_automation) AS suspicious_clicks,
                       count(*) FILTER (WHERE NOT c.suspected_automation) AS eligible_clicks,
                       count(DISTINCT c.browser_id) FILTER (WHERE NOT c.suspected_automation) AS observed_browsers,
                       count(*) FILTER (WHERE NOT c.suspected_automation AND c.browser_id IS NULL) AS unidentified_clicks
                  FROM marketing_clicks c JOIN selected s ON s.id=c.placement_id
                 WHERE c.occurred_at>=:coverage AND c.occurred_at<:cutoff
                 GROUP BY c.placement_id
            ),
            acquired AS (
                SELECT a.canonical_id, a.registered_at, f.placement_id
                  FROM accounts a JOIN first_touches f USING (canonical_id)
                  JOIN selected s ON s.id=f.placement_id
                 WHERE a.registered_at>=:coverage AND a.registered_at<:cutoff
            ),
            lifecycle AS (
                SELECT c.canonical_id,
                       count(*) FILTER (WHERE e.event_type='generation_completed') AS successful_generations,
                       count(*) FILTER (WHERE e.event_type='topup_completed') AS successful_topups {user_finance}
                  FROM acquired c JOIN account_map m USING (canonical_id)
                  JOIN operation_facts e ON e.user_id=m.original_id
                 WHERE e.occurred_at>=c.registered_at AND e.occurred_at<:cutoff
                   AND e.event_type IN ('generation_completed','topup_completed','enhancement')
                 GROUP BY c.canonical_id
            ),
            conversion_counts AS (
                SELECT c.placement_id, count(*) AS new_registrations,
                       count(*) FILTER (WHERE l.successful_generations>0) AS activated_users,
                       count(*) FILTER (WHERE l.successful_topups>0) AS new_paying_users,
                       count(*) FILTER (WHERE l.successful_topups>1) AS repeat_paying_users,
                       COALESCE(sum(l.successful_topups),0)::bigint AS completed_topups {grouped_finance}
                  FROM acquired c LEFT JOIN lifecycle l USING (canonical_id)
                 GROUP BY c.placement_id
            ),
            existing AS (
                SELECT t.placement_id, count(DISTINCT t.canonical_id) AS existing_reengaged_users
                  FROM touches t JOIN accounts a USING (canonical_id)
                  JOIN selected s ON s.id=t.placement_id
                  LEFT JOIN first_touches f USING (canonical_id)
                 WHERE t.occurred_at>a.registered_at AND t.occurred_at>=:coverage
                   AND t.occurred_at<:cutoff
                   AND f.placement_id IS DISTINCT FROM t.placement_id
                 GROUP BY t.placement_id
            ){cash_cte}
            SELECT s.id AS placement_id, s.campaign_id, s.campaign_name, s.platform_name,
                   s.utm_source, s.creative_name, s.published_at, s.spend_kopecks,
                   s.actual_views, s.created_at,
                   (s.created_at>=:coverage AND
                    (s.published_at IS NULL OR s.published_at>=s.created_at)) AS complete_coverage,
                   COALESCE(c.raw_clicks,0) AS raw_clicks,
                   COALESCE(c.suspicious_clicks,0) AS suspicious_clicks,
                   COALESCE(c.eligible_clicks,0) AS eligible_clicks,
                   COALESCE(c.observed_browsers,0) AS observed_browsers,
                   COALESCE(c.unidentified_clicks,0) AS unidentified_clicks,
                   COALESCE(v.new_registrations,0) AS new_registrations,
                   COALESCE(v.activated_users,0) AS activated_users,
                   COALESCE(v.new_paying_users,0) AS new_paying_users,
                   COALESCE(v.repeat_paying_users,0) AS repeat_paying_users,
                   COALESCE(v.completed_topups,0) AS completed_topups,
                   COALESCE(x.existing_reengaged_users,0) AS existing_reengaged_users {output_finance}
              FROM selected s LEFT JOIN click_counts c ON c.placement_id=s.id
              LEFT JOIN conversion_counts v ON v.placement_id=s.id
              LEFT JOIN existing x ON x.placement_id=s.id
              {cash_join}
             ORDER BY s.created_at DESC, s.id DESC
        """), args)
        return cutoff, [performance_row(row, cutoff, self.usd_rub() if self.usd_rub else None) for row in result.mappings()]


def safe_text_cell(value):
    """Prevent spreadsheet formula execution even with leading whitespace."""
    if value is None:
        return ""
    value = str(value)
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def cohort_csv(rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(FIELDS)
    for row in rows:
        writer.writerow([safe_text_cell(row.get(field)) if field in FIELDS[:4]
                         else row.get(field, "") for field in FIELDS])
    return "\ufeff" + out.getvalue()


def performance_csv(rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(PERFORMANCE_FIELDS)
    for row in rows:
        writer.writerow([safe_text_cell(row.get(field)) if field in PERFORMANCE_FIELDS[:7]
                         else row.get(field, "") for field in PERFORMANCE_FIELDS])
    return "\ufeff" + out.getvalue()
