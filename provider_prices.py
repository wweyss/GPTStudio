"""Live provider price reconciliation (Tokenomics V2.1): OpenRouter, fal.ai and Kie.ai USD tariffs next to the CBR USD/RUB rate.

One snapshot {cbr_usd, synced_at, openrouter, fal, kie, errors} is cached in Redis for 6 hours (like the CBR rate itself); the last good
snapshot is kept without TTL and is used per provider when a live request fails. All requests go through the explicit Xray proxy
(trust_env=False); keys are sent only to their own hosts and never logged.
"""
import asyncio
import html as htmllib
import json
import logging
import os
import re
import time
from decimal import Decimal, InvalidOperation

import aiohttp

import cbr_rate
import openrouter_pricing
from ai_provider import proxy_url

OPENROUTER_URL = "https://openrouter.ai/api/v1/models"                                  # text & chat
OPENROUTER_IMAGE_URL = "https://openrouter.ai/api/v1/models?output_modalities=image"    # image generation & editing
OPENROUTER_VIDEO_URL = "https://openrouter.ai/api/v1/videos/models"                    # async video generation
OPENROUTER_URLS = (OPENROUTER_URL, OPENROUTER_IMAGE_URL, OPENROUTER_VIDEO_URL)
OPENROUTER_IMAGE_ENDPOINTS = "https://openrouter.ai/api/v1/images/models/{}/endpoints"   # the official per-endpoint price list of an image model
GEMINI_IMAGE_TOKENS_1K = Decimal(1120)   # output tokens of one 1K image of a Gemini image model (OpenRouter activity of Nano Banana 2 Lite: 1,120 tokens per image)
FAL_PRICING_URL = "https://api.fal.ai/v1/models/pricing"
KIE_PRICING_URL = "https://kie.ai/pricing"
KIE_PRICING_URLS = (KIE_PRICING_URL, "https://kie.ai/v3-api-pricing")
KIE_CREDIT_USD = Decimal("0.005")
OPENROUTER_IMAGE_MIN_USD = Decimal("0.005")   # pricing.image under half a cent is a per-token rate, not the USD of a whole image
FAL_CHUNK = 50
CACHE_KEY = "provider_prices:v2"
LAST_KEY = "provider_prices:v2:last"   # no TTL: last known good snapshot
CACHE_TTL = 6 * 3600
FAL_UNITS = ("image", "second", "video")

_redis = None
_memory = {"snap": None, "observed": {}, "promos": {}, "overrides": {}, "pins": {}, "margins": {}, "chains": {}}
PINS_SETTING = "price_pins"   # app_settings JSON {catalog key: credits}: a coin price kept as is after a provider switch
MARGINS_SETTING = "price_margins"   # app_settings JSON {catalog key: target margin "0.5123"}: an admin-applied price CUT (pricing.price_at_margin); raises use price_pins
CHAINS_SETTING = "provider_chains"   # app_settings JSON {catalog key | text model slug: [provider, ...]}: explicit primary -> fallback order
OVERRIDES_SETTING = "provider_overrides"   # app_settings JSON {catalog key: provider}
KIE_ROUTES_SETTING = "kie_media_models"   # app_settings JSON {catalog key: kie model id}, overlays the KIE_MEDIA_MODELS env
PROMO_THRESHOLD = Decimal("0.85")   # a live price at or below 85% of the base price (a >= 15% cut) is a provider discount
log = logging.getLogger(__name__)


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
    return number if number.is_finite() and number >= 0 else None


def _session():
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25, connect=10), trust_env=False)


# ------------------------------------------------------------------------------------------------ parsers (pure)
def parse_openrouter(payload) -> dict:
    """{slug: {prompt, completion, image}} (USD strings; per token for prompt/completion, per image for image)."""
    rows = openrouter_pricing.parse_models(payload)
    return {slug: {k: v for k, v in row.items() if k in ("prompt", "completion", "image")} for slug, row in rows.items()}


def parse_openrouter_videos(payload) -> dict:
    """{slug: {"second": USD per output second}} from GET /api/v1/videos/models. The price per second is the most expensive per-second SKU
    (openrouter_pricing.video_usd); a flat per-generation price (`pricing.request`) is kept as "generation". Rows with neither are
    kept without a price: the model is known to OpenRouter, the catalog fallback USD stays in force."""
    out = {}
    for row in payload.get("data", []) if isinstance(payload, dict) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        entry = {}
        skus = row.get("pricing_skus") if isinstance(row.get("pricing_skus"), dict) else {}
        if any(str(k).startswith(("duration_seconds", "cents_per", "video_tokens")) for k in skus):   # every tier (resolution x audio) is kept: a slot is priced from ITS tier, never from the most expensive one
            entry["skus"] = {str(k): str(v) for k, v in skus.items()}
        per_second = openrouter_pricing.video_usd(row, 1)
        if per_second is not None and per_second > 0:
            entry["second"] = str(per_second)
        flat = _usd((row.get("pricing") if isinstance(row.get("pricing"), dict) else {}).get("request"))
        if flat:
            entry["generation"] = str(flat)
        out[row["id"]] = entry
    return out


def openrouter_video_tier_usd(row, spec):
    """USD of the slot's own tier (resolution + duration + audio flag) from an OpenRouter video row; None when the row has no tier
    for it. Rows from an older snapshot (no `skus`) fall back to the flat / most-expensive-second figure so nothing disappears."""
    skus = (row or {}).get("skus")
    if skus:
        got = openrouter_pricing.video_quote({"skus": skus}, spec.duration, spec.res_label, audio=spec.audio)
        return got[0] if got else None
    flat, per_second = _usd((row or {}).get("generation")), _usd((row or {}).get("second"))
    return flat or (per_second * spec.duration if per_second else None)


def parse_fal(payload) -> dict:
    """{endpoint_id: {unit_price, unit}} from GET /v1/models/pricing; rows in a non-USD currency or an unknown shape are skipped."""
    rows = payload.get("prices") if isinstance(payload, dict) else payload
    out = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("endpoint_id"), str):
            continue
        price = _usd(row.get("unit_price"))
        if price is None or str(row.get("currency") or "USD").upper() != "USD":
            continue
        out[row["endpoint_id"]] = {"unit_price": str(price), "unit": str(row.get("unit") or "").lower()}
    return out


_TAG = re.compile(r"<[^>]+>")
_CREDITS = re.compile(r"(\d[\d\s,.]*)\s*credits?\b", re.I)


_DOLLARS = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)")
_PER_UNIT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:credits?)?\s*(?:/|per)\s*([a-z0-9]+)", re.I)
_UNIT_WORD = re.compile(r"\b(?:per|/)\s*([a-z]+)", re.I)
# a price quoted per second / minute / token / character cannot be a flat per-generation USD: such rows are skipped, never guessed
_NOT_FLAT_UNITS = ("second", "sec", "s", "minute", "min", "hour", "token", "tokens", "million", "m", "1k", "k", "thousand", "character", "char", "chars")


