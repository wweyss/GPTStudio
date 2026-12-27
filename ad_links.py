"""Tracked links and a weekly digest for the ad agents, on top of the existing marketing/ attribution (no new tables).
One shared campaign; every published reel / post / ad-kit link is its own placement, so /r/{placement}/{platform} clicks,
registrations and payments are attributed to the exact creative. Everything degrades to "no tracked link" instead of failing."""
import asyncio
import logging
from datetime import datetime, timezone

from marketing.domain import advertising_links

log = logging.getLogger(__name__)
CAMPAIGN = "Агент рекламы (авто)"


class Links:
    def __init__(self, db, marketing):
        """`marketing` is a callable returning the live marketing.web.MarketingRoutes (None while the web platform is not up or marketing is off)."""
        self.db, self.marketing, self.lock = db, marketing, asyncio.Lock()

    def available(self):
        return self.marketing() is not None

    async def _campaign(self, m, conn, actor):
        found = next((c for c in await m.store.campaigns(conn) if c["name"] == CAMPAIGN), None)
        return found or await m.store.create_campaign(conn, actor, CAMPAIGN)

    async def make(self, admin_telegram_id, *, platform_name, source, medium, content, creative, target="web"):
        """A tracked URL of a fresh placement (published now), or None when marketing is unavailable."""
        m = self.marketing()
        if m is None:
            return None
        try:
            actor = await self.db.telegram_account(admin_telegram_id) or admin_telegram_id
            async with self.lock, m.engine.begin() as conn:
                campaign = await self._campaign(m, conn, actor)
                row = await m.store.create_placement(conn, actor, {
                    "campaign_id": str(campaign["id"]), "platform_name": platform_name, "utm_source": source, "utm_medium": medium,
                    "utm_content": content, "creative_name": creative[:200], "published_at": datetime.now(timezone.utc).isoformat()})
            return advertising_links(m.base_url, row["id"])[target]
        except Exception:
            log.warning("tracked link was not created", exc_info=True)
            return None

    async def digest(self, top=5):
        """Plain text: the best placements of the agent campaign (lifetime), or None when there is nothing to report."""
        m = self.marketing()
        if m is None or m.coverage_from is None:
            return None
        try:
            async with m.engine.connect() as conn:
                campaign = next((c for c in await m.store.campaigns(conn) if c["name"] == CAMPAIGN), None)
                if campaign is None:
                    return None
                _, rows = await m.report.placement_snapshot(conn, coverage_from=m.coverage_from, campaign_id=str(campaign["id"]))
        except Exception:
            log.warning("ad digest failed", exc_info=True)
            return None
        return format_digest(rows, top)


def format_digest(rows, top=5):
    if not rows:
        return None
    def number(value):
        return "н/д" if value is None else str(value)
    ranked = sorted(rows, key=lambda r: (r.get("new_paying_users") or 0, r.get("new_registrations") or 0, r.get("eligible_clicks") or 0), reverse=True)
    lines = ["📊 Реклама за всё время (агенты): лучшие креативы", ""]
    for row in ranked[:top]:
        lines.append(f"• {row.get('creative_name') or row.get('platform_name')} ({row.get('utm_source')}): клики {number(row.get('eligible_clicks'))}, "
                     f"регистрации {number(row.get('new_registrations'))}, оплатившие {number(row.get('new_paying_users'))}")
    if any(not row.get("complete_coverage") for row in ranked[:top]):
        lines += ["", "н/д — данных за этот период собрано не полностью."]
    lines += ["", f"Всего размещений: {len(rows)}. Полный отчёт: админка → Маркетинг."]
    return "\n".join(lines)
