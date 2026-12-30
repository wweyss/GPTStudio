"""Competitor price benchmarks (GPTunneL / 24AI / ProxyAPI scrape + manual Syntx AI / chad) and the CAC-aware price advisor.

Nothing here changes a price by itself. The admin sees a recommendation per model, may edit it and applies it explicitly
(`apply_prices`): raises go through `price_pins` (a floor), cuts through `pricing.price_at_margin` (`price_margins`).
"""
import hashlib
import html as htmllib
import json
import logging
import math
import re
import statistics
import time
from datetime import datetime, timezone
from decimal import Decimal

from urllib.parse import urljoin, urlsplit

import aiohttp

import margin_watchdog
import models_catalog as mc
import openrouter_pricing
import pricing
import provider_prices

log = logging.getLogger(__name__)

SOURCES = {"gptunnel": "GPTunneL", "syntx": "Syntx AI", "24ai": "24AI", "chad": "chad AI / BotHub", "proxyapi": "ProxyAPI"}
PAGES = (("image", "https://www.gptunnel.ru/ru/prices/image"), ("video", "https://www.gptunnel.ru/ru/prices/video"))
_BASE = "https://www.gptunnel.ru/ru/prices/"
# Optional vendor subpages: a missing slug (404) or a network error is skipped silently and never breaks the rest of the scrape.
VENDOR_PAGES = tuple((f"{kind}/{vendor}", f"{_BASE}{kind}/{vendor}") for kind, vendors in
                     (("image", ("google", "grok", "bytedance")), ("video", ("kling", "minimax", "veo", "bytedance"))) for vendor in vendors)
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_PAGE_BYTES = 6_000_000   # proxyapi.ru/pricing is ~2.4 MB of server-rendered cards
AI24_URL = "https://24ai.tech/ai/"
PROXYAPI_URL = "https://proxyapi.ru/pricing"
UNITS = {"\u0438\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435": "image", "\u0441\u0435\u043a": "sec"}   # "izobrazhenie", "sek"
RUB = "\u20bd"
LAST_SCRAPE = "competitor_last_scrape"
JUMP = Decimal(5)                 # a price >5x above / below its baseline is a parse error, not a market move
MIN_SHARE = Decimal("0.5")        # fewer than 50 % of the models seen last time: the page is rejected, the baseline stays
BASELINE_DAYS, MANUAL_DAYS, BASELINE_N = 30, 180, 10
CLAMP_DOWN, CLAMP_UP = Decimal("0.8"), Decimal("1.2")
GROSS_FLOOR = 20                  # gross >= 50 % (margin_watchdog.LOW_MARGIN_PCT): credits >= api_rub / (0.10 * 0.5)
CAC_LOAD_MAX = Decimal("0.25")
DEFAULT_ORDERS_PER_PAYER = Decimal("1.5")
MIN_PAYERS = 10
FALLBACK_AVG_ORDER_RUB = Decimal(500)
MAX_RAISE = Decimal(3)            # a manual price above 3x the current one is a typo
SCRAPE_COOLDOWN = 60
_last_manual_scrape = [0.0]
CREDIT_RUB = pricing.NET_RUB_PER_CREDIT


# ------------------------------------------------------------------------------------------------ parsing
_ROW = re.compile(r"<tr\b.*?</tr>", re.S)
_NAME = re.compile(r'class="price-model-link"[^>]*>(.*?)</a>', re.S)
_WAS = re.compile(r'<s class="pc-was">(.*?)</s>', re.S)
_PROMO = re.compile(r'<span class="pc-promo">(.*?)</span>', re.S)
_UNIT = re.compile(r'<span class="pc-unit">(.*?)</span>', re.S)
_PRICE = re.compile(r"(\d[\d\s\u00a0]*(?:[.,]\d+)?)\s*" + RUB)


def _text(fragment):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<!--.*?-->", "", fragment, flags=re.S)))).strip()


def _number(text):
    m = _PRICE.search(text)
    if not m:
        return None
    try:
        value = Decimal(re.sub(r"[\s\u00a0]", "", m.group(1)).replace(",", "."))
    except Exception:
        return None
    return value if value > 0 else None


def norm(name):
    return re.sub(r"[^0-9a-z\u0430-\u044f]+", "", str(name).lower())