_TIER_RES = re.compile(r"\b(480p|720p|1080p|2k|4k)\b", re.I)
_TIER_SECS = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:s|sec|seconds?|с|сек\w*)(?![a-zа-яё0-9])", re.I)   # Latin `s` and Cyrillic `с` / `сек`
_TIER_AUDIO = re.compile(r"\b(?:with|incl\w*)\s+audio\b|со\s+звук", re.I)
_TIER_MUTE = re.compile(r"\b(?:no|without|silent)\s+audio\b|\bmute\b|без\s+звук", re.I)


def _kie_tier_key(cells) -> str:
    """`name | 720p | 4s | with audio`: the row name plus the resolution / duration / audio tier found in ITS OTHER cells (kie.ai prints
    them as separate columns). Only tiers the name does not already state are appended, so rows of one model never merge into the
    cheapest SKU. A row without tier cells keeps the bare name."""
    name = cells[0].lower()
    rest = " ".join(cells[1:])
    parts = []
    res = _TIER_RES.search(rest)
    if res and not _TIER_RES.search(name):
        parts.append(res.group(1).lower())
    secs = _TIER_SECS.search(rest)
    if secs and not _TIER_SECS.search(name):
        parts.append(f"{int(secs.group(1))}s")
    if not (_TIER_AUDIO.search(name) or _TIER_MUTE.search(name)):
        if _TIER_MUTE.search(rest):
            parts.append("no audio")
        elif _TIER_AUDIO.search(rest):
            parts.append("with audio")
    return " | ".join([name] + parts)


def _kie_row_usd(cells):
    """USD of ONE generation from the cells after the model name, or None. Understands the three layouts of kie.ai:
    `N credits` (legacy), a `$X` cell (`Our Price (USD)` / `from $X per image`) and a bare `N per model` credit figure."""
    tail = cells[1:]
    if any(re.match(r"\s*from\b.*\bper\s+request\b", cell, re.I) for cell in tail):   # "from $X per request" (Suno 0.002 vs the real 0.06 generate price) is a floor, never flat
        return None
    for cell in tail:
        unit = _UNIT_WORD.search(cell)
        if unit and unit.group(1).lower() in _NOT_FLAT_UNITS:
            return None
    values = []
    for cell in tail:
        m = _CREDITS.search(cell)
        if m:
            number = _usd(m.group(1).replace(" ", "").replace(",", "."))
            if number:
                values.append(number * KIE_CREDIT_USD)
    if values:
        return min(values)
    for cell in tail:
        m = _DOLLARS.search(cell)
        if m:
            number = _usd(m.group(1).replace(",", ""))
            return number if number else None
    for cell in tail:
        m = _PER_UNIT.search(cell)
        if m:
            number = _usd(m.group(1).replace(",", ""))
            return number * KIE_CREDIT_USD if number else None
    return None


def parse_kie_pricing(page: str) -> dict:
    """{model name (lower case): USD per generation} from the public pricing pages (kie.ai/pricing, kie.ai/v3-api-pricing): every table
    row holds a name and its price (credits x $0.005, or the `Our Price (USD)` cell); several rows of one name keep the cheapest SKU.
    Rows priced per second / token / minute are skipped (a flat USD would be wrong), header rows too. Unknown layout gives {}."""
    out = {}
    for row in re.findall(r"<tr\b.*?</tr>", page or "", re.S | re.I):
        cells = [htmllib.unescape(_TAG.sub(" ", c)).strip() for c in re.findall(r"<t[dh]\b.*?</t[dh]>", row, re.S | re.I)]
        cells = [re.sub(r"\s+", " ", c) for c in cells if c.strip()]
        if len(cells) < 2 or not cells[0] or _CREDITS.search(cells[0]) or _DOLLARS.search(cells[0]):
            continue
        usd = _kie_row_usd(cells)
        if usd:
            name = _kie_tier_key(cells)
            if name not in out or usd < Decimal(out[name]):
                out[name] = str(usd)
    for name, usd in parse_kie_embedded(page).items():
        out.setdefault(name, usd)
    return out


_KIE_NAME_KEYS = ("modelName", "model_name", "model", "displayName", "name", "title")
_KIE_CREDIT_KEYS = ("credits", "credit", "creditCost", "credit_cost", "creditsPerUse", "creditPrice", "consumeCredits", "minCredits", "min_credits")


def _walk_json(node, out):
    """Collect {name: USD} from every JSON object that holds a model name next to a credit figure (credits x $0.005)."""
    if isinstance(node, dict):
        name = next((node[k] for k in _KIE_NAME_KEYS if isinstance(node.get(k), str) and node[k].strip()), None)
        credit = None
        for key in _KIE_CREDIT_KEYS:
            value = node.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                continue
            number = _usd(str(value).replace(",", ".").strip())
            if number:
                credit = number
                break
        if name and credit and len(name) <= 80:
            usd = credit * KIE_CREDIT_USD
            key = name.strip().lower()
            if key not in out or usd < Decimal(out[key]):
                out[key] = str(usd)
        for value in node.values():
            _walk_json(value, out)
    elif isinstance(node, list):
        for value in node:
            _walk_json(value, out)


def parse_kie_embedded(page: str) -> dict:
    """{model name (lower case): USD} from the JSON that Next.js embeds in the pricing pages (<script id="__NEXT_DATA__"> and other
    application/json scripts). Best effort: broken JSON or an unknown shape gives {}."""
    out = {}
    for body in re.findall(r"<script\b[^>]*(?:id=\"__NEXT_DATA__\"|type=\"application/(?:ld\+)?json\")[^>]*>(.*?)</script>", page or "", re.S | re.I):
        try:
            _walk_json(json.loads(htmllib.unescape(body.strip())), out)
        except (ValueError, RecursionError):
            continue
    return out


_SECOND_ROW = re.compile(r"(?:\$\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*credits?)\s*(?:/|per)\s*(?:s|sec|second)\b", re.I)


def parse_kie_per_second(page: str) -> dict:
    """{model name (lower case): USD per output second} from table rows priced per second (`$0.05 / s`, `10 credits per second`);
    the cheapest figure of a name wins. Used only to scale a Kie price to a slot's own duration (5 s / 10 s)."""
    out = {}
    for row in re.findall(r"<tr\b.*?</tr>", page or "", re.S | re.I):
        cells = [re.sub(r"\s+", " ", htmllib.unescape(_TAG.sub(" ", c))).strip() for c in re.findall(r"<t[dh]\b.*?</t[dh]>", row, re.S | re.I)]
        cells = [c for c in cells if c]
        if len(cells) < 2 or not cells[0] or _SECOND_ROW.search(cells[0]):
            continue
        for cell in cells[1:]:
            m = _SECOND_ROW.search(cell)
            if m:
                usd = _usd((m.group(1) or "").replace(",", "")) if m.group(1) else None
                if usd is None and m.group(2):
                    credits = _usd(m.group(2).replace(",", ""))
                    usd = credits * KIE_CREDIT_USD if credits else None
                if usd:
                    name = _kie_tier_key(cells)
                    if name not in out or usd < Decimal(out[name]):
                        out[name] = str(usd)
                break
    return out


