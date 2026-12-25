"""Low-balance monitoring of every configured AI provider: hourly check, per-provider 6 h alert cooldown, admin snapshot.

Providers without a public balance endpoint (fal, Requesty, ProxyAPI) are reported as `na`, never as an error.
"""
import asyncio
import json
import logging
import os
import time
from decimal import Decimal, InvalidOperation

import aiohttp

import openrouter_monitor
import provider_registry

log = logging.getLogger(__name__)
CHECK_INTERVAL = 3600
ALERT_COOLDOWN = 6 * 3600
DEFAULT_THRESHOLD = Decimal("10")
KIE_CREDIT_USD = Decimal("0.005")
MIN_REFRESH = 15                 # seconds: a manual refresh never hammers provider APIs
KIE_URL = "https://api.kie.ai/api/v1/chat/credit"
DEEPSEEK_URL = "https://api.deepseek.com/user/balance"
ALERT_KEY = "gs:balance_alert:"
VMODEL_URL = "https://api.vmodel.ai/api/users/v1/balance"   # NOT verified: VMODEL_BALANCE_URL overrides it; when it answers nothing usable the check is skipped (`na`)

_cache = {"at": 0.0, "rows": []}
_memory = {}                     # cooldown fallback when Redis is unavailable: {provider: monotonic time}
_redis = None


def threshold_usd(name):
    """<PROVIDER>_LOW_BALANCE_USD > PROVIDER_LOW_BALANCE_USD > $10; an invalid or negative value falls back."""
    for key in (f"{name.upper()}_LOW_BALANCE_USD", "PROVIDER_LOW_BALANCE_USD"):
        raw = os.getenv(key, "").strip()
        if not raw:
            continue
        try:
            value = Decimal(raw)
        except InvalidOperation:
            continue
        if value.is_finite() and value >= 0:
            return value
    return DEFAULT_THRESHOLD


def _num(value):
    return openrouter_monitor._number(value)


async def _json(session, url, key, proxy):
    async with session.get(url, headers={"Authorization": f"Bearer {key}"}, proxy=proxy, allow_redirects=False) as r:
        if r.status != 200:
            raise ValueError(f"HTTP {r.status}")
        return json.loads(await r.text())


def parse_kie(payload):
    """USD from {"code":200,"data":<credits>}; None when the answer has no figure."""
    if not isinstance(payload, dict) or payload.get("code") not in (200, None):
        return None
    credits = _num(payload.get("data"))
    return credits * KIE_CREDIT_USD if credits is not None else None


def parse_deepseek(payload):
    """USD total from /user/balance; None when there is no USD wallet (e.g. only CNY)."""
    infos = payload.get("balance_infos") if isinstance(payload, dict) else None
    for info in infos if isinstance(infos, list) else []:
        if isinstance(info, dict) and info.get("currency") == "USD":
            return _num(info.get("total_balance"))
    return None


def parse_vmodel(payload):
    """USD from a VModel balance reply ({"result": {"balance": ..}} or flat); None when no known figure is present."""
    body = payload.get("result") if isinstance(payload, dict) and isinstance(payload.get("result"), dict) else payload
    if not isinstance(body, dict):
        return None
    for key in ("balance_usd", "balance", "credits", "remaining", "available"):
        value = _num(body.get(key))
        if value is not None:
            return value
    return None


async def _fetch_one(session, name):
    key = provider_registry.api_key(name)
    proxy = openrouter_monitor._proxy() if provider_registry.use_proxy(name) else None
    if name == "openrouter":
        return await openrouter_monitor.fetch_balance(key)
    if name == "kie":
        return parse_kie(await _json(session, KIE_URL, key, proxy))
    if name == "deepseek":
        return parse_deepseek(await _json(session, DEEPSEEK_URL, key, proxy))
    if name == "vmodel":
        url = os.getenv("VMODEL_BALANCE_URL", "").strip()
        return parse_vmodel(await _json(session, url if url.startswith("https://") else VMODEL_URL, key, proxy))
    return None