def parse_prices(page):
    """GPTunneL price table -> [{name, unit, list_rub, now_rub, promo_pct, from_tier}]. Rows with an unknown unit (tokens, characters) are skipped.
    `list_rub` is the standard price (the struck-out one when the site shows its own promotion), `now_rub` is what the page charges now."""
    out = []
    for row in _ROW.findall(page or ""):
        name = _NAME.search(row)
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, flags=re.S)
        if not name or len(cells) < 2:
            continue
        cell = cells[1]
        unit_m = _UNIT.search(cell)
        unit = UNITS.get(_text(unit_m.group(1)).lstrip("/ ").strip()) if unit_m else None
        if unit is None:
            continue
        was = _WAS.search(cell)
        promo = _PROMO.search(cell)
        body = _WAS.sub("", cell)
        body = _PROMO.sub("", body)
        body = _UNIT.sub("", body)
        now = _number(_text(body))
        list_rub = _number(_text(was.group(1))) if was else now
        if now is None or list_rub is None:
            continue
        pct = re.sub(r"\D", "", _text(promo.group(1))) if promo else ""
        out.append({"name": _text(name.group(1)), "unit": unit, "list_rub": list_rub, "now_rub": now,
                    "promo_pct": int(pct) if pct else 0, "from_tier": _text(body).startswith("\u043e\u0442")})
    return out


_AI24_ITEM = re.compile(r'<li class="mgrp__item"([^>]*)>')
_DATA_ATTR = re.compile(r'data-([\w-]+)="([^"]*)"')
_ARTICLE = re.compile(r"<article\b.*?</article>", re.S)
_H3 = re.compile(r"<h3\b[^>]*>(.*?)</h3>", re.S)
_PER_SEC = re.compile(r"(\d[\d\s\u00a0]*(?:[.,]\d+)?)\s*" + RUB + r"\s*\u0437\u0430\s*1\s*\u0441\u0435\u043a\u0443\u043d\u0434")   # "N RUB za 1 sekundu"
_FROM_WORD = re.compile(r"(?<!\S)\u043e\u0442(?!\S)")


def _flat(fragment):
    """Markup -> one line of text; tags become spaces so adjacent cells never glue together."""
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<!--.*?-->", "", fragment or "", flags=re.S)))).strip()


def parse_24ai(page):
    """24ai.tech/ai/ model catalogue -> image rows only. Each `li.mgrp__item` carries data-name / data-tasks / data-cost (RUB per generation,
    `data-cost-label` starts with 'ot' for a from-price). Video is skipped: its price is per generation with no stated duration, so a
    per-second figure cannot be derived without guessing; text models are per request."""
    out, seen = [], set()
    for attrs in _AI24_ITEM.findall(page or ""):
        a = dict(_DATA_ATTR.findall(attrs))
        name = htmllib.unescape(a.get("name", "")).strip()
        if "image" not in a.get("tasks", "").split() or not name or name in seen:
            continue
        try:
            cost = Decimal(a.get("cost", ""))
        except Exception:
            continue
        if not cost.is_finite() or cost <= 0:
            continue
        seen.add(name)
        out.append({"name": name, "unit": "image", "list_rub": cost, "now_rub": cost, "promo_pct": 0,
                    "from_tier": a.get("cost-label", "").strip().startswith("\u043e\u0442")})
    return out


def parse_proxyapi(page):
    """proxyapi.ru/pricing model cards (`<article>` with an `<h3>` title) -> video rows priced 'N RUB per 1 second'. Image models there are
    priced per 1M tokens and audio per minute / 1M characters, so they have no usable unit and are skipped."""
    out, seen = [], set()
    for art in _ARTICLE.findall(page or ""):
        title = _H3.search(art)
        text = _flat(art)
        m = _PER_SEC.search(text)
        name = _flat(title.group(1)) if title else ""
        if not m or not name or name in seen:
            continue
        try:
            price = Decimal(re.sub(r"[\s\u00a0]", "", m.group(1)).replace(",", "."))
        except Exception:
            continue
        if price <= 0:
            continue
        seen.add(name)
        out.append({"name": name, "unit": "sec", "list_rub": price, "now_rub": price, "promo_pct": 0, "from_tier": bool(_FROM_WORD.search(text))})
    return out


