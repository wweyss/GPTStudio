"""Read-only, nominal unit economics of settled AI operations.

The charge is the final captured credit amount, not the initial reserve.
Coin value and a modeled top-up fee are not recognized cash revenue: paid/
bonus split and historical provider/payment fees are not available per capture.
"""
from decimal import Decimal

import pricing

# docs/TOKENOMICS_V2.md V2.2: revenue after ~12.5% top-up fees.
# pricing.GATEWAY_FEE is a different cost reserve in the quote formula.
TOPUP_NET_FACTOR = Decimal("0.875")
LOW_MARGIN_PCT = Decimal("50")
ROW_LIMIT = 50
ZERO = Decimal(0)
HUNDRED = Decimal(100)


def _cost(value, credits):
    if value is None:
        return None
    cost = Decimal(str(value))
    if not cost.is_finite() or cost < 0 or (credits > 0 and cost == 0):
        return None
    return cost


def _percentage(profit, revenue):
    return None if profit is None or revenue == 0 else profit / revenue * HUNDRED


def _public(data):
    # Decimal calculations stay exact until JSON serialization. Never round
    # before checking a loss/threshold, even for a fractional kopeck.
    return {key: float(value) if isinstance(value, Decimal) else value
            for key, value in data.items()}


def evaluate(row, usd_rub):
    credits = int(row["credits_charged"])
    if credits < 0:
        raise ValueError("Expected a nonnegative settled charge")
    revenue = Decimal(credits) * pricing.NET_RUB_PER_CREDIT
    net_revenue = revenue * TOPUP_NET_FACTOR
    # a browser-side job (local/*) really costs nothing: a known zero, not a missing cost
    local = str(row.get("model") or "").startswith("local/") and row.get("api_usd") is not None
    usd = _cost(row.get("api_usd"), 0 if local else credits)
    api_rub = usd * usd_rub if usd is not None else None
    gross_profit = revenue - api_rub if api_rub is not None else None
    net_profit = net_revenue - api_rub if api_rub is not None else None
    gross_pct = _percentage(gross_profit, revenue)
    net_pct = _percentage(net_profit, net_revenue)
    anomalies = []
    # free trials/bonus generations (credits == 0) are acquisition cost, not a pricing loss
    if credits > 0 and api_rub is not None and revenue < api_rub:
        anomalies.append("loss")
    if gross_pct is not None and gross_pct < LOW_MARGIN_PCT:
        anomalies.append("low_margin")
    if api_rub is None and credits > 0:
        anomalies.append("missing_cost")
    if row.get("settlement_mismatch"):
        anomalies.append("settlement_mismatch")
    return {
        "credits_charged": credits, "revenue_rub": revenue, "net_revenue_rub": net_revenue,
        "api_usd": usd, "api_cost_rub": api_rub,
        "api_usd_estimated": bool(row.get("api_usd_estimated")) if usd is not None else None,
        "gross_margin_pct": gross_pct, "net_margin_pct": net_pct,
        "gross_profit_rub": gross_profit, "net_profit_rub": net_profit,
        "anomalies": anomalies,
    }


class MarginAudit:
    """One bounded-memory pass over a single DB snapshot, newest rows first."""

    def __init__(self, usd_rub, *, only_anomalies=False):
        self.rate = Decimal(str(usd_rub))
        if not self.rate.is_finite() or self.rate <= 0:
            raise ValueError("Invalid USD/RUB rate")
        self.only_anomalies = only_anomalies
        self.rows = []
        self.requests = self.credits = self.anomalous = 0
        self.actual_count = self.estimated_count = self.unknown_count = 0
        self.actual_usd = self.estimated_usd = ZERO
        self.revenue = self.net_revenue = ZERO
        self.counts = dict.fromkeys(("loss", "low_margin", "missing_cost", "settlement_mismatch"), 0)

    def add(self, row):
        result = evaluate(row, self.rate)
        self.requests += 1
        self.credits += result["credits_charged"]
        self.revenue += result["revenue_rub"]
        self.net_revenue += result["net_revenue_rub"]
        if result["api_usd"] is None:
            self.unknown_count += 1
        elif result["api_usd_estimated"]:
            self.estimated_count += 1
            self.estimated_usd += result["api_usd"]
        else:
            self.actual_count += 1
            self.actual_usd += result["api_usd"]
        flags = result["anomalies"]
        self.anomalous += bool(flags)
        for flag in flags:
            self.counts[flag] += 1
        if len(self.rows) < ROW_LIMIT and (not self.only_anomalies or flags):
            self.rows.append({
                "job_id": str(row["job_id"]) if row.get("job_id") is not None else None,
                "ledger_id": str(row["ledger_id"]) if row.get("ledger_id") is not None else None,
                "user_id": str(row["user_id"]),
                "model": row.get("model"),
                "provider_used": row.get("provider_used"),
                "source": row["source"],
                "created_at": row["created_at"].isoformat(),
                "observed_at": row["observed_at"].isoformat(),
                **_public(result),
            })

    def payload(self):
        known_usd = self.actual_usd + self.estimated_usd
        known_cost = known_usd * self.rate
        total_cost = known_cost if not self.unknown_count else None
        gross_profit = self.revenue - total_cost if total_cost is not None else None
        net_profit = self.net_revenue - total_cost if total_cost is not None else None
        gross_pct = _percentage(gross_profit, self.revenue)
        summary = _public({
            "total_requests": self.requests,
            "credits_charged": self.credits,
            "revenue_rub": self.revenue,
            "net_revenue_rub": self.net_revenue,
            "api_cost_rub": total_cost,
            "known_api_cost_rub": known_cost,
            "actual_api_cost_rub": self.actual_usd * self.rate,
            "estimated_api_cost_rub": self.estimated_usd * self.rate,
            "actual_cost_count": self.actual_count,
            "estimated_cost_count": self.estimated_count,
            "unknown_cost_count": self.unknown_count,
            "gross_margin_pct": gross_pct,
            "actual_margin_pct": gross_pct if not self.estimated_count else None,
            "net_margin_pct": _percentage(net_profit, self.net_revenue),
            "gross_profit_rub": gross_profit,
            "net_profit_rub": net_profit,
            "anomaly_count": self.anomalous,
            **{flag + "_count": count for flag, count in self.counts.items()},
        })
        return {"summary": summary, "rows": self.rows,
                "credit_rub": float(pricing.NET_RUB_PER_CREDIT),
                "usd_rub": float(self.rate), "topup_net_factor": float(TOPUP_NET_FACTOR),
                "low_margin_threshold_pct": float(LOW_MARGIN_PCT)}
