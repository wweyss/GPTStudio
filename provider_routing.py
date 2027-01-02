"""Provider routing with automatic fallback (OpenRouter / fal.ai / Kie.ai). Pure, no billing.

* Order: the operator-verified USD cost per catalog key and provider (PROVIDER_COSTS_JSON, e.g. {"nano_banana": {"kie": 0.04,
  "openrouter": 0.06}}) sorts the available providers cheapest first; without a verified figure the default provider (today's
  behaviour) goes first and the others are only a fallback. Prices are never guessed.
* A provider that failed with a transient error (429 / 5xx / no connection) is skipped for COOLDOWN seconds.
* Fallback happens inside ONE backend call: the caller has already reserved coins once and captures / refunds once, so a fallback
  can never charge twice. UnknownOutcome (the paid job may still be running at the first provider) is never re-sent to another one.
"""
import json
import logging
import os
import time
from decimal import Decimal, InvalidOperation

from ai_provider import AIError, TransientError, UnknownOutcome, note_provider

COOLDOWN = 120.0
log = logging.getLogger(__name__)
_down: dict = {}


def costs() -> dict:
    try:
        raw = json.loads(os.getenv("PROVIDER_COSTS_JSON") or "{}")
    except ValueError:
        return {}
    out = {}
    for key, row in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(row, dict):
            parsed = {}
            for provider, value in row.items():
                try:
                    usd = Decimal(str(value))
                except InvalidOperation:
                    continue
                if usd > 0:
                    parsed[str(provider)] = usd
            out[str(key)] = parsed
    return out


def mark_down(provider, now=None):
    _down[provider] = (time.monotonic() if now is None else now) + COOLDOWN


def is_down(provider, now=None) -> bool:
    return _down.get(provider, 0) > (time.monotonic() if now is None else now)


def cost_ok(key, provider, max_usd) -> bool:
    """A link is allowed unless its operator-verified cost is known and above the reserved ceiling (an unknown cost is never guessed)."""
    cost = (costs().get(key) or {}).get(provider)
    return max_usd is None or cost is None or cost <= Decimal(str(max_usd))


def order(key, available, default_first, now=None, pinned=None, chain=None) -> list:
    """Providers to try, in order. `available` = configured providers for this model; healthy ones first, cooling-down ones last.
    `pinned` = the provider the admin chose: it goes first whatever the cost table says (the others stay as a fallback)."""
    table = costs().get(key) or {}
    pool = [p for p in available]
    pool.sort(key=lambda p: (p != pinned, table.get(p, Decimal("1E9")), p != default_first))
    healthy = [p for p in pool if not is_down(p, now)]
    ranked = healthy + [p for p in pool if p not in healthy]
    if chain:   # the admin's explicit chain (provider_chains): its order wins, links that are cooling down move behind the healthy ones
        wanted = [p for p in chain if p in pool]
        ranked = [p for p in wanted if p in healthy] + [p for p in ranked if p not in wanted and p in healthy] + [p for p in wanted + ranked if p not in healthy and p in pool]
        ranked = list(dict.fromkeys(ranked))
    return [pinned] + [p for p in ranked if p != pinned] if pinned in pool else ranked


async def run_chain(key, attempts: dict, default_first, pinned=None, chain=None, max_usd=None):
    """attempts: {provider: async callable}. -> (result, provider). Falls back on TransientError / AIError; never after UnknownOutcome.
    Any link (the primary one included) whose operator-verified cost is above `max_usd` (the reserved ceiling) is skipped: nothing is sent, the job
    fails and is refunded in full instead of selling below cost. An unknown cost never blocks."""
    last = None
    for index, provider in enumerate(order(key, list(attempts), default_first, pinned=pinned, chain=chain)):
        if not cost_ok(key, provider, max_usd):   # the primary link too: a verified cost above the reserve would sell below cost
            log.warning("link %s skipped for %s: its verified cost is above the reserved ceiling", provider, key)
            continue
        try:
            result = await attempts[provider]()
            note_provider(provider, fallback=index > 0)
            return result, provider
        except UnknownOutcome:
            raise
        except TransientError as exc:
            mark_down(provider)
            last = exc
            log.warning("provider %s is overloaded for %s, falling back", provider, key)
        except AIError as exc:
            last = exc
            log.warning("provider %s failed for %s, falling back", provider, key)
    raise last or AIError("Сервис временно недоступен. Попробуйте позже.")