def kie_task_usd(data):
    """Actual USD of a completed Kie.ai task = credits consumed x $0.005 (recordInfo `data`); None when the response has no figure."""
    for source in (data, (data or {}).get("response") if isinstance(data, dict) else None):
        if isinstance(source, dict):
            for key in ("creditsConsumed", "consumeCredits", "credits"):
                value = _usd(source.get(key))
                if value is not None and not isinstance(source.get(key), bool):
                    return value * KIE_CREDIT_USD
    return None


# ------------------------------------------------------------------------------------------------ fetchers
async def _get_json(session, url):
    async with session.get(url, proxy=proxy_url(), allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError(f"OpenRouter HTTP {response.status}")
        return json.loads(await response.text())


def endpoint_image_usd(payload, slug=""):
    """USD of ONE base (1K) image from /images/models/<id>/endpoints: a per-image `output_image` price as is, a Gemini per-token price x
    GEMINI_IMAGE_TOKENS_1K. Priced variants (quality / resolution: Grok) and other token models (GPT Image) cannot be stated exactly -> None
    (the catalog USD stays in force). The dearest endpoint wins: never under-quote."""
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    endpoints = data.get("endpoints") if isinstance(data, dict) else data
    best = None
    for endpoint in endpoints if isinstance(endpoints, list) else []:
        for price in (endpoint.get("pricing") if isinstance(endpoint, dict) else None) or []:
            if not isinstance(price, dict) or price.get("billable") != "output_image" or price.get("variant"):
                continue
            cost = _usd(price.get("cost_usd"))
            if cost is None:
                continue
            if price.get("unit") == "image":
                usd = cost
            elif price.get("unit") == "token" and str(slug).startswith("google/gemini"):
                usd = cost * GEMINI_IMAGE_TOKENS_1K
            else:
                continue
            best = usd if best is None else max(best, usd)
    return best


async def _fetch_openrouter() -> dict:
    """Merge the three official discovery endpoints by id: /models (text), /models?output_modalities=image and /videos/models.
    The text list is mandatory; a failing image or video list only keeps the previously known rows of those models (logged)."""
    async with _session() as session:
        payload = await _get_json(session, OPENROUTER_URL)
        data = parse_openrouter(payload)
        if not data:
            raise ValueError("OpenRouter returned nothing")
        try:
            for slug, row in parse_openrouter(await _get_json(session, OPENROUTER_IMAGE_URL)).items():
                data[slug] = {**data.get(slug, {}), **row}
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            log.warning("OpenRouter image model list failed: %s", type(error).__name__)
        try:
            import models_catalog as mc
            for slug in sorted({s.model for s in mc.ALL.values() if s.kind in ("image", "edit") and s.model in data}):
                try:
                    usd = endpoint_image_usd(await _get_json(session, OPENROUTER_IMAGE_ENDPOINTS.format(slug)), slug)
                except (aiohttp.ClientError, ValueError, TimeoutError) as error:
                    log.warning("OpenRouter image price list of %s failed: %s", slug, type(error).__name__)
                    continue
                if usd is not None:
                    data[slug]["image_usd"] = str(usd)
        except ImportError:
            pass
        try:
            for slug, row in parse_openrouter_videos(await _get_json(session, OPENROUTER_VIDEO_URL)).items():
                data[slug] = {**data.get(slug, {}), **row}
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            log.warning("OpenRouter video model list failed: %s", type(error).__name__)
    try:
        import reasoning_caps
        reasoning_caps.observe_support(reasoning_caps.parse_support(payload))   # real `supported_parameters`, applied in memory at once
    except Exception:
        log.warning("reasoning metadata was not read")
    return data


FAL_DEAD_TTL = 6 * 3600          # an endpoint id that fal.ai answered 404 for is not asked again for 6 hours
FAL_RETRIES = 3                  # attempts per request on 429 / 5xx / network errors
FAL_BACKOFF = 1.0                # seconds, doubled per attempt (Retry-After wins, capped)
_fal_dead = {}                   # {endpoint id: unix time of the 404}


class FalAccessError(Exception):
    """fal.ai rejected the key (401 / 403): every further request would fail the same way."""


class FalThrottled(Exception):
    """429 / 5xx / network failure that outlived the retries: stop asking, keep what was fetched."""


def _fal_is_dead(endpoint) -> bool:
    at = _fal_dead.get(endpoint)
    if at is None:
        return False
    if time.time() - at > FAL_DEAD_TTL:
        _fal_dead.pop(endpoint, None)
        return False
    return True


async def _fal_get(session, key, params):
    """One pricing GET with backoff on 429 / 5xx / network errors. Returns (status, body); 401 / 403 raise FalAccessError."""
    for attempt in range(FAL_RETRIES):
        wait = FAL_BACKOFF * (2 ** attempt)
        try:
            async with session.get(FAL_PRICING_URL, params=params, proxy=proxy_url(), headers={"Authorization": f"Key {key}"},
                                   allow_redirects=False) as response:
                status, text = response.status, await response.text()
                retry_after = response.headers.get("Retry-After") if getattr(response, "headers", None) else None
        except (aiohttp.ClientError, TimeoutError):
            status, text, retry_after = None, "", None
        if status in (401, 403):
            raise FalAccessError(status)
        if status is not None and status != 429 and status < 500:
            return status, text
        if attempt + 1 < FAL_RETRIES:
            try:
                wait = min(float(retry_after), 10.0) if retry_after else wait
            except ValueError:
                pass
            await asyncio.sleep(wait)
    raise FalThrottled(status)


async def _fal_chunk(session, key, chunk, out, depth=0):
    """One pricing request. A rejected chunk (HTTP 4xx: usually one unknown / retired endpoint id) or an unreadable body is split in
    halves until the bad id is isolated; an isolated 404 id is remembered for FAL_DEAD_TTL and skipped, so a stale id neither blanks the
    fal.ai column nor is asked again. FalAccessError / FalThrottled propagate to _fetch_fal, which keeps everything fetched so far."""
    chunk = [e for e in chunk if not _fal_is_dead(e)]
    if not chunk:
        return
    cursor, pages = None, 0
    while pages < 10:
        params = [("endpoint_id", e) for e in chunk] + ([("cursor", cursor)] if cursor else [])
        status, text = await _fal_get(session, key, params)
        try:
            if status != 200:
                raise ValueError(f"fal.ai pricing HTTP {status}")
            payload = json.loads(text)
        except ValueError:   # includes json.JSONDecodeError
            if len(chunk) == 1 or depth > 6:
                if status == 404:
                    for endpoint in chunk:
                        _fal_dead[endpoint] = time.time()
                log.warning("fal.ai pricing skipped endpoint %s (HTTP %s)", chunk[0] if len(chunk) == 1 else f"({len(chunk)} ids)", status)
                return
            half = len(chunk) // 2
            await _fal_chunk(session, key, chunk[:half], out, depth + 1)
            await _fal_chunk(session, key, chunk[half:], out, depth + 1)
            return
        out.update(parse_fal(payload))
        cursor = payload.get("next_cursor") if isinstance(payload, dict) and payload.get("has_more") else None
        pages += 1
        if not cursor:
            return


async def _fetch_fal(endpoints) -> dict:
    """{endpoint: price row}. Problems do not discard fetched rows: they go to _memory["fal_issues"] (shown in the admin `errors`)."""
    key = os.getenv("FAL_KEY", "").strip()
    endpoints = sorted({e for e in endpoints if e})
    _memory["fal_issues"] = []
    if not key or not endpoints:
        return {}
    out = {}
    async with _session() as session:
        for i in range(0, len(endpoints), FAL_CHUNK):
            try:
                await _fal_chunk(session, key, endpoints[i:i + FAL_CHUNK], out)
            except FalAccessError as error:
                _memory["fal_issues"].append(f"fal: ключ отклонён (HTTP {error.args[0]}), проверьте FAL_KEY и права на pricing")
                log.warning("fal.ai pricing: key rejected (HTTP %s)", error.args[0])
                break
            except FalThrottled as error:
                _memory["fal_issues"].append(f"fal: ограничение или сбой (HTTP {error.args[0] or 'сеть'}), цены обновлены частично")
                log.warning("fal.ai pricing stopped after retries (HTTP %s): %s ids fetched", error.args[0], len(out))
                break
    return out


async def _fetch_kie(per_second=None) -> dict:
    """Both public Kie.ai price pages (/pricing and /v3-api-pricing), merged; the cheapest figure of a name wins. One page failing is
    tolerated, both failing raises."""
    out, failures = {}, 0
    async with _session() as session:
        for url in KIE_PRICING_URLS:
            try:
                async with session.get(url, proxy=proxy_url(), allow_redirects=False) as response:
                    if response.status != 200:
                        raise ValueError(f"Kie.ai pricing HTTP {response.status}")
                    page = await response.text()
                    for name, usd in parse_kie_pricing(page).items():
                        if name not in out or Decimal(usd) < Decimal(out[name]):
                            out[name] = usd
                    if per_second is not None:
                        for name, usd in parse_kie_per_second(page).items():
                            if name not in per_second or Decimal(usd) < Decimal(per_second[name]):
                                per_second[name] = usd
            except (aiohttp.ClientError, ValueError, TimeoutError):
                failures += 1
    if failures == len(KIE_PRICING_URLS):
        raise ValueError("Kie.ai pricing unavailable")
    if not out:   # pages loaded but nothing was parsed: a layout change must surface in `errors`, never look like a healthy empty list
        raise ValueError("Kie.ai pricing: 0 rows parsed")
    return out


FAL_PRICING_IDS = {"fal-ai/kling-video/v2.1/standard": ("fal-ai/kling-video/v2.1/standard/text-to-video",
                                                         "fal-ai/kling-video/v2.1/standard/image-to-video")}   # Kling 2.1 is priced per sub-endpoint


def fal_pricing_ids(spec) -> tuple:
    """fal.ai endpoint ids under which a snapshot may hold a catalog model's price (the bare id last, tolerated when present)."""
    return FAL_PRICING_IDS.get(spec.model, ()) + (spec.model,)


def fal_fetch_ids(spec) -> tuple:
    """Ids ASKED from the fal.ai pricing API: a model priced per sub-endpoint (Kling 2.1) is asked only by those; its bare id 404s."""
    return FAL_PRICING_IDS.get(spec.model) or (spec.model,)


def fal_pricing_id(spec) -> str:
    return fal_pricing_ids(spec)[0]


def fal_row(snap, spec):
    table = (snap or {}).get("fal") or {}
    return next((table[i] for i in fal_pricing_ids(spec) if i in table), None)


def fal_endpoints() -> list:
    import models_catalog as mc   # lazy: models_catalog imports this module
    own = {i for s in mc.CATALOG if s.provider == "fal" and s.kind != "voice" for i in fal_fetch_ids(s)}
    bench = {benchmark_endpoints(s)["fal_id"] for s in mc.CATALOG}
    return sorted((own | {b for b in bench if b}) - set(FAL_PRICING_IDS))   # bare ids that only exist as sub-endpoints are never asked


# ------------------------------------------------------------------------------------------------ snapshot
async def _load(key):
    try:
        redis = _client()
        if redis is not None:
            raw = await redis.get(key)
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
    except Exception:
        log.warning("redis unavailable for provider prices")
    return None


async def fetch_live_provider_prices(force=False) -> dict:
    """Snapshot of live tariffs. Fresh cache (6 h) -> live fetch (per provider; a failed provider keeps its last known values and
    is listed in `errors`) -> last saved snapshot. force=True skips the cache and re-reads the CBR rate too. Never raises."""
    if not force:
        cached = await _load(CACHE_KEY)
        if cached:
            _memory["snap"] = cached
            return cached
    last = await _load(LAST_KEY) or _memory["snap"] or {}
    errors = []
    snap = {"openrouter": last.get("openrouter") or {}, "fal": last.get("fal") or {}, "kie": last.get("kie") or {},
            "kie_second": last.get("kie_second") or {}}
    seconds = {}

    async def fetch_kie():
        return await _fetch_kie(seconds)
    for name, call in (("openrouter", _fetch_openrouter), ("fal", lambda: _fetch_fal(fal_endpoints())), ("kie", fetch_kie)):
        try:
            got = await call()
            if name == "fal":
                issues = _memory.pop("fal_issues", None) or []
                errors.extend(issues)
                snap["fal"] = {**snap["fal"], **got} if issues else (got or snap["fal"])   # a partial fetch never drops the last known prices
            elif got:
                snap[name] = got
            if name == "kie" and seconds:
                snap["kie_second"] = seconds
        except Exception as error:
            errors.append(f"{name}: {type(error).__name__}")
            log.warning("%s price fetch failed: %s", name, type(error).__name__)
    try:
        rate = await cbr_rate.refresh_usd_rub() if force else await cbr_rate.get_usd_rub()
    except Exception:
        rate = cbr_rate.last_known()
    snap.update(cbr_usd=str(rate), synced_at=int(time.time()), errors=errors)
    _memory["snap"] = snap
    try:
        redis = _client()
        if redis is not None:
            await redis.set(CACHE_KEY, json.dumps(snap), ex=CACHE_TTL)
            await redis.set(LAST_KEY, json.dumps(snap))
    except Exception:
        log.warning("redis unavailable for provider prices")
    return snap


# ------------------------------------------------------------------------------------------------ live USD per catalog slot
def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text).lower())


