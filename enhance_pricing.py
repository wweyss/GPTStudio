"""Daily price of the web prompt enhancer ("fast" / "creative"), derived from the OpenRouter tariffs.

Once per 24 h (and at start-up when the stored cache is older) the tariffs are fetched, converted to whole credits with
the project's single margin formula (pricing.py) and stored in PostgreSQL, so users see a stable price all day.
Fail-safe: an unavailable OpenRouter or a missing/zero tariff keeps the previous valid cache, else the static fallback.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import models_catalog as mc
import openrouter_pricing
from pricing import MARGINS, calc_credits, tokens_cost_usd

MODES = {"fast": "deepseek_flash", "creative": "sonnet56"}   # mode -> catalog text model key (same as main.WEB_ENHANCE_MODELS)
# «Быстро»: the model is not fixed. Every day the cheapest of these fast OpenRouter models (by the live token tariff x the typical
# enhancement volume) is picked from the fetched price list; the first entry is also the offline fallback (MODES["fast"]).
# «Креативно» always uses the current Claude Sonnet (MODES["creative"]). Both prices come from the single margin formula (pricing.py).
FAST_CANDIDATES = (
    "deepseek/deepseek-v4.1-flash-1214",   # DeepSeek V4.1 Flash
    "deepseek/deepseek-chat",              # DeepSeek V4
    "anthropic/claude-haiku-5.5",          # Claude Haiku
    "google/gemini-2.5-flash-lite",        # Gemini Flash
    "google/gemini-3.1-flash-lite",        # Gemini Flash
    "openai/gpt-4o-mini",                  # GPT-4o mini
)
# Prompt enhancement is NOT a chat answer: it keeps its own floor (5 credits = 0.50 RUB / 15 credits = 1.50 RUB) and never
# inherits the 10 / 35 credit chat category minimums of pricing.CATEGORY_MIN.
ENHANCE_MIN = {"fast": 5, "creative": 15}
STATIC_FALLBACK = dict(ENHANCE_MIN)        # last resort when there is neither cache nor a usable tariff


def enhance_price(usd, cbr, category, mode) -> int:
    """Formula price of one enhancement (category margin, 0.10 RUB/credit) with the mode's own floor, not the chat minimum."""
    return max(ENHANCE_MIN[mode], calc_credits(usd, cbr, MARGINS[category]))
TTL = timedelta(hours=24)
PROMPT_TOKENS = 300      # a short idea plus the system instruction
COMPLETION_TOKENS = 250  # a rewritten prompt of 2-4 sentences


def _valid(rates):
    return rates is not None and rates[0] > 0 and rates[1] > 0


def cheapest_fast(catalog, candidates=FAST_CANDIDATES):
    """(slug, rates) of the cheapest candidate for one enhancement (live prompt + completion tariff); None when no candidate has
    a valid positive tariff in the fetched list. A tie keeps the earlier candidate."""
    best = None
    for slug in candidates:
        rates = openrouter_pricing.token_rates(catalog, slug)
        if not _valid(rates):
            continue
        cost = tokens_cost_usd(rates, PROMPT_TOKENS, COMPLETION_TOKENS)
        if best is None or cost < best[0]:
            best = (cost, slug, rates)
    return None if best is None else (best[1], best[2])


def pick(catalog, mode):
    """(slug, rates) used by a mode, or None when its live tariff is missing or zero."""
    spec = mc.TEXT_BY_KEY[MODES[mode]]
    if mode == "fast":
        return cheapest_fast(catalog)
    slug = openrouter_pricing.pick_model(catalog, spec.model, spec.reserves)
    rates = openrouter_pricing.token_rates(catalog, slug)
    return (slug, rates) if _valid(rates) else None


def compute(catalog, cbr):
    """[(mode, model, prompt_usd, completion_usd, credits)] for the modes with a valid positive live tariff."""
    rows = []
    for mode, key in MODES.items():
        chosen = pick(catalog, mode)
        if chosen is None:
            continue
        slug, rates = chosen
        usd = tokens_cost_usd(rates, PROMPT_TOKENS, COMPLETION_TOKENS)
        rows.append((mode, slug, rates[0], rates[1], enhance_price(usd, cbr, mc.TEXT_BY_KEY[key].category, mode)))
    return rows


def fallback_credits(cbr):
    """Credits from the catalog's static fallback rates (USD per 1M tokens)."""
    out = {}
    for mode, key in MODES.items():
        spec = mc.TEXT_BY_KEY[key]
        try:
            rates = tuple(Decimal(str(x)) / 1_000_000 for x in spec.fallback_rates)
            out[mode] = enhance_price(tokens_cost_usd(rates, PROMPT_TOKENS, COMPLETION_TOKENS), cbr, spec.category, mode)
        except Exception:
            out[mode] = STATIC_FALLBACK[mode]
    return out


class EnhancePricing:
    def __init__(self, db, fetch=None, get_cbr=None, now=None):
        self.db = db
        self._fetch = fetch or openrouter_pricing._fetch
        self._get_cbr = get_cbr
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.cache = {}
        self.fallback = dict(STATIC_FALLBACK)

    def credits(self, mode):
        row = self.cache.get(mode)
        return row["credits"] if row else self.fallback.get(mode, STATIC_FALLBACK[mode])

    def prices(self):
        return {mode: self.credits(mode) for mode in MODES}

    def model(self, mode):
        """OpenRouter slug that serves a mode: the one the daily price was computed for (cache), else the catalog default."""
        row = self.cache.get(mode)
        return row["model"] if row and row.get("model") else mc.TEXT_BY_KEY[MODES[mode]].model

    def stale(self):
        return any(m not in self.cache or self._now() - self.cache[m]["synced_at"] >= TTL for m in MODES)

    async def _cbr(self):
        if self._get_cbr is None:
            from cbr_rate import get_usd_rub
            self._get_cbr = get_usd_rub
        return await self._get_cbr()

    async def sync(self):
        """Fetch + store new prices. Never raises; returns True when a fresh valid cache was saved."""
        log = logging.getLogger(__name__)
        try:
            catalog = await self._fetch()
            rows = compute(catalog, await self._cbr())
            if len(rows) != len(MODES):
                raise ValueError("missing or zero OpenRouter tariff")
            await self.db.save_price_cache(rows)
            self.cache = await self.db.load_price_cache()
            return True
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("OpenRouter price sync failed (%s); keeping the previous prices", type(error).__name__)
            return False

    async def start(self):
        """Load the stored cache and the fallback; sync right away only if the cache is missing or older than 24 h."""
        log = logging.getLogger(__name__)
        try:
            self.cache = await self.db.load_price_cache()
        except Exception:
            log.warning("price cache unavailable", exc_info=True)
        try:
            self.fallback = fallback_credits(await self._cbr())
        except Exception:
            log.warning("fallback enhance prices unavailable; using static values")
        if self.stale():
            await self.sync()

    async def run(self, interval=3600):
        """Hourly check; a real fetch happens only when the cache is older than 24 h, so prices change at most daily."""
        while True:
            await asyncio.sleep(interval)
            if self.stale():
                await self.sync()
