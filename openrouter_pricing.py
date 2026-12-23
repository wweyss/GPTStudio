"""OpenRouter model catalog + USD price sync, cached in Redis for 6 hours.

Fetches GET /api/v1/models (through HTTPS_PROXY, trust_env=False), keeps the USD tariffs
(pricing.prompt / completion / image / request) and checks that a model slug really exists.
"""
import json
import logging
import os
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import aiohttp

MODELS_URL = "https://openrouter.ai/api/v1/models"
CACHE_KEY = "openrouter:models:v3"  # v3: + cache-write/reasoning/search tariffs and context length
CACHE_TTL = 6 * 3600
PRICE_FIELDS = ("prompt", "completion", "image", "request", "web_search", "input_cache_write", "internal_reasoning")
MEDIA_CACHE_KEY = "openrouter:media:v2"  # v2: + per-SKU prices, durations and resolutions
MEDIA_URLS = {"image": "https://openrouter.ai/api/v1/images/models", "video": "https://openrouter.ai/api/v1/videos/models"}

_redis = None
_memory = {"data": None, "at": 0.0}


def _proxy():
    value = (os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "").strip()
    if value and urlsplit(value).scheme in ("http", "https"):
        return value
    return None


def _client():
    global _redis
    url = os.getenv("REDIS_URL", "").strip()
    if _redis is None and url:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)
    return _redis