_VERSION_TAIL = r"(?:-(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{4}|preview|latest|beta|exp)|:[a-z0-9_-]+)+"


MODEL_ALIASES = {"qwen/qwen-max": ("qwen/qwen3-max", "qwen/qwen-max-latest", "qwen/qwen3-max-preview")}   # the same flagship listed under another slug


def openrouter_row(table, model):
    """(slug, row) of an OpenRouter-routed model: the exact id, else the same id with a dated / preview / `:variant` suffix on either side
    (`google/gemini-3-pro-image` <-> `google/gemini-3-pro-image-preview`, `x/y` <-> `x/y-20260101`). Never a different model: `deepseek-r1`
    does not match `deepseek-r1-distill-...`. The newest suffix wins on several hits. (None, None) when OpenRouter does not list it."""
    table = table or {}
    if not isinstance(model, str) or not model:
        return None, None
    for candidate in (model,) + MODEL_ALIASES.get(model, ()):
        if candidate in table:
            return candidate, table[candidate]
        hits = [k for k in table if re.fullmatch(re.escape(candidate) + _VERSION_TAIL, k) or re.fullmatch(re.escape(k) + _VERSION_TAIL, candidate)]
        if hits:
            return max(hits), table[max(hits)]
    return None, None


def openrouter_family_row(table, model, siblings=()):
    """Benchmark-only fallback: exact / dated match first, else the shortest same-vendor slug that continues `model` with a separator
    (`bytedance/seedance-2.5` -> `bytedance/seedance-2.5-pro`). Slugs that are other catalog models (`siblings`, e.g. the `-flash` twin)
    are never taken. Never used for charging."""
    slug, row = openrouter_row(table, model)
    if row is not None or not isinstance(model, str) or not model:
        return slug, row
    taken = set(siblings) - {model}
    hits = [k for k in (table or {}) if k not in taken and k.startswith(model) and k[len(model):len(model) + 1] in ("-", ".", ":", "_")]
    return (min(hits, key=len), table[min(hits, key=len)]) if hits else (None, None)


