"""The only routine Telegram traffic to the admins besides top-up notices: the 21:00 MSK daily summary and the provider-budget alerts
(80 % / 100 % of the daily budget, once per level and day)."""
import asyncio
import datetime as dt
import logging
import os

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


def summary_text(d):
    return (f"📊 Итоги дня {d['day']} (МСК)\n💳 Поступления: {d['topup_stars']} ⭐ (~{d['topup_rub']:.0f} ₽)\n"
            f"🏦 ЮKassa: {d.get('yk_rub', 0):.2f} ₽ ({d.get('yk_count', 0)} платежей)" + (f", возвраты {d['yk_refund_rub']:.2f} ₽" if d.get("yk_refund_rub") else "") + f"\n🪙 Списано монеток: {d['spent_credits']}\n"
            f"🔌 Расход провайдеров: ${d['total_usd']:.2f} (OpenRouter ${d['openrouter_usd']:.2f} + fal.ai ${d['fal_usd']:.2f} + Kie.ai ${d.get('kie_usd', 0):.2f}"
            + (f", из них оценка ${d['estimated_usd']:.2f}" if d["estimated_usd"] else "") + f")\n📈 Расчётная маржа: ${d['margin_usd']:.2f}")


async def send_summary(platform, notify, now=None):
    now = now or dt.datetime.now(MSK)
    if not await platform.db.claim_daily_alert(now.date(), "summary"):
        return False
    await notify(summary_text(await platform.daily_report_data(now)))
    return True


async def run(platform, notify, interval=300):
    while True:
        try:
            now = dt.datetime.now(MSK)
            await check_budget(platform, notify, now)
            if now.hour >= SUMMARY_HOUR:
                await send_summary(platform, notify, now)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("daily report cycle failed", exc_info=True)
        await asyncio.sleep(interval)