# GPTunneL titles that are exactly one of our models under a shorter name. Anything not exact stays unmatched.
ALIASES = {"image2": "gpt_image", "grokimagine15": "grok_video15", "nanobanana2": "gemini_image", "nanobanana3": "banana3",
           "nanobananapro": "banana_pro", "seedream50": "seedream", "seedream55": "seedream55", "kling40": "kling4_5", "kling45": "kling45p_480",
           "hailuo": "hailuo", "minimax": "hailuo", "veo31": "veo31", "veo31lite": "veo31_lite",
           "gen45": "runway45", "happywan": "wan", "grokimagine15lite": "grok_video_lite", "grokimaginevideo15lite": "grok_video_lite"}


def match_keys(names_unit, specs=None):
    """{norm(title): model key}. Several slots of one model (durations / qualities) share a title: the scraped 'from' price is the
    cheapest tier, so it is attached to the cheapest slot only (lowest fallback USD per second / image)."""
    best = {}
    for spec in specs if specs is not None else mc.CATALOG:
        if spec.kind not in ("image", "video") or spec.hidden:
            continue
        cost = Decimal(spec.fallback_usd or 9999) / (max(spec.duration, 1) if spec.kind == "video" else 1)
        k = (norm(spec.title), spec.kind)
        if k not in best or cost < best[k][0]:
            best[k] = (cost, spec.key)
    out = {k: v[1] for k, v in best.items()}
    if specs is None:
        out.update({a: key for a, key in ALIASES.items() if any(sp.key == key for sp in mc.CATALOG)})
    return out


# ------------------------------------------------------------------------------------------------ guards and baselines
def classify(price, baseline):
    """(promo, anomaly) of a new observation against the baseline: a >=15 % cut is a promotion (detect_promo), a >5x jump either way an anomaly.
    Neither ever moves the baseline."""
    if baseline is None:
        return False, False
    p, b = Decimal(str(price)), Decimal(str(baseline))
    if b <= 0:
        return False, False
    if p > b * JUMP or p * JUMP < b:
        return False, True
    got = provider_prices.detect_promo(p, {"base_api_usd": b, "promo_active": False})
    return bool(got and got[1] > 0), False


def _ts(row):
    t = row["observed_at"]
    return t.timestamp() if hasattr(t, "timestamp") else float(t)


def baseline_of(rows, now=None):
    """Baseline RUB of ONE (source, model) from its newest-first rows: the newest manual price (<=180 d) when it is newer than the scraped
    ones, else the median of the last 10 clean scraped prices (<=30 d). Promo / anomaly rows are ignored. None without data."""
    now = time.time() if now is None else now
    manual = [r for r in rows if r["kind"] == "manual" and now - _ts(r) <= MANUAL_DAYS * 86400]
    clean = [r for r in rows if r["kind"] == "scraped" and not r["promo_flag"] and not r["anomaly_flag"] and now - _ts(r) <= BASELINE_DAYS * 86400]
    if manual and (not clean or _ts(manual[0]) >= _ts(clean[0])):
        return Decimal(str(manual[0]["price_rub"]))
    if not clean:
        return None
    return Decimal(str(statistics.median(Decimal(str(r["price_rub"])) for r in clean[:BASELINE_N])))


def benchmarks(rows, now=None):
    """{model_key: {source: {rub, kind, at, promo}}} from newest-first rows. `promo` = the newest observation was flagged (shown, not used)."""
    grouped = {}
    for r in rows:
        grouped.setdefault((r["model_key"], r["source"]), []).append(r)
    out = {}
    for (key, source), items in grouped.items():
        base = baseline_of(items, now)
        if base is None:
            continue
        out.setdefault(key, {})[source] = {"rub": float(base), "kind": items[0]["kind"], "at": items[0]["observed_at"].isoformat() if hasattr(items[0]["observed_at"], "isoformat") else None,
                                            "promo": bool(items[0]["promo_flag"]), "unit": items[0]["unit"]}
    return out


def market_rub(sources):
    """Median of the per-source baselines (RUB per unit), or None."""
    values = [Decimal(str(v["rub"])) for v in (sources or {}).values()]
    return Decimal(str(statistics.median(values))) if values else None