NO_API = {"fal", "requesty", "proxyapi"}


async def fetch_all():
    """One row per registered provider; never raises."""
    rows = []
    timeout = aiohttp.ClientTimeout(total=20, connect=10)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        for name in provider_registry.ORDER:
            prov = provider_registry.PROVIDERS[name]
            limit = threshold_usd(name)
            row = {"name": name, "label": prov.label, "threshold_usd": float(limit), "balance_usd": None}
            if not provider_registry.enabled(name):
                row["status"] = "nokey"
            elif name in NO_API:
                row["status"] = "na"
            else:
                try:
                    balance = await _fetch_one(session, name)
                except Exception as error:
                    log.warning("%s balance fetch failed: %s", name, type(error).__name__)
                    balance = None
                if balance is None:
                    row["status"] = "na" if name == "vmodel" else "error"   # VModel's balance endpoint is optional: an unusable answer skips the check
                else:
                    row["balance_usd"] = float(balance)
                    row["status"] = "low" if balance < limit else "ok"
            rows.append(row)
    return rows


async def snapshot(force=False, clock=time.monotonic):
    now = clock()
    if _cache["rows"] and now - _cache["at"] < (MIN_REFRESH if force else CHECK_INTERVAL):
        return list(_cache["rows"])
    _cache["rows"], _cache["at"] = await fetch_all(), now
    return list(_cache["rows"])


def _client():
    global _redis
    url = os.getenv("REDIS_URL", "").strip()
    if _redis is None and url:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)
    return _redis


async def claim_alert(name, clock=time.monotonic):
    """True once per cooldown per provider (Redis SET NX EX, in-memory fallback)."""
    try:
        redis = _client()
        if redis is not None:
            return bool(await redis.set(ALERT_KEY + name, "1", nx=True, ex=ALERT_COOLDOWN))
    except Exception:
        log.warning("redis unavailable for balance alert cooldown")
    now = clock()
    last = _memory.get(name)
    if last is not None and now - last < ALERT_COOLDOWN:
        return False
    _memory[name] = now
    return True


async def reset_alert(name):
    """Topped up above the threshold: the next drop alerts immediately."""
    _memory.pop(name, None)
    try:
        redis = _client()
        if redis is not None:
            await redis.delete(ALERT_KEY + name)
    except Exception:
        log.warning("redis unavailable for balance alert reset")


def alert_text(row):
    return (f"🚨 Низкий баланс {row['label']}: ${row['balance_usd']:.2f} (порог ${row['threshold_usd']:.2f}).\n"
            "Пополни счёт, иначе генерации перестанут работать.")


_notifier = None


def set_notifier(fn):
    """The admin-alert coroutine of main.start_balance_monitor (so a failed job can raise the same alert)."""
    global _notifier
    _notifier = fn


async def report_empty(name):
    """A provider refused a job because OUR account is empty: one admin alert per cooldown (shared with the low-balance alert)."""
    if _notifier is None or not await claim_alert(name + ":empty"):
        return False
    label = provider_registry.PROVIDERS[name].label if name in provider_registry.PROVIDERS else name
    try:
        await _notifier(f"🚨 {label}: провайдер отказал из-за нулевого баланса. Задания возвращаются пользователям. Пополни счёт.")
    except Exception:
        log.warning("empty-balance alert was not delivered")
    return True


async def check_once(notify, *, fetch=None):
    """Alert for every provider below its threshold (cooldown per provider); returns the names alerted."""
    rows = await fetch() if fetch else await snapshot(force=True)
    sent = []
    for row in rows:
        if row["status"] == "low":
            if await claim_alert(row["name"]):
                await notify(alert_text(row))
                sent.append(row["name"])
        elif row["status"] == "ok":
            await reset_alert(row["name"])
    return sent


async def monitor_loop(notify, *, interval=CHECK_INTERVAL):
    while True:
        try:
            await check_once(notify)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("provider balance round failed: %s", type(error).__name__)
        await asyncio.sleep(interval)