_KIE_RES = re.compile(r"\b(480p|720p|1080p|2k|4k)\b", re.I)
_KIE_SECS = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:s|sec|seconds?|с|сек\w*)(?![a-zа-яё0-9])", re.I)   # Latin `s` and Cyrillic `с` / `сек`
_KIE_VARIANT = ("fast", "lite", "pro", "turbo", "mini", "max", "ultra", "plus", "standard", "master", "flash", "preview", "light", "quality", "std")


def kie_tier_ok(name, spec) -> bool:
    """False when a Kie price-row NAME states a tier (resolution / duration / audio) other than the catalog slot's own."""
    text = str(name)
    res = _KIE_RES.search(text)
    if res and spec.kind == "video" and res.group(1).lower() != spec.res_label.lower():
        return False
    secs = _KIE_SECS.search(text)
    if secs and spec.kind == "video" and int(secs.group(1)) != spec.duration and "/" not in text[secs.end():secs.end() + 2]:
        return False
    low = text.lower()
    if spec.kind == "video":
        if re.search(r"\b(?:no|without|silent)\s+audio\b|\bmute\b", low) and spec.audio:
            return False
        if re.search(r"\bwith\s+audio\b", low) and not spec.audio:
            return False
    return True


def kie_flat_scaled(spec, usd):
    """A flat Kie list row without a stated duration is the 5 s base price: a 10 s (multiple of 5 s) slot costs duration/5 times as much."""
    if usd and spec.kind == "video" and spec.duration > 5 and spec.duration % 5 == 0:
        return usd * Decimal(spec.duration) / Decimal(5)
    return usd


def kie_row(spec, kie, extra=()) -> tuple:
    """(name, USD) of the Kie.ai pricing row that belongs to a catalog model, else (None, None). Names are normalised (case, spaces, dashes,
    a trailing `api` / `ai`); the catalog title and the routed Kie model id (KIE_MEDIA_MODELS) both count; equality beats containment."""
    def clean(text):
        text = _norm(text)
        return re.sub(r"(?:api|ai)$", "", text) if len(text) > 6 else text
    wants = {clean(spec.title)} | {clean(e) for e in extra if e}
    try:
        import kie_client
        verified = kie_client.KNOWN_KIE_COSTS.get(spec.key)
        if verified and kie_client.media_route(spec.key) == kie_client.KNOWN_IMAGE_ROUTES.get(spec.key):   # verified flat / tier cost wins over any parsed row
            return f"verified:{kie_client.media_route(spec.key)}", min(Decimal(v) for v in verified.values())
        kie_id = kie_client.media_route(spec.key)
    except Exception:
        kie_id = None
    for ident in (kie_id,):
        if ident:
            wants.update({clean(ident), clean(str(ident).rsplit("/", 1)[-1])})
    wants = {w for w in wants if len(w) >= 3}
    if not wants:
        return None, None
    best = None
    def sibling(have, w):   # `veo31` vs `veo31lite`: the leftover names another variant of the model, never the same one
        left = have.replace(w, "", 1) if w in have else w.replace(have, "", 1)
        return any(v in left for v in _KIE_VARIANT)
    for name, usd in (kie or {}).items():
        have = clean(str(name).split(" | ")[0])
        if not have or not kie_tier_ok(name, spec):
            continue
        if have in wants:
            score = 10_000
        elif len(have) >= 4 and any((have in w or w in have) and not sibling(have, w) for w in wants if len(w) >= 4):
            score = min(len(have), min(len(w) for w in wants))
        else:
            continue
        value = _usd(usd)
        if value and (best is None or score > best[0] or (score == best[0] and value < best[2])):
            best = (score, name, value)
    return (best[1], best[2]) if best else (None, None)


KIE_ONLY = ("suno", "kie")   # catalog providers served by Kie.ai alone (Suno and the Kie-only image / video / upscale slots)


def default_provider(spec) -> str:
    """The provider that serves a catalog model by default (no admin override): text / edit and every OpenRouter-native image or video
    model -> openrouter (a KIE_MEDIA_MODELS entry for them is only a runtime fallback twin, never a re-labelling); Suno -> kie; a fal.ai
    model is shown as kie only when KIE_MEDIA_MODELS routes it there; other fal.ai endpoints -> fal."""
    if spec.kind in ("text", "edit"):
        return "openrouter"
    if spec.provider in KIE_ONLY:
        return "kie"
    if spec.provider == "vmodel":
        return "vmodel"   # one provider, no twin and no fallback
    if spec.provider == "fal":
        try:
            import kie_client
            if kie_client.media_route(spec.key):
                return "kie"
        except Exception:
            pass
        return "fal"
    return "openrouter"


def native_provider(spec) -> str:
    """The provider that owns the model's own endpoint (fal.ai for fal slots, else OpenRouter); Suno is Kie only."""
    return "kie" if spec.provider in KIE_ONLY else "fal" if spec.provider == "fal" else "vmodel" if spec.provider == "vmodel" else "openrouter"


def available_providers(spec) -> list:
    """Providers that can really serve the slot RIGHT NOW (key configured, route known). Text / edit / voice / Suno have one."""
    if spec.kind in ("text", "edit", "voice", "music") or spec.provider in (*KIE_ONLY, "vmodel"):
        return [default_provider(spec)]
    out = []
    native = native_provider(spec)
    if native == "openrouter" or os.getenv("FAL_KEY", "").strip():
        out.append(native)
    try:
        import kie_client
        if kie_client.media_route(spec.key):
            out.append("kie")
    except Exception:
        pass
    return out or [default_provider(spec)]