def sanity(parsed, previous_count):
    """None when the page may be used, else the reason to keep the previous baseline."""
    if not parsed:
        return "empty or unreadable page"
    if previous_count and Decimal(len(parsed)) < Decimal(previous_count) * MIN_SHARE:
        return f"only {len(parsed)} of {previous_count} models parsed"
    return None


# ------------------------------------------------------------------------------------------------ scraping
MAX_REDIRECTS = 5
ALLOWED_HOSTS = {"gptunnel.ru", "www.gptunnel.ru", "24ai.tech", "www.24ai.tech", "proxyapi.ru", "www.proxyapi.ru"}


def _safe_url(url):
    u = urlsplit(url)
    return u.scheme == "https" and (u.hostname or "").lower() in ALLOWED_HOSTS


def scrape_proxy():
    """The explicit Xray tunnel (HTTPS_PROXY, resolved like ai_provider.proxy_url) or None. Never touches trust_env."""
    try:
        import ai_provider
        return ai_provider.proxy_url()
    except Exception:
        return None


async def fetch_page(session, url, proxy=None):
    """GET with manual redirects: only https on the allow-listed competitor hosts, at most MAX_REDIRECTS hops; `proxy` is passed explicitly."""
    for _ in range(MAX_REDIRECTS + 1):
        if not _safe_url(url):
            raise RuntimeError("redirect to a foreign host")
        extra = {"proxy": proxy} if proxy else {}
        async with session.get(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"}, allow_redirects=False,
                               timeout=aiohttp.ClientTimeout(total=20), **extra) as resp:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                if not loc:
                    raise RuntimeError(f"HTTP {resp.status}")
                url = urljoin(url, loc)
                continue
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            body = b""
            async for chunk in resp.content.iter_chunked(65536):   # StreamReader.read(n) returns only the first chunk: read to EOF
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    raise RuntimeError("page too large")
            return body.decode(resp.charset or "utf-8", errors="replace")
    raise RuntimeError("too many redirects")


