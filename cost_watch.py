"""Watch of the REAL provider cost of a finished job against what the customer paid (the reserve) and against the quote it was sold on.

* loss: the provider's reported cost is above the USD value of the reserved coins -> one Telegram alert to the admins per job (a latch, a
  restart or a resumed job never repeats it). The job is never touched: the customer is charged at most the reserve anyway.
* drift: the reported cost is more than DRIFT_FACTOR x the USD the quote assumed -> counted per model for the daily summary, so a provider
  price rise is visible before it turns into a loss.
* unknown outcome: a job whose provider outcome is unknown while coins are held -> one short alert.

Only a cost the provider itself reported counts (`estimated` False): our own estimate would only compare the quote with itself.
Nothing here raises: a failed alert or a failed write is logged and the job goes on.
"""
import asyncio
import datetime as dt
import hashlib
import json
import logging
from decimal import Decimal, InvalidOperation

import pricing

log = logging.getLogger(__name__)
DRIFT_FACTOR = Decimal("1.25")
LATCH_DAY = dt.date(2000, 1, 1)   # the alert latch of a job is permanent: the day is not part of the key
SETTING = "cost_drift"
MSK = dt.timezone(dt.timedelta(hours=3))
ROWS_IN_SUMMARY = 6
_lock = asyncio.Lock()


def _usd(value):
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return out if out.is_finite() and out > 0 else None


def held_usd(held_coins, usd_rub):
    """USD value of the reserved coins at the current CBR rate (the same formula as the fallback ceiling in WebJobs._execute)."""
    rate = _usd(usd_rub)
    return Decimal(int(held_coins or 0)) * pricing.NET_RUB_PER_CREDIT / rate if rate else None


def kind(prefix, job_id):
    """Latch key (daily_alerts.kind is VARCHAR(32))."""
    return f"{prefix}:" + hashlib.sha1(str(job_id).encode()).hexdigest()[:20]


async def send_once(db, alert, key, text):
    """True when the message was delivered now. The latch is given back when the delivery fails (the next attempt may try again)."""
    if alert is None:
        return False
    try:
        if not await db.claim_daily_alert(LATCH_DAY, key):
            return False
    except Exception:
        log.warning("cost alert latch unavailable", exc_info=True)
        return False
    try:
        await alert(text)
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("cost alert was not delivered", exc_info=True)
        try:
            await db.release_daily_alert(LATCH_DAY, key)
        except Exception:
            pass
        return False


def loss_text(job_id, slot, provider, usd, ceiling, held):
    return (f"🔴 Провайдер списал больше резерва: {slot} ({provider or '—'}) ${float(usd):.4f} при резерве {int(held)} 🪙 ≈ ${float(ceiling):.4f}. "
            f"Клиент заплатил не больше резерва, разницу покрываем мы. Задание {str(job_id)[:8]}. Проверьте тариф в «Цены и провайдеры».")


def unknown_text(job_id, slot, held, why):
    return (f"🟠 Исход задания неизвестен, резерв {int(held)} 🪙 удержан: {slot}, {why}. Провайдер мог списать деньги. "
            f"Задание {str(job_id)[:8]} ждёт ручной проверки.")


async def record_drift(db, slot, ratio, extra_usd, now=None):
    """Add one over-quote job to today's per-model counters (app_settings `cost_drift`, reset when the Moscow day changes)."""
    day = (now or dt.datetime.now(MSK)).date().isoformat()
    async with _lock:
        try:
            raw = (await db.get_settings(SETTING)).get(SETTING)
            data = json.loads(raw) if raw else {}
            if not isinstance(data, dict) or data.get("day") != day:
                data = {"day": day, "rows": {}}
            row = data["rows"].setdefault(slot, {"n": 0, "max": 0.0, "extra": 0.0})
            row["n"] += 1
            row["max"] = max(row["max"], round(float(ratio), 3))
            row["extra"] = round(row["extra"] + float(extra_usd), 6)
            await db.set_setting(SETTING, json.dumps(data, separators=(",", ":")))
        except Exception:
            log.warning("cost drift was not recorded", exc_info=True)


async def drift_text(db, now=None):
    """The summary lines of today's over-quote jobs, or '' when there were none."""
    day = (now or dt.datetime.now(MSK)).date().isoformat()
    try:
        raw = (await db.get_settings(SETTING)).get(SETTING)
        data = json.loads(raw) if raw else {}
    except Exception:
        return ""
    if not isinstance(data, dict) or data.get("day") != day or not data.get("rows"):
        return ""
    rows = sorted(data["rows"].items(), key=lambda item: -item[1]["extra"])
    lines = [f"• {slot}: {row['n']} шт., до ×{row['max']:.2f}, переплата ${row['extra']:.3f}" for slot, row in rows[:ROWS_IN_SUMMARY]]
    return "\n📉 Себестоимость выше котировки (>×%s):\n%s" % (DRIFT_FACTOR, "\n".join(lines))


async def watch(db, alert, *, job_id, slot, provider, usd, held, usd_rub, expected=None, now=None):
    """Compare the reported cost `usd` of a finished job with the reserve (`held` coins) and the quote (`expected` USD). -> {'loss', 'drift'} flags."""
    flags = set()
    cost = _usd(usd)
    if cost is None:
        return flags
    ceiling = held_usd(held, usd_rub)
    if ceiling and cost > ceiling:
        flags.add("loss")
        await send_once(db, alert, kind("cost", job_id), loss_text(job_id, slot, provider, cost, ceiling, held))
    base = _usd(expected)
    if base and cost > base * DRIFT_FACTOR:
        flags.add("drift")
        await record_drift(db, slot, cost / base, cost - base, now)
    return flags