def provider_override(key):
    """The admin-chosen provider of a catalog slot, or None (default routing)."""
    return _memory["overrides"].get(key)


def set_overrides(mapping):
    _memory["overrides"] = {str(k): str(v) for k, v in (mapping or {}).items() if v in SOURCE_LABEL}


def provider_chain(key):
    """The admin-set provider order of a catalog key / text model slug, or None. `provider_overrides` (one provider) keeps working: it is
    simply the first link when no chain is stored."""
    chain = _memory["chains"].get(key)
    if chain:
        return list(chain)
    first = _memory["overrides"].get(key)
    return [first] if first else None


def set_chains(mapping):
    import provider_registry
    _memory["chains"] = {str(k): [p for p in dict.fromkeys(v) if p in provider_registry.PROVIDERS]
                         for k, v in (mapping or {}).items() if isinstance(v, (list, tuple)) and v}


async def load_chains(db):
    try:
        raw = (await db.get_settings(CHAINS_SETTING)).get(CHAINS_SETTING)
        data = json.loads(raw) if raw else {}
        env = json.loads(os.getenv("PROVIDER_CHAINS_JSON") or "{}")   # the env value is the default, the DB value (admin) wins per key
        set_chains({**(env if isinstance(env, dict) else {}), **(data if isinstance(data, dict) else {})})
    except Exception:
        log.warning("provider chains were not loaded", exc_info=True)


async def save_chain(db, key, chain):
    """Persist one key's chain (empty / None clears it) and apply it at once, no restart."""
    current = dict(_memory["chains"])
    if chain:
        current[key] = list(chain)
    else:
        current.pop(key, None)
    await db.set_setting(CHAINS_SETTING, json.dumps(current, separators=(",", ":")))
    set_chains(current)


async def load_overrides(db):
    try:
        raw = (await db.get_settings(OVERRIDES_SETTING)).get(OVERRIDES_SETTING)
        data = json.loads(raw) if raw else {}
        set_overrides(data if isinstance(data, dict) else {})
    except Exception:
        log.warning("provider overrides were not loaded", exc_info=True)


async def save_override(db, key, provider):
    """Persist the choice (provider None / the default clears it). The override is valid only while the provider is available."""
    current = dict(_memory["overrides"])
    if provider is None:
        current.pop(key, None)
    else:
        current[key] = provider
    await db.set_setting(OVERRIDES_SETTING, json.dumps(current, separators=(",", ":")))
    set_overrides(current)


EDIT_MODELS_SETTING = "photo_edit_models"   # app_settings JSON {"enabled": [tier], "default": tier} of the photo editor


async def load_edit_models(db):
    try:
        raw = (await db.get_settings(EDIT_MODELS_SETTING)).get(EDIT_MODELS_SETTING)
        import models_catalog
        models_catalog.set_edit_conf(json.loads(raw) if raw else {})
    except Exception:
        log.warning("photo editor models were not loaded", exc_info=True)


async def save_edit_models(db, data):
    import models_catalog
    models_catalog.set_edit_conf(data)
    await db.set_setting(EDIT_MODELS_SETTING, json.dumps({"enabled": models_catalog._edit_conf["enabled"] or [], "default": models_catalog._edit_conf["default"]}, separators=(",", ":")))


async def load_kie_routes(db):
    try:
        raw = (await db.get_settings(KIE_ROUTES_SETTING)).get(KIE_ROUTES_SETTING)
        data = json.loads(raw) if raw else {}
        import kie_client
        kie_client.set_db_routes(data if isinstance(data, dict) else {})
    except Exception:
        log.warning("kie routes were not loaded", exc_info=True)


async def save_kie_routes(db, mapping):
    """Persist the admin's {catalog key: kie model id} map (replaces the stored one) and apply it at once, no restart."""
    import kie_client
    kie_client.set_db_routes(mapping)
    await db.set_setting(KIE_ROUTES_SETTING, json.dumps(kie_client.db_routes(), separators=(",", ":")))


def primary_provider(spec) -> str:
    """The provider that serves a model: the admin override while that provider is still available, else the default."""
    chosen = provider_override(spec.key)
    if chosen and chosen in available_providers(spec):
        return chosen
    return default_provider(spec)


SOURCE_LABEL = {"openrouter": "OpenRouter", "kie": "Kie", "fal": "Fal", "vmodel": "VModel"}


def provider_options(spec) -> list:
    """Every provider MAPPED to a catalog slot (it has a known equivalent), with whether it can be selected right now:
    [{id, label, selectable, note}], note `нет ключа` (API key missing) / `нет роута` (the runtime has no route to it: only the native provider
    and a Kie twin from KIE_MEDIA_MODELS can serve a request). Text / edit / voice / Suno have exactly one."""
    native = native_provider(spec)
    if spec.kind in ("text", "edit", "voice", "music") or spec.provider in (*KIE_ONLY, "vmodel"):
        only = default_provider(spec)
        return [{"id": only, "label": SOURCE_LABEL[only], "selectable": True, "note": ""}]
    ends = benchmark_endpoints(spec)
    mapped = [native] + [p for p, ok in (("openrouter", ends["openrouter_id"]), ("fal", ends["fal_id"]), ("kie", ends["kie_match"])) if ok and p != native]
    try:
        import kie_client
        kie_key, kie_route = kie_client.enabled(), bool(kie_client.media_routes().get(spec.key))
    except Exception:
        kie_key, kie_route = False, False
    out = []
    for p in mapped:
        key_ok = {"openrouter": True, "fal": bool(os.getenv("FAL_KEY", "").strip()), "kie": kie_key}[p]
        route_ok = p == native or (p == "kie" and kie_route)
        note = "нет ключа" if not key_ok else "" if route_ok else "нет роута"
        out.append({"id": p, "label": SOURCE_LABEL[p], "selectable": key_ok and route_ok, "note": note})
    return out


def switched_usd(spec):
    """models_catalog.quote: live USD of the provider the admin switched ONE native OpenRouter media slot to (Kie), else None (no change)."""
    chosen = provider_override(spec.key)
    if not chosen or chosen == native_provider(spec) or primary_provider(spec) != chosen:
        return None
    match = live_match(spec)
    return match["usd"] if match["matched"] else None


def price_pin(key):
    """Credits the admin kept after a provider switch (higher margin), or None. Applied as a floor: the price never drops below the pin
    and never below what the live tariff + target margin require."""
    value = _memory["pins"].get(key)
    return value if isinstance(value, int) and value > 0 else None


def set_pins(mapping):
    _memory["pins"] = {str(k): int(v) for k, v in (mapping or {}).items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}


async def load_pins(db):
    try:
        raw = (await db.get_settings(PINS_SETTING)).get(PINS_SETTING)
        data = json.loads(raw) if raw else {}
        set_pins(data if isinstance(data, dict) else {})
    except Exception:
        log.warning("price pins were not loaded", exc_info=True)