def _hash(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()


_TIER_SUFFIX = re.compile(r"\s*\[[^\]]*\]\s*$")   # "Nano Banana 2 [2K]" -> "Nano Banana 2"


def plan_observations(parsed, keys, history, cbr=None, source="gptunnel", keep_manual=False, skipped=None, now=None):
    """Pure. parsed rows of one `source` -> (items to store, unmatched names). Each item is guarded against its baseline (promo / >5x anomaly);
    a promotion the site labels itself is stored at the STANDARD price with the real price in the note. With `keep_manual` a model that has
    a manual price younger than MANUAL_DAYS is left alone (its name goes to `skipped`): the admin's number is never overwritten by a scrape."""
    items, unmatched = [], []
    now = time.time() if now is None else now
    for row in sorted(parsed, key=lambda r: r["list_rub"]):   # cheapest tier first: "Name [2K]/[4K]" collapse onto one key, the lowest price wins
        n = norm(_TIER_SUFFIX.sub("", str(row["name"])))
        key = keys.get((n, "image" if row["unit"] == "image" else "video")) or keys.get(n)   # plain-name keys are the exact aliases
        if key is None:
            unmatched.append(row["name"])
            continue
        if any(i["model_key"] == key and i["unit"] == row["unit"] for i in items):
            if skipped is not None:
                skipped.append(row["name"])
            continue
        price = row["list_rub"]
        past = history.get((source, key), [])
        if keep_manual and any(r["kind"] == "manual" and now - _ts(r) <= MANUAL_DAYS * 86400 for r in past):
            if skipped is not None:
                skipped.append(row["name"])
            continue
        base = baseline_of(past)
        promo, anomaly = classify(price, base)
        note = f"\u0430\u043a\u0446\u0438\u044f \u2212{row['promo_pct']}%: {row['now_rub']} {RUB}" if row["promo_pct"] else ""
        items.append({"source": source, "model_key": key, "tier": "min" if row["from_tier"] else "std", "unit": row["unit"],
                      "price_rub": price, "price_usd_equiv": (price / cbr) if cbr else None, "kind": "scraped", "promo_flag": promo,
                      "anomaly_flag": anomaly, "raw_hash": _hash(source, key, price), "note": note[:200]})
    return items, unmatched


# (source, summary key, url, parser, optional, keep manual overrides). A missing optional page (404 / no table) is skipped silently.
SITES = (tuple(("gptunnel", n, u, parse_prices, False, False) for n, u in PAGES)
         + tuple(("gptunnel", n, u, parse_prices, True, False) for n, u in VENDOR_PAGES)
         + (("24ai", "24ai", AI24_URL, parse_24ai, False, True), ("proxyapi", "proxyapi", PROXYAPI_URL, parse_proxyapi, False, True)))


async def _read_site(session, url, parser, fetch, proxy):
    """(rows, via). Direct first (up to 3 reads: the live site sometimes serves a shell without the table), then once through the Xray tunnel
    when one is configured. Raises the last error when nothing was parsed and a request failed."""
    parsed, error = [], None
    try:
        for _ in range(3):
            parsed = parser(await fetch(session, url))
            if parsed:
                return parsed, "direct"
    except Exception as exc:
        error = exc
    if proxy:
        try:
            parsed = parser(await fetch(session, url, proxy=proxy))
            if parsed:
                return parsed, "proxy"
        except Exception as exc:
            error = exc
    if error is not None:
        raise error
    return parsed, "direct"


async def scrape(db, cbr=None, fetch=fetch_page):
    """Fetch every competitor page (GPTunneL, 24AI, ProxyAPI + optional vendor subpages) and store guarded observations. Never raises, and one
    failing site never stops the others: the summary (also saved) has `by_source` {parsed, stored, errors, via, skipped_manual}."""
    prev = {}
    try:
        prev = json.loads((await db.get_settings(LAST_SCRAPE)).get(LAST_SCRAPE) or "{}")
    except Exception:
        prev = {}
    counts, stored, unmatched, errors, by_source = dict(prev.get("counts") or {}), 0, [], [], {}
    history = {}
    for r in await db.competitor_rows(days=MANUAL_DAYS + 1):
        history.setdefault((r["source"], r["model_key"]), []).append(r)
    keys = match_keys(None)
    proxy = scrape_proxy()
    async with aiohttp.ClientSession() as session:
        for source, unit_name, url, parser, optional, keep_manual in SITES:
            info = by_source.setdefault(source, {"parsed": 0, "stored": 0, "unchanged": 0, "errors": [], "via": "", "skipped_manual": 0})
            label = unit_name if source == "gptunnel" else source

            def fail(msg):
                if not optional:
                    errors.append(f"{label}: {msg}")
                    info["errors"].append(f"{label}: {msg}")
            try:
                parsed, via = await _read_site(session, url, parser, fetch, proxy)
                if optional and not parsed:
                    continue
                if not parsed and source == "24ai" and any(i["stored"] or i.get("unchanged") for i in by_source.values()):
                    info["errors"].append("24ai: empty page (JS shell), manual prices kept")   # not a banner error: other sources succeeded
                    continue
                why = sanity(parsed, counts.get(unit_name))
                if why:
                    fail(f"{why}; baseline kept")
                    continue
                counts[unit_name] = len(parsed)
                skipped = []
                items, miss = plan_observations(parsed, keys, history, cbr, source=source, keep_manual=keep_manual, skipped=skipped)
                unmatched += miss
                n = 0
                for item in items:
                    n += 1 if await db.competitor_upsert(item) else 0
                stored += n
                info["parsed"] += len(parsed)
                info["stored"] += n
                info["unchanged"] += len(items) - n   # matched and valid, but the same price is already saved (24 h dedup): not a failure
                info["skipped_manual"] += len(skipped)
                info["unmatched"] = info.get("unmatched", 0) + len(miss)
                info["via"] = info["via"] if info["via"] == "proxy" else via
            except Exception as exc:
                fail(str(exc)[:160] or type(exc).__name__)
    await db.competitor_prune()
    summary = {"at": datetime.now(timezone.utc).isoformat(), "counts": counts, "stored": stored, "unmatched": unmatched[:40], "errors": errors,
               "by_source": by_source, "proxy": bool(proxy)}
    await db.set_setting(LAST_SCRAPE, json.dumps(summary, separators=(",", ":")))
    return summary


async def refresh_loop(db, interval=6 * 3600):
    import asyncio
    await asyncio.sleep(120)
    while True:
        try:
            await scrape(db)
        except Exception:
            log.warning("competitor price refresh failed", exc_info=True)
        await asyncio.sleep(interval)


# ------------------------------------------------------------------------------------------------ recommendation
def floor_credits(api_rub, category):
    """Lowest price that keeps gross margin >= 50 % (margin_watchdog threshold) and the category minimum."""
    return max(pricing.MIN_CHARGE, pricing.CATEGORY_MIN.get(category, 0), math.ceil(Decimal(api_rub) * GROSS_FLOOR))


def cac_share(cac_rub, orders_per_payer, avg_order_rub):
    """Share of a payer's expected lifetime revenue that the acquisition cost eats (capped at 25 %)."""
    revenue = Decimal(orders_per_payer) * Decimal(avg_order_rub)
    if not cac_rub or Decimal(cac_rub) <= 0 or revenue <= 0:
        return Decimal(0)
    return min(CAC_LOAD_MAX, Decimal(cac_rub) / revenue)


def recommend(*, api_usd, cbr, category, current, formula, market_unit_rub, units, undercut_pct, share):
    """Pure. -> {floor, cac_load, market, recommended}. recommended = max(floor, clamp(min(formula + cac_load, market), 0.8x..1.2x current))."""
    api_rub = Decimal(str(api_usd)) * Decimal(str(cbr))
    floor = floor_credits(api_rub, category)
    cac_load = math.ceil(Decimal(formula) * share) if share > 0 else 0
    target = Decimal(formula + cac_load)
    market = None
    if market_unit_rub is not None:
        market = math.ceil(Decimal(market_unit_rub) * Decimal(units) * (1 - Decimal(undercut_pct) / 100) / CREDIT_RUB)
        target = min(target, Decimal(market))
    lo, hi = math.ceil(Decimal(current) * CLAMP_DOWN), math.floor(Decimal(current) * CLAMP_UP)
    rec = max(floor, min(max(math.ceil(target), lo), hi))
    return {"floor": floor, "cac_load": cac_load, "market": market, "recommended": rec}


def check(credits, api_usd, cbr):
    """margin_watchdog verdict of a coin price: (gross %, net %, anomalies)."""
    got = margin_watchdog.evaluate({"credits_charged": int(credits), "api_usd": api_usd, "model": "advisor"}, Decimal(str(cbr)))
    pct = lambda v: None if v is None else round(float(v), 1)
    return pct(got["gross_margin_pct"]), pct(got["net_margin_pct"]), list(got["anomalies"])


async def assumptions(db, orders_per_payer=None):
    """Orders per payer / mean order come from real paid RUB top-ups once >= 10 payers exist, else the UI value (default 1.5)."""
    stats = await db.payer_stats()
    manual = Decimal(str(orders_per_payer)) if orders_per_payer else DEFAULT_ORDERS_PER_PAYER
    enough = stats["payers"] >= MIN_PAYERS and stats["orders"] > 0
    opp = Decimal(stats["orders"]) / Decimal(stats["payers"]) if enough else manual
    avg = Decimal(str(stats["avg_order_rub"])) if enough and stats["avg_order_rub"] > 0 else FALLBACK_AVG_ORDER_RUB
    covered = False
    try:
        raw = (await db.get_settings("marketing_coverage_from")).get("marketing_coverage_from")
        if raw:
            when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            covered = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) <= datetime.now(timezone.utc)
    except Exception:
        covered = False
    return {"orders_per_payer": float(opp), "avg_order_rub": float(avg), "from_history": enough, "payers": stats["payers"], "cac_covered": covered}


