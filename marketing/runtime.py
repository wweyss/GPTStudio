"""Server-only integration helpers; no changes to auth token verification."""
import logging
import os
from datetime import datetime, timezone

from .attribution import AttributionStore
from .domain import parse_click_payload, uuid_value
from .store import MarketingStore

log = logging.getLogger(__name__)
VISITOR_COOKIE = "gs_mkt_v"


def enabled(env=None):
    return (env if env is not None else os.environ).get("MARKETING_ENABLED", "1").lower() in ("1", "true", "yes")


def visitor_id(request):
    try:
        return uuid_value(request.cookies.get(VISITOR_COOKIE))
    except ValueError:
        return None


async def claim_web(conn, uid, browser, *, new=False):
    """Call only for the already verified account. Do not lose auth on an
    optional analytics error; a savepoint isolates the business transaction."""
    if browser is None:
        return
    try:
        async with conn.begin_nested():
            store = AttributionStore()
            if new:
                await store.claim_registration_browser_history(conn, user_id=uid, browser_id=browser)
            else:
                await store.claim_existing_browser_history(conn, user_id=uid, browser_id=browser)
    except Exception:
        log.warning("Marketing Web attribution unavailable", exc_info=True)


async def claim_telegram(conn, uid, payload, platform):
    click = parse_click_payload(payload)
    if click is None:
        return
    try:
        async with conn.begin_nested():
            await AttributionStore().claim_click(conn, user_id=uid, click_id=click, platform=platform)
    except Exception:
        log.warning("Marketing Telegram attribution unavailable", exc_info=True)


async def anonymize(engine):
    # Run even when disabled, to age out IDs collected during earlier operation.
    async with engine.begin() as conn:
        await MarketingStore().anonymize_expired_visitors(conn)


async def prepare_coverage(db, config):
    """Persist the beginning of continuous collection; do not backdate data."""
    from .domain import aware_datetime, site_origin
    import re
    try:
        active = config.enabled and enabled()
        if active:
            site_origin(config.base_url)
            active = bool(re.fullmatch(r"[A-Za-z0-9_]{5,32}", config.bot_username)
                          and config.bot_username.lower().endswith("bot"))
        config.marketing_enabled = active
        previous = await db.get_settings("marketing_coverage_from")
        stored = previous.get("marketing_coverage_from")
        if not active:
            # Keep the stored start: wiping it made the next enabled boot restart at "now" and hide all earlier data.
            return
        coverage = aware_datetime(stored) if stored else datetime.now(timezone.utc)
        if config.marketing_coverage_from:
            coverage = max(coverage, aware_datetime(config.marketing_coverage_from))
        await db.set_setting("marketing_coverage_from", coverage.isoformat())
        config.marketing_coverage_from = coverage.isoformat()
    except Exception:
        config.marketing_enabled = False
        log.warning("Marketing coverage not initialized; public service continues", exc_info=True)