async def save_pin(db, key, credits):
    current = dict(_memory["pins"])
    if credits:
        current[key] = int(credits)
    else:
        current.pop(key, None)
    await db.set_setting(PINS_SETTING, json.dumps(current, separators=(",", ":")))
    set_pins(current)


def price_margin(key):
    """The target margin an admin applied to ONE fixed-price model (a price cut from the competitor advisor), or None."""
    value = _memory["margins"].get(key)
    return value if isinstance(value, Decimal) and Decimal("0.05") <= value <= Decimal("0.95") else None


def set_price_margins(mapping):
    out = {}
    for k, v in (mapping or {}).items():
        try:
            m = Decimal(str(v))
        except Exception:
            continue
        if m.is_finite() and Decimal("0.05") <= m <= Decimal("0.95"):
            out[str(k)] = m
    _memory["margins"] = out


async def load_price_margins(db):
    try:
        raw = (await db.get_settings(MARGINS_SETTING)).get(MARGINS_SETTING)
        data = json.loads(raw) if raw else {}
        set_price_margins(data if isinstance(data, dict) else {})
    except Exception:
        log.warning("price margins were not loaded", exc_info=True)


async def save_price_margin(db, key, margin):
    current = {k: str(v) for k, v in _memory["margins"].items()}
    if margin is None:
        current.pop(key, None)
    else:
        current[key] = str(Decimal(str(margin)))
    await db.set_setting(MARGINS_SETTING, json.dumps(current, separators=(",", ":")))
    set_price_margins(current)


def live_match(spec, snap=None, provider=None) -> dict:
    """{provider, usd, matched, slug}: the live USD of ONE generation from the model's primary provider; `matched` False = no live row
    was found (the catalog fallback price is in force)."""
    snap = snap if snap is not None else _memory["snap"]
    provider = provider or primary_provider(spec)
    result = {"provider": provider, "usd": None, "matched": False, "slug": spec.model}
    if not snap:
        return result
    if provider == "fal":
        row = fal_row(snap, spec)
        price = _usd((row or {}).get("unit_price"))
        if price is not None:
            unit = (row or {}).get("unit")
            if unit == "second" and spec.kind == "video":
                result.update(usd=price * spec.duration, matched=True)
            elif unit in ("image", "video"):
                result.update(usd=price, matched=True)
    elif provider == "kie":
        try:
            import kie_client
            kie_id = kie_client.media_route(spec.key)
        except Exception:
            kie_id = None
        observed = _usd(_memory["observed"].get(spec.key)) if kie_id else None   # per SLOT: 5 s and 10 s variants never share a price
        if kie_id:
            result["slug"] = kie_id
        if observed:   # actual credits consumed by a finished task beat the price list
            result.update(usd=observed, matched=True)
        elif spec.provider in KIE_ONLY:
            pass   # Suno is a flat $0.06 per generation (description and custom lyrics alike); the Kie list holds only partial "from" rows
        else:
            name, usd = kie_row(spec, snap.get("kie"))
            if usd and not _KIE_SECS.search(str(name)):
                usd = kie_flat_scaled(spec, usd)
            if usd:
                result.update(usd=usd, matched=True)
    else:
        slug, row = openrouter_row(snap.get("openrouter"), spec.model)
        if row is not None:
            result["slug"] = slug
        if row is not None and spec.kind in ("image", "edit"):
            price = _usd(row.get("image"))
            exact = _usd(row.get("image_usd"))   # /images/models/<id>/endpoints: the real USD of one base image
            if exact:
                result.update(usd=exact, matched=True)
            elif price and price >= OPENROUTER_IMAGE_MIN_USD:
                result.update(usd=price, matched=True)
            elif spec.fallback_usd is not None:
                # listed by OpenRouter but billed per image TOKEN (pricing.image < 0.005): the safe catalog USD is the per-image estimate
                result.update(usd=spec.fallback_usd, matched=True)
        elif row is not None and spec.kind == "video":
            tier = openrouter_video_tier_usd(row, spec)   # the slot's own resolution / duration / audio tier
            if tier:
                result.update(usd=tier, matched=True)
            # no usable rate fields: the model exists but the catalog fallback USD stays in force
    return result


# ------------------------------------------------------------------------------------------------ 3-provider USD comparison
# Explicit equivalents of a catalog slot at the OTHER providers. Defaults come from the catalog (its own provider's id); an id is added here only
# when it is verified, never guessed: a wrong id would show a wrong competitor price. Missing = that provider column shows "—".
BENCHMARK_OVERRIDES = {
    "edit_quality": {"openrouter_id": "google/gemini-3-pro-image-preview"},   # the listing slug verified in docs/MODEL_STACK_2026-12.md (the sold slug is kept)
    "kling_5": {"kie_match": "kling 2.1"}, "kling_10": {"kie_match": "kling 2.1"},
    "seedance": {"kie_match": "seedance 2.5"}, "seedance_10": {"kie_match": "seedance 2.5"},
    "seedance_flash": {"kie_match": "seedance 2.5 flash"},
}
COMPARE_KINDS = ("image", "edit", "video", "music", "voice")
COMPARE_PROVIDERS = ("openrouter", "fal", "kie")


def benchmark_endpoints(spec) -> dict:
    """{openrouter_id, fal_id, kie_match} of one catalog slot for the price comparison (None = no known equivalent)."""
    own_or = spec.model if spec.provider == "" and spec.kind in COMPARE_KINDS else None
    own_fal = fal_pricing_id(spec) if spec.provider == "fal" else None
    out = {"openrouter_id": own_or, "fal_id": own_fal, "kie_match": spec.title if spec.kind in ("image", "edit", "video", "music") else None}
    out.update(BENCHMARK_OVERRIDES.get(spec.key, {}))
    return out


def _fal_scaled(spec, row):
    """USD of the slot's base unit from a fal.ai pricing row: per-second x duration (video), flat per image / video / generation,
    per-character x 1000 (voice: base unit 1000 chars). Unknown units -> None."""
    price = _usd((row or {}).get("unit_price"))
    unit = str((row or {}).get("unit") or "").lower().strip()
    if price is None or not unit:
        return None
    if spec.kind == "voice":
        m = re.match(r"(\d+)?\s*(?:k\b)?\s*(?:char|characters?)\b", unit)
        if not m:
            return None
        count = Decimal(m.group(1) or 1) * (1000 if re.match(r"\d*\s*k\b", unit) else 1)
        return price * Decimal(1000) / count if count else None
    if unit == "second":
        return price * spec.duration if spec.kind == "video" else None
    if unit in ("image", "video", "generation", "request", "song", "audio", "track"):
        return price
    return None