def _units(spec):
    return spec.duration if spec.kind == "video" else 1


ACTUAL_MIN_OPS = 3


def actual_margin(row, cbr):
    """{n, gross}: realised gross % of the last 7 days from captured charges and stored API costs. gross is None when there are fewer than
    ACTUAL_MIN_OPS operations or any API cost is unknown (an unknown cost is never counted as zero)."""
    if not row or not row.get("n"):
        return {"n": 0, "gross": None}
    if row["n"] < ACTUAL_MIN_OPS or row.get("unknown") or row["credits"] <= 0:
        return {"n": row["n"], "gross": None}
    revenue = Decimal(row["credits"]) * pricing.NET_RUB_PER_CREDIT
    return {"n": row["n"], "gross": float((revenue - Decimal(row["api_usd"]) * Decimal(str(cbr))) / revenue * 100)}


async def revert_price(db, admin_id, key, audit_id, cbr):
    """Undo the LATEST audited price change of one model by restoring the pin / target margin stored as `before`. Older entries are refused
    (their `before` would overwrite newer changes). The restored price must still pass the margin floor, otherwise nothing changes."""
    spec = mc.ALL.get(key)
    if spec is None or spec.kind not in ("image", "video"):
        return {"ok": False, "error": "unknown model"}
    latest = (await db.price_history(key, 1) or [None])[0]
    if latest is None or int(latest["id"]) != int(audit_id):
        return {"ok": False, "error": "only the latest change can be undone"}
    details = latest["details"] if isinstance(latest["details"], dict) else json.loads(latest["details"] or "{}")
    before = details.get("before")
    if not isinstance(before, dict):
        return {"ok": False, "error": "this entry has no stored previous state"}
    cbr = Decimal(str(cbr))
    catalog, media = await openrouter_pricing.get_catalog(), await openrouter_pricing.get_media_catalog()
    now = {"pin": provider_prices.price_pin(key), "margin": str(provider_prices.price_margin(key) or "")}
    pin = before.get("pin") if isinstance(before.get("pin"), int) and not isinstance(before.get("pin"), bool) else None
    margin = Decimal(before["margin"]) if before.get("margin") else None

    async def put(p, m):
        await provider_prices.save_price_margin(db, key, m)
        await provider_prices.save_pin(db, key, p)
    await put(pin, margin)
    q = await mc.quote(spec, catalog, cbr, media)
    floor = floor_credits(q.api_usd * cbr, spec.category) if q.api_usd else None
    anomalies = check(q.credits, q.api_usd, cbr)[2] if q.api_usd else ["cost unknown"]
    if floor is None or q.credits < floor or anomalies:
        await put(now["pin"], Decimal(now["margin"]) if now["margin"] else None)   # back to what was live
        return {"ok": False, "error": f"the previous price no longer passes the margin floor ({floor})"}
    await db.audit(admin_id, "price_revert", key, {"reverted": int(audit_id), "before": now, "restored": {"pin": pin, "margin": str(margin or "")}, "credits": q.credits})
    return {"ok": True, "credits": q.credits}


