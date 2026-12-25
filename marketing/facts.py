"""Read-only operation facts. Ledger captures and free jobs are disjoint.

Paid wallet coins are not evidence of their historical purchase price. Nominal
valuation is explicitly an estimate; actual commissions/payouts remain unknown.
"""
from decimal import Decimal
import pricing
from margin_watchdog import TOPUP_NET_FACTOR

# One successful paid operation per captured ledger row, free jobs per job ID.
# Standalone captures include the prompt enhancer in costs, but not activation.
# The same authoritative charge_id is never counted again through payment_intents.
CONFIRMED_FACTS = """
operation_facts AS (
    SELECT l.user_id, COALESCE(l.settled_at,l.created_at) AS occurred_at,
           CASE WHEN l.reason='Улучшение промпта' THEN 'enhancement'
                ELSE 'generation_completed' END AS event_type,
           l.settled_paid_credits AS paid_credits, l.api_usd, l.api_usd_estimated AS estimated,
           -l.amount AS charged_credits, NULL::bigint AS stars
      FROM ledger l
     WHERE l.settle_state='captured' AND l.amount<0
    UNION ALL
    SELECT j.user_id, j.updated_at, 'generation_completed',
           0::bigint, j.api_usd, j.api_usd_estimated, 0::bigint, NULL::bigint
      FROM generation_jobs j
     WHERE j.status='succeeded' AND NOT j.refunded AND j.reservation_ledger_id IS NULL
       AND j.charged_credits=0
    UNION ALL
    SELECT l.user_id, l.created_at, 'topup_completed',
           NULL::bigint, NULL::numeric, FALSE, NULL::bigint, l.stars::bigint
      FROM ledger l WHERE l.amount>0 AND l.charge_id IS NOT NULL
)
"""
# For isolated report fixtures and explicitly ingested historical event data.
STORED_FACTS = """
operation_facts AS (
    SELECT user_id, occurred_at, event_type, NULL::bigint AS paid_credits,
           NULL::numeric AS api_usd, FALSE AS estimated, NULL::bigint AS charged_credits,
           NULL::bigint AS stars FROM marketing_events
)
"""
FINANCE_USER = """
    COALESCE(sum(e.paid_credits) FILTER (WHERE e.event_type IN ('generation_completed','enhancement')),0) AS paid_credits,
    count(*) FILTER (WHERE e.event_type IN ('generation_completed','enhancement') AND e.paid_credits IS NULL) AS unknown_paid,
    COALESCE(sum(e.api_usd) FILTER (WHERE NOT e.estimated),0) AS api_actual_usd,
    COALESCE(sum(e.api_usd) FILTER (WHERE e.estimated),0) AS api_estimated_usd,
    count(*) FILTER (WHERE e.event_type IN ('generation_completed','enhancement') AND (e.api_usd IS NULL OR e.api_usd<=0)) AS unknown_cost,
    COALESCE(sum(e.api_usd) FILTER (WHERE e.paid_credits=0),0) AS bonus_free_api_usd,
    COALESCE(sum(e.stars),0) AS received_stars
"""
FINANCE_KEYS = ("paid_credits", "unknown_paid", "api_actual_usd", "api_estimated_usd",
                "unknown_cost", "bonus_free_api_usd", "received_stars",
                "received_rub_kopecks", "refunded_rub_kopecks", "refunded_stars")
NOMINAL_KEYS = ("cash_roas_pct", "nominal_paid_rub", "api_cost_rub", "nominal_margin_rub",
                "nominal_result_rub", "nominal_roas_pct", "nominal_romi_pct",
                "valuation_usd_rub")
def nominal(row, usd_rub):
    """Return a clearly marked face-value scenario, not actual revenue/profit."""
    if not row.get("complete_coverage") or usd_rub is None:
        return {}
    rate = Decimal(str(usd_rub))
    if not rate.is_finite() or rate <= 0:
        return {}
    paid = None if row["unknown_paid"] else Decimal(row["paid_credits"]) * pricing.NET_RUB_PER_CREDIT
    cost = None if row["unknown_cost"] else (Decimal(row["api_actual_usd"]) + Decimal(row["api_estimated_usd"])) * rate
    margin = None if paid is None or cost is None else paid * TOPUP_NET_FACTOR - cost
    spend = None if row["spend_kopecks"] is None else Decimal(row["spend_kopecks"]) / 100
    result = None if margin is None or spend is None else margin - spend
    def pct(a, b):
        return None if a is None or not b else a / b * 100
    return dict(nominal_paid_rub=paid, api_cost_rub=cost, nominal_margin_rub=margin,
                nominal_result_rub=result, nominal_roas_pct=pct(paid, spend),
                nominal_romi_pct=pct(result, spend), valuation_usd_rub=rate)