def benchmark(spec, snap=None) -> dict:
    """{openrouter_usd, fal_usd, kie_usd} (Decimal | None) of ONE base unit of the catalog slot at each provider, from the cached snapshot."""
    snap = snap if snap is not None else _memory["snap"]
    out = {"openrouter_usd": None, "fal_usd": None, "kie_usd": None}
    if not snap:
        return out
    ends = benchmark_endpoints(spec)
    if ends["openrouter_id"] and spec.kind in ("image", "edit", "video"):
        try:
            import models_catalog as mc
            siblings = {s.model for s in mc.CATALOG}
        except Exception:
            siblings = set()
        _, row = openrouter_family_row(snap.get("openrouter"), ends["openrouter_id"], siblings)
        if row:
            if spec.kind == "video":
                out["openrouter_usd"] = openrouter_video_tier_usd(row, spec)
            else:
                price = _usd(row.get("image"))
                out["openrouter_usd"] = price if price and price >= OPENROUTER_IMAGE_MIN_USD else None
    if ends["fal_id"]:
        row = fal_row(snap, spec) if spec.provider == "fal" else (snap.get("fal") or {}).get(ends["fal_id"])
        out["fal_usd"] = _fal_scaled(spec, row)
    if ends["kie_match"] or spec.provider in KIE_ONLY:
        if spec.provider in KIE_ONLY:
            out["kie_usd"] = None   # flat catalog price, see live_match
        else:
            seconds = snap.get("kie_second") or {}
            if spec.kind == "video" and seconds:
                _, per_second = kie_row(spec, seconds, extra=(ends["kie_match"],))
                if per_second:
                    out["kie_usd"] = per_second * spec.duration
            if out["kie_usd"] is None:
                name, flat = kie_row(spec, snap.get("kie"), extra=(ends["kie_match"],))
                out["kie_usd"] = flat if _KIE_SECS.search(str(name)) else kie_flat_scaled(spec, flat)
    return out


def record_kie_usd(slot_key, usd):
    """Actual USD of a finished Kie task (credits consumed x $0.005): becomes the observed live rate of that catalog SLOT
    (`kling_5` and `kling_10` may share one Kie model id but differ in duration, so the id is never the key)."""
    value = _usd(usd)
    if slot_key and value:
        _memory["observed"][str(slot_key)] = str(value)


def live_flat_usd(spec, snap=None):
    """Live USD of ONE generation of `spec` from its primary provider, else None."""
    return live_match(spec, snap)["usd"]


def live_text_rates(spec, snap=None):
    """(USD/prompt token, USD/completion token) of a text model from the snapshot, else None."""
    snap = snap if snap is not None else _memory["snap"]
    row = openrouter_row((snap or {}).get("openrouter"), spec.model)[1]
    if not row or "prompt" not in row or "completion" not in row:
        return None
    return Decimal(row["prompt"]), Decimal(row["completion"])


def cached_override_usd(spec):
    """Used by models_catalog.quote for fal.ai / Suno slots: the live tariff from the in-process snapshot (None = unknown)."""
    try:
        return live_flat_usd(spec)
    except Exception:
        return None


# ------------------------------------------------------------------------------------------------ provider discounts (promos)
def detect_promo(live, stored):
    """Pure. `stored` = {base_api_usd, discount_pct, promo_active} or None. Returns (base, pct, active_kept).
    A live price at or below 85% of the base price is a provider discount (pct = rounded cut, base is kept); anything else is normal
    price drift: the base follows the live price (up AND down) and the discount is reset to 0."""
    live = Decimal(str(live))
    if live <= 0:
        return None
    if not stored:
        return live, 0, False
    base = Decimal(str(stored["base_api_usd"]))
    if base > 0 and live <= base * PROMO_THRESHOLD:
        return base, max(1, min(99, round((1 - live / base) * 100))), bool(stored.get("promo_active"))
    return live, 0, False


def live_usd_of(spec, snap, cbr_unused=None):
    """Live USD behind the price of a catalog model (text: start estimate), or None without a matched live row."""
    import pricing
    if spec.kind == "text":
        rates = live_text_rates(spec, snap)
        return None if rates is None else pricing.start_cost_usd(rates) + spec.request_usd
    if spec.kind in ("image", "video", "music"):
        return live_flat_usd(spec, snap)
    return None


async def refresh_promos(db, snap=None, auto=None) -> list:
    """Compare the live USD of every model with its stored base price; persist the state, publish it in memory (used by models_catalog
    pricing). Returns the models with an active discount. With `auto` (the admin switch) a NEW discount is published at once; a finished
    one is always withdrawn. Never raises."""
    import models_catalog as mc
    snap = snap if snap is not None else _memory["snap"]
    try:
        stored = await db.load_price_state()
        if auto is None:
            auto = (await db.get_settings("auto_promo")).get("auto_promo") == "1"
        rows, state = [], {}
        for spec in mc.CATALOG:
            if spec.kind in ("edit", "voice"):
                continue
            live = live_usd_of(spec, snap) if snap else None
            if live is None or live <= 0:
                if spec.key in stored:
                    state[spec.key] = stored[spec.key]
                continue
            old = stored.get(spec.key)
            verdict = detect_promo(live, old)
            base, pct, kept = verdict
            active = kept or (bool(auto) and pct > 0 and not (old and old["discount_pct"] > 0))
            if pct == 0:
                active = False
            rows.append((spec.key, base, live, pct, active))
            state[spec.key] = {"base_api_usd": base, "live_api_usd": live, "discount_pct": pct, "promo_active": active}
        if rows:
            await db.save_price_state(rows)
        set_promo_state(state)
        return [k for k, v in state.items() if v["discount_pct"] > 0 and v["promo_active"]]
    except Exception:
        log.warning("provider discount refresh failed", exc_info=True)
        return []


def set_promo_state(state):
    _memory["promos"] = {k: {"base": Decimal(str(v["base_api_usd"])), "live": Decimal(str(v["live_api_usd"])),
                             "pct": int(v["discount_pct"]), "active": bool(v["promo_active"])} for k, v in (state or {}).items()}


def promo_info(key):
    """{base, live, pct, active} for a model with a provider discount, else None."""
    row = _memory["promos"].get(key)
    return row if row and row["pct"] > 0 and row["live"] > 0 else None


def charge_factor(key) -> Decimal:
    """Multiplier of the API cost that is actually charged: 1 normally and for a PUBLISHED promo (the customer gets the cut);
    base/live for a detected-but-hidden promo, so a provider discount never silently lowers a price the admin did not publish."""
    row = promo_info(key)
    return Decimal(1) if row is None or row["active"] else row["base"] / row["live"]


def base_factor(key) -> Decimal:
    """base/live of a PUBLISHED promo (the 'old price' multiplier), else 1."""
    row = promo_info(key)
    return row["base"] / row["live"] if row and row["active"] else Decimal(1)


async def refresh_loop(db, interval=6 * 3600):
    """Background: re-read provider prices and promos every 6 hours (cache TTL) so the live USD behind prices never goes stale."""
    while True:
        try:
            await load_overrides(db)
            await load_chains(db)
            await load_pins(db)
            await load_price_margins(db)
            await load_kie_routes(db)
            await load_edit_models(db)
            import price_experiments
            await price_experiments.load(db)
            snap = await fetch_live_provider_prices()
            await refresh_promos(db, snap)
            import reasoning_caps
            await reasoning_caps.refresh(db)
        except Exception:
            log.warning("provider price refresh failed", exc_info=True)
        await asyncio.sleep(interval)