async def advisor(db, cbr, *, cac=0, undercut=0, orders_per_payer=None):
    """One row per sellable image / video slot: current price, floor, benchmarks and the recommendation (nothing is changed)."""
    cbr = Decimal(str(cbr))
    assume = await assumptions(db, orders_per_payer)
    share = cac_share(cac, assume["orders_per_payer"], assume["avg_order_rub"]) if assume["cac_covered"] else Decimal(0)
    bench = benchmarks(await db.competitor_rows(days=MANUAL_DAYS))
    catalog, media = await openrouter_pricing.get_catalog(), await openrouter_pricing.get_media_catalog()
    rows = []
    try:   # realised margin of the last 7 days next to the formula's promise; a read failure never breaks the advisor
        actuals = await db.price_actuals(7)
    except Exception:
        actuals = {}
    for spec in mc.CATALOG:
        if spec.kind not in ("image", "video") or spec.hidden or spec.category not in pricing.MARGINS:
            continue
        q = await mc.quote(spec, catalog, cbr, media)
        if not q.available or not q.api_usd or q.api_usd <= 0:
            continue
        formula = pricing.fixed_price(q.api_usd, cbr, spec.category)
        sources = bench.get(spec.key, {})
        market = market_rub(sources)
        rec = recommend(api_usd=q.api_usd, cbr=cbr, category=spec.category, current=q.credits, formula=formula, market_unit_rub=market,
                        units=_units(spec), undercut_pct=undercut, share=share)
        gross, net, anomalies = check(rec["recommended"], q.api_usd, cbr)
        rows.append({"key": spec.key, "name": spec.title, "kind": spec.kind, "category": spec.category, "unit": "sec" if spec.kind == "video" else "image",
                     "units": _units(spec), "current": q.credits, "formula": formula, "api_usd": float(q.api_usd), "api_rub": float(q.api_usd * cbr),
                     "floor": rec["floor"], "cac_load": rec["cac_load"], "market_cr": rec["market"], "market_rub": float(market) if market is not None else None,
                     "recommended": rec["recommended"], "gross": gross, "net": net, "anomalies": anomalies, "sources": sources,
                     "pin": provider_prices.price_pin(spec.key), "margin": str(provider_prices.price_margin(spec.key) or ""),
                     "actual": actual_margin(actuals.get(spec.key), cbr)})
    return {"ok": True, "cbr_usd": float(cbr), "credit_rub": float(CREDIT_RUB), "cac_share": float(share), "assumptions": assume, "rows": rows,
            "clamp": [float(CLAMP_DOWN), float(CLAMP_UP)],
            # the same numbers the server enforces in apply_prices / margin_watchdog: the page must not keep its own copies
            "rules": {"net_factor": float(margin_watchdog.TOPUP_NET_FACTOR), "min_gross_pct": float(margin_watchdog.LOW_MARGIN_PCT),
                      "max_raise": float(MAX_RAISE)}}