def _usd(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number >= 0 else None


def parse_models(payload) -> dict:
    """{model_id: {prompt, completion, image, request}} with USD strings; bad rows are skipped."""
    out = {}
    rows = payload.get("data") if isinstance(payload, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        pricing = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        out[row["id"]] = {f: str(v) for f in PRICE_FIELDS if (v := _usd(pricing.get(f))) is not None}
        window = row.get("context_length")
        if isinstance(window, int) and not isinstance(window, bool) and window > 0:
            out[row["id"]]["context"] = str(window)
    return out


async def _fetch() -> dict:
    timeout = aiohttp.ClientTimeout(total=20, connect=10)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.get(MODELS_URL, proxy=_proxy(), allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError(f"OpenRouter models HTTP {response.status}")
            data = parse_models(json.loads(await response.text()))
    if not data:
        raise ValueError("OpenRouter returned an empty catalog")
    return data


async def get_catalog() -> dict | None:
    """Redis cache -> live API -> stale memory copy -> None (callers use catalog fallbacks). Never raises."""
    log = logging.getLogger(__name__)
    redis = None
    try:
        redis = _client()
        if redis is not None:
            cached = await redis.get(CACHE_KEY)
            if cached:
                data = json.loads(cached)
                if isinstance(data, dict) and data:
                    _memory["data"] = data
                    return data
    except Exception:
        log.warning("redis unavailable for OpenRouter catalog cache")
    if redis is None and _memory["data"] and time.monotonic() - _memory["at"] < CACHE_TTL:
        return _memory["data"]  # no Redis configured: keep a 6h in-process cache
    try:
        data = await _fetch()
    except Exception as error:
        log.warning("OpenRouter catalog fetch failed: %s", type(error).__name__)
        return _memory["data"]
    _memory["data"] = data
    _memory["at"] = time.monotonic()
    try:
        if redis is not None:
            await redis.set(CACHE_KEY, json.dumps(data), ex=CACHE_TTL)
    except Exception:
        log.warning("redis unavailable for OpenRouter catalog cache")
    return data


def pick_model(catalog, primary, reserves=()):
    """Return the first slug that exists in the catalog; with no catalog trust `primary`."""
    if catalog is None:
        return primary
    for slug in (primary, *reserves):
        if slug in catalog:
            return slug
    return primary


def token_rates(catalog, slug):
    """(USD/prompt token, USD/completion token) or None if unknown."""
    row = (catalog or {}).get(slug)
    if not row or "prompt" not in row or "completion" not in row:
        return None
    return Decimal(row["prompt"]), Decimal(row["completion"])


def flat_usd(catalog, slug):
    """Per-generation USD from pricing.image or pricing.request (>0), else None."""
    row = (catalog or {}).get(slug) or {}
    for field in ("image", "request"):
        value = _usd(row.get(field))
        if value:
            return value
    return None


def ceiling(catalog, slug):
    """Worst-case per-token tariffs for a text model, or None when the live prompt/completion rates are unknown.

    Input is priced at max(prompt, cache write) and output at max(completion, internal reasoning), so a cache miss,
    a cache write or reasoning tokens can never push the real bill above the quoted ceiling.
    Returns (usd/input token, usd/output token, flat usd per request, context window or None, web-search usd or 0).
    """
    row = (catalog or {}).get(slug)
    if not row or "prompt" not in row or "completion" not in row:
        return None
    prompt, completion = Decimal(row["prompt"]), Decimal(row["completion"])
    inp = max(prompt, Decimal(row.get("input_cache_write", "0")))
    out = max(completion, Decimal(row.get("internal_reasoning", "0")))
    window = int(row["context"]) if row.get("context", "").isdigit() else None
    return inp, out, Decimal(row.get("request", "0")), window, Decimal(row.get("web_search", "0"))


# ----------------------------------------------------------- specialised media catalogs (images / videos)
_media_memory = {"data": None, "at": 0.0}
_PER_SECOND_USD = ("duration_seconds",)
_PER_SECOND_CENTS = ("cents_per_second_output", "cents_per_video_output_second")
_NOT_OUTPUT = ("input_", "reference", "continuation", "minimum", "upscale", "edit")


def video_usd(row, seconds=5):
    """Conservative USD for `seconds` of output: the most expensive per-second SKU (any resolution) x seconds.
    None when the model is priced another way (tokens, per megapixel...) and no safe bound exists."""
    skus = row.get("pricing_skus") if isinstance(row.get("pricing_skus"), dict) else {}
    best = None
    for key, raw in skus.items():
        if not isinstance(key, str) or any(mark in key for mark in _NOT_OUTPUT):
            continue
        unit = Decimal(1) if key.startswith(_PER_SECOND_USD) else Decimal("0.01") if key.startswith(_PER_SECOND_CENTS) else None
        value = _usd(raw)
        if unit is not None and value is not None:
            best = max(best or Decimal(0), value * unit)
    return None if best is None else best * seconds


_RES = re.compile(r"_(\d{3,4}p|2k|4k)(?=_|$)")


def video_quote(row, seconds, resolution, audio=False):
    """USD for exactly `seconds` at `resolution` (audio on/off): the SKU of that resolution (else the generic per-second SKU),
    never the most expensive one. Per-token SKUs (Seedance) are priced from the token formula at 24 fps.
    Returns (usd, estimated) or None when no safe figure exists."""
    skus = row.get("skus") if isinstance(row.get("skus"), dict) else {}
    resolution = str(resolution or "").lower()   # `4K` of the catalog vs `_4k` in the SKU name
    picked = {}
    for key, raw in skus.items():
        if not isinstance(key, str) or any(mark in key for mark in _NOT_OUTPUT):
            continue
        value = _usd(raw)
        if value is None:
            continue
        if key.startswith(_PER_SECOND_USD):
            unit = Decimal(1)
        elif key.startswith(_PER_SECOND_CENTS):
            unit = Decimal("0.01")
        else:
            continue
        if "without_audio" in key and audio or ("with_audio" in key and not audio):
            continue
        found = _RES.search(key)
        res = found.group(1) if found else ""
        if res in ("", resolution):
            picked[res] = max(picked.get(res, Decimal(0)), value * unit)
    if picked:
        return (picked.get(resolution) or picked.get("")) * seconds, False
    token = _usd(skus.get("video_tokens_" + resolution)) if resolution in ("1080p", "4k") else None   # per-resolution token rate (Seedance 2.6: 1080p / 4K differ)
    token = token or _usd(skus.get("video_tokens_without_audio" if not audio else "video_tokens"))
    width, height = VIDEO_SIZES.get(resolution, (0, 0))
    if token and width:
        return token * Decimal(width * height * 24 * seconds) / 1024, True
    return None


VIDEO_SIZES = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "4k": (3840, 2160)}


def parse_media(images, videos) -> dict:
    """{model_id: {"kind": "image"|"video", "usd5": str|None, "ok5": bool}} from the two specialised lists."""
    out = {}
    for row in images.get("data", []) if isinstance(images, dict) else []:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            out[row["id"]] = {"kind": "image"}
    for row in videos.get("data", []) if isinstance(videos, dict) else []:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            durations = row.get("supported_durations")
            usd = video_usd(row)
            res = row.get("supported_resolutions")
            skus = row.get("pricing_skus") if isinstance(row.get("pricing_skus"), dict) else {}
            out[row["id"]] = {"kind": "video", "usd5": None if usd is None else str(usd),
                              "ok5": not isinstance(durations, list) or 5 in durations,
                              "skus": {str(k): str(v) for k, v in skus.items()},
                              "durs": durations if isinstance(durations, list) else None,
                              "res": res if isinstance(res, list) else None}
    return out


async def _fetch_media() -> dict:
    timeout = aiohttp.ClientTimeout(total=20, connect=10)
    payloads = {}
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        for kind, url in MEDIA_URLS.items():
            async with session.get(url, proxy=_proxy(), allow_redirects=False) as response:
                if response.status != 200:
                    raise ValueError(f"OpenRouter {kind} models HTTP {response.status}")
                payloads[kind] = json.loads(await response.text())
    data = parse_media(payloads["image"], payloads["video"])
    if not data:
        raise ValueError("OpenRouter returned empty media catalogs")
    return data


async def get_media_catalog() -> dict | None:
    """Specialised image/video model lists (separate from /models). Redis -> live -> stale memory -> None. Never raises."""
    log = logging.getLogger(__name__)
    redis = None
    try:
        redis = _client()
        if redis is not None:
            cached = await redis.get(MEDIA_CACHE_KEY)
            if cached:
                data = json.loads(cached)
                if isinstance(data, dict) and data:
                    _media_memory["data"] = data
                    return data
    except Exception:
        log.warning("redis unavailable for OpenRouter media cache")
    if redis is None and _media_memory["data"] and time.monotonic() - _media_memory["at"] < CACHE_TTL:
        return _media_memory["data"]
    try:
        data = await _fetch_media()
    except Exception as error:
        log.warning("OpenRouter media catalog fetch failed: %s", type(error).__name__)
        return _media_memory["data"]
    _media_memory["data"] = data
    _media_memory["at"] = time.monotonic()
    try:
        if redis is not None:
            await redis.set(MEDIA_CACHE_KEY, json.dumps(data), ex=CACHE_TTL)
    except Exception:
        log.warning("redis unavailable for OpenRouter media cache")
    return data
