"""The only routine Telegram traffic to the admins besides top-up notices: the 21:00 MSK daily summary, the provider-budget alerts
(80 % / 100 % of the daily budget, once per level and day) and the price alerts (under-priced models, low-margin sales; once per set and day)."""
import asyncio
import datetime as dt
import hashlib
import logging
import os

import cost_watch
import models_catalog as mc
import provider_prices
from cbr_rate import get_usd_rub

from web_admin import MSK

log = logging.getLogger(__name__)
SUMMARY_HOUR = 21
LEVELS = ((100, "budget100"), (80, "budget80"))


async def daily_budget_usd(db):
    conf = await db.get_settings("daily_provider_budget_usd")
    try:
        return float(conf.get("daily_provider_budget_usd") or os.getenv("DAILY_PROVIDER_BUDGET_USD", "0") or 0)
    except ValueError:
        return 0.0


async def check_budget(platform, notify, now=None):
    """Alert the admins when today's provider spend reaches 80 % or 100 % of the budget. Each level fires once per Moscow day."""
    now = now or dt.datetime.now(MSK)
    budget = await daily_budget_usd(platform.db)
    if budget <= 0:
        return None
    data = await platform.daily_report_data(now)
    spent = data["total_usd"]
    for percent, kind in LEVELS:  # 100 % first: a jump straight past the limit sends one message, not two
        if spent >= budget * percent / 100:
            if await platform.db.claim_daily_alert(now.date(), kind):
                if kind == "budget100":
                    await platform.db.claim_daily_alert(now.date(), "budget80")
                await notify(f"⚠️ Расход провайдеров за сегодня ${spent:.2f} — {percent}% дневного бюджета ${budget:.2f} "
                             f"(OpenRouter ${data['openrouter_usd']:.2f}, fal.ai ${data['fal_usd']:.2f}, Kie.ai ${data.get('kie_usd', 0):.2f}).")
                return percent
            return None
    return None


FLAT_BY_DESIGN = frozenset({"voice_clone"})   # a product price per 1000-character block, not a formula price: its «drift» is intended
PRICE_ROWS = 8
INFO_DAY = dt.date(2000, 1, 1)   # latch day of notices that must be sent once per state, not once per day


async def _send_once(db, day, kind, notify, text):
    """Claim the once-per-day latch, send, and give the latch back when the delivery fails (an undelivered alert must not silence the day)."""
    if not await db.claim_daily_alert(day, kind):
        return False
    try:
        await notify(text)
    except BaseException:
        await db.release_daily_alert(day, kind)
        raise
    return True


def raised_rows(rows):
    """Rows whose customer price was lifted by the live tariff (models_catalog.live_raise_usd): after the lift the price already matches the
    live USD, so there is no drift left to show; the admin still has to hear that the price moved."""
    out = []
    for r in rows:
        spec = mc.ALL.get(r["key"])
        if spec is not None and spec.kind in ("image", "edit") and r.get("provider_id") == "openrouter" and r["db_usd"] > float(spec.fallback_usd) * 1.001:
            out.append(r)
    return out