# ------------------------------------------------------------------------------------------------ applying
def margin_for(usd, cbr, category, target):
    """Smallest target margin (step 0.0001) whose graduated price is >= `target` credits: the base of a price cut."""
    lo, hi = 500, 9500
    if pricing.price_at_margin(usd, cbr, category, Decimal(hi) / 10000) < target:
        return None
    while lo < hi:
        mid = (lo + hi) // 2
        if pricing.price_at_margin(usd, cbr, category, Decimal(mid) / 10000) >= target:
            hi = mid
        else:
            lo = mid + 1
    return Decimal(lo) / 10000


async def apply_prices(db, admin_id, items, cbr):
    """Apply admin-chosen coin prices [{key, credits}] after the watchdog check. Per item: {key, ok, error | credits, mode}.
    Above the standard formula -> price pin (floor); below -> a target margin (price_at_margin); equal -> both cleared."""
    cbr = Decimal(str(cbr))
    catalog, media = await openrouter_pricing.get_catalog(), await openrouter_pricing.get_media_catalog()
    results = []
    for item in items[:100]:
        key, spec = str(item.get("key") or ""), mc.ALL.get(str(item.get("key") or ""))
        try:
            credits = int(item.get("credits"))
        except (TypeError, ValueError):
            credits = 0
        if spec is None or spec.kind not in ("image", "video") or spec.category not in pricing.MARGINS or credits <= 0:
            results.append({"key": key, "ok": False, "error": "unknown model or price"})
            continue
        q = await mc.quote(spec, catalog, cbr, media)
        if not q.api_usd or q.api_usd <= 0:
            results.append({"key": key, "ok": False, "error": "cost unknown"})
            continue
        floor = floor_credits(q.api_usd * cbr, spec.category)
        gross, net, anomalies = check(credits, q.api_usd, cbr)
        if credits < floor or anomalies:
            results.append({"key": key, "ok": False, "error": f"below the margin floor ({floor}): {', '.join(anomalies) or 'low margin'}"})
            continue
        if Decimal(credits) > Decimal(q.credits) * MAX_RAISE:
            results.append({"key": key, "ok": False, "error": "more than 3x the current price"})
            continue
        formula = pricing.fixed_price(q.api_usd, cbr, spec.category)
        before = {"credits": q.credits, "pin": provider_prices.price_pin(key), "margin": str(provider_prices.price_margin(key) or "")}
        if credits > formula:
            await provider_prices.save_price_margin(db, key, None)
            await provider_prices.save_pin(db, key, credits)
            mode = "pin"
        elif credits == formula:
            await provider_prices.save_price_margin(db, key, None)
            await provider_prices.save_pin(db, key, None)
            mode = "formula"
        else:
            margin = margin_for(q.api_usd, cbr, spec.category, credits)
            if margin is None:
                results.append({"key": key, "ok": False, "error": "price cannot be reached"})
                continue
            await provider_prices.save_pin(db, key, None)
            await provider_prices.save_price_margin(db, key, margin)
            mode = "margin"
        await db.audit(admin_id, "competitor_price_apply", key, {"credits": credits, "mode": mode, "before": before, "formula": formula, "floor": floor,
                                                                   "gross": gross, "net": net})
        after = (await mc.quote(spec, catalog, cbr, media)).credits
        results.append({"key": key, "ok": True, "credits": after, "mode": mode})
    return results