async def check_price_alerts(platform, notify, now=None):
    """Tell the admins (once per set of models and Moscow day) when (a) the live provider tariff needs at least DRIFT_PCT % more coins than the
    model sells for, i.e. it sells too cheap, or (b) settled sales of the last 24 h were at a loss / below the margin floor. Never raises a price by itself
    beyond what models_catalog.live_raise_usd does; this is the «you would not notice» net for the rest. Returns the list of sent kinds."""
    now = now or dt.datetime.now(MSK)
    sent = []
    snap = provider_prices._memory.get("snap")
    if snap:
        table = await platform.pricing_table(snap)
        rows = [r for r in table if r["key"] not in FLAT_BY_DESIGN and r.get("drift_pct") is not None and r["drift_pct"] >= platform.DRIFT_PCT]
        lifted = raised_rows(table)
        if rows or lifted:
            kind = "price_drift:" + hashlib.sha1(",".join(sorted(r["key"] for r in rows) + ["|"] + sorted(f"{r['key']}={r['db_usd']:.4f}" for r in lifted)).encode()).hexdigest()[:8]
            rows.sort(key=lambda r: -r["drift_pct"])
            lines = [f"• {r['name']}: {r['db_credits']} → {r['live_credits']} 🪙 (+{r['drift_pct']}%, ${r['db_usd']:.4f} → ${r['live_usd']:.4f})" for r in rows[:PRICE_ROWS]]
            text = ("⚠️ Тариф провайдера выше нашей цены — модели продаются дешевле расчёта:\n" + "\n".join(lines)
                    + (f"\n…и ещё {len(rows) - PRICE_ROWS}" if len(rows) > PRICE_ROWS else "") + "\n") if rows else ""
            if lifted:
                text += "ℹ️ Цена поднята автоматически по тарифу провайдера (вниз сама не идёт): " + ", ".join(f"{r['name']} {r['db_credits']} 🪙" for r in lifted[:PRICE_ROWS]) + "\n"
            day = now.date() if rows else INFO_DAY   # an info-only lift is told once per price level, not every day
            if await _send_once(platform.db, day, kind, notify, text + "Админка → Цены и провайдеры."):
                sent.append(kind)
    end = now.astimezone(dt.timezone.utc)
    audit = await platform.db.margin_audit(end - dt.timedelta(hours=24), end, await get_usd_rub(), only_anomalies=True)
    summary = audit["summary"]
    bad = int(summary.get("loss_count") or 0) + int(summary.get("low_margin_count") or 0)
    if bad:
        models = sorted({str(r["model"]) for r in audit["rows"] if {"loss", "low_margin"} & set(r["anomalies"])})
        kind = "low_margin:" + hashlib.sha1(",".join(models).encode()).hexdigest()[:8]
        if await _send_once(platform.db, now.date(), kind, notify, f"⚠️ За 24 ч продаж с убытком: {summary.get('loss_count') or 0}, с маржей ниже {audit['low_margin_threshold_pct']:.0f}%: "
                         f"{summary.get('low_margin_count') or 0}. Модели: {', '.join(models[:PRICE_ROWS]) or '—'}. Админка → Маржа."):
            sent.append(kind)
    return sent


def summary_text(d):
    return (f"📊 Итоги дня {d['day']} (МСК)\n💳 Поступления: {d['topup_stars']} ⭐ (~{d['topup_rub']:.0f} ₽)\n"
            f"🏦 ЮKassa: {d.get('yk_rub', 0):.2f} ₽ ({d.get('yk_count', 0)} платежей)" + (f", возвраты {d['yk_refund_rub']:.2f} ₽" if d.get("yk_refund_rub") else "") + f"\n🪙 Списано монеток: {d['spent_credits']}\n"
            f"🔌 Расход провайдеров: ${d['total_usd']:.2f} (OpenRouter ${d['openrouter_usd']:.2f} + fal.ai ${d['fal_usd']:.2f} + Kie.ai ${d.get('kie_usd', 0):.2f}"
            + (f", из них оценка ${d['estimated_usd']:.2f}" if d["estimated_usd"] else "") + f")\n📈 Расчётная маржа: ${d['margin_usd']:.2f}")


async def send_summary(platform, notify, now=None):
    now = now or dt.datetime.now(MSK)
    if not await platform.db.claim_daily_alert(now.date(), "summary"):
        return False
    await notify(summary_text(await platform.daily_report_data(now)) + await cost_watch.drift_text(platform.db, now))   # + jobs whose real cost passed the quote
    return True


async def run(platform, notify, interval=300):
    while True:
        try:
            now = dt.datetime.now(MSK)
            await check_budget(platform, notify, now)
            if now.minute < 5:   # price checks are heavier than the budget one: about once an hour (the daily latch stops repeats)
                try:
                    await check_price_alerts(platform, notify, now)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.warning("price alert check failed", exc_info=True)
            if now.hour >= SUMMARY_HOUR:
                await send_summary(platform, notify, now)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("daily report cycle failed", exc_info=True)
        await asyncio.sleep(interval)
